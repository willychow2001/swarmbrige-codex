"""Narrow, shell-free Docker boundary. No host repository or credential mounts."""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import uuid
import hashlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

MAX_EVENT = 1024 * 1024


class SandboxError(RuntimeError):
    pass


@dataclass
class SandboxHandle:
    container_id: str
    run_id: str
    job_id: str
    profile_id: str
    process: subprocess.Popen | None = None
    events: queue.Queue = field(default_factory=lambda: queue.Queue(maxsize=1024))

    def send(self, event: dict) -> None:
        data = (json.dumps(event, separators=(",", ":")) + "\n").encode()
        if len(data) > MAX_EVENT or not self.process or not self.process.stdin:
            raise SandboxError("Worker input unavailable or too large")
        self.process.stdin.write(data)
        self.process.stdin.flush()

    def next_event(self, timeout: float = .2) -> dict | None:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None

    def poll(self):
        return self.process.poll() if self.process else None

    def _read(self):
        try:
            while True:
                line = self.process.stdout.readline(MAX_EVENT + 1)
                if not line:
                    break
                if len(line) > MAX_EVENT or not line.endswith(b"\n"):
                    self.events.put_nowait({"type": "error", "error": "invalid_worker_frame"})
                    break
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError()
                    self.events.put_nowait(event)
                except (ValueError, UnicodeError):
                    self.events.put_nowait({"type": "error", "error": "invalid_worker_json"})
                    break
        except (OSError, queue.Full):
            pass


class SandboxManager:
    def __init__(self, runtime_dir: Path, image: str):
        self.runtime_dir = Path(runtime_dir).resolve()
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.image = image
        self._handles: dict[str, SandboxHandle] = {}

    def _docker(self, *args: str, timeout: float = 120, check: bool = True):
        result = subprocess.run(["docker", *args], capture_output=True, timeout=timeout)
        if check and result.returncode:
            # Docker diagnostics can contain provider environment; do not forward them.
            raise SandboxError("Docker operation failed: " + args[0])
        return result

    def _inspect(self, target: str, kind: str = "container") -> dict:
        return json.loads(self._docker(kind, "inspect", target, timeout=10).stdout)[0]

    def list_owned(self):
        ids = self._docker('ps', '-aq', '--filter', 'label=app=swarmbridge').stdout.decode().split()
        records = []
        for cid in ids:
            info = self._inspect(cid)
            labels = info.get('Config', {}).get('Labels', {}) or {}
            if labels.get('app') == 'swarmbridge' and all(labels.get(k) for k in ('run', 'job', 'profile')):
                records.append(info)
        return records

    def stop_owned(self, cid):
        info = self._inspect(cid)
        labels = info.get('Config', {}).get('Labels', {}) or {}
        if labels.get('app') != 'swarmbridge' or not all(labels.get(k) for k in ('run', 'job', 'profile')):
            raise SandboxError('Container ownership mismatch')
        handle = SandboxHandle(cid, labels['run'], labels['job'], labels['profile'])
        self._handles[cid] = handle
        return self.stop(handle)

    def _owned(self, handle: SandboxHandle) -> dict:
        info = self._inspect(handle.container_id)
        labels = info.get("Config", {}).get("Labels", {}) or {}
        expected = {"app": "swarmbridge", "run": handle.run_id,
                    "job": handle.job_id, "profile": handle.profile_id}
        if any(labels.get(k) != v for k, v in expected.items()):
            raise SandboxError("Container ownership mismatch")
        return info

    def _volume(self, name: str) -> dict:
        info = self._inspect(name, "volume")
        if (info.get("Labels") or {}).get("app") != "swarmbridge":
            raise SandboxError("Workspace volume ownership mismatch")
        return info

    def create_volume(self, run_id: str, task_id: str) -> str:
        name = "swarmbridge-work-" + uuid.uuid4().hex
        self._docker("volume", "create", "--label", "app=swarmbridge",
                     "--label", "kind=workspace", "--label", "run=" + run_id,
                     "--label", "job=" + task_id, name)
        return name

    def destroy_volume(self, name: str) -> None:
        info = self._volume(name)
        if (info.get("Labels") or {}).get("kind") != "workspace":
            raise SandboxError("Only workspace volumes can be removed")
        self._docker("volume", "rm", name)

    def _running_mounts(self, volume: str) -> list[str]:
        ids = self._docker("ps", "-q", "--filter", "volume=" + volume, timeout=10).stdout.decode().split()
        return ids

    def release_bootstrap(self, profile: dict) -> None:
        bootstrap = profile.get("bootstrap_container")
        if bootstrap:
            info = self._inspect(bootstrap)
            labels = info.get("Config", {}).get("Labels", {}) or {}
            service = {"codex-worker": "worker", "codex-coordinator": "coordinator",
                       "gemini-worker": "gemini"}.get(profile["id"])
            # Custom ids retain explicit role/provider mapping, never arbitrary service names.
            if service is None:
                service = "coordinator" if profile["role"] == "coordinator" else (
                    "gemini" if profile["provider"] in ("gemini", "agy") else "worker")
            if labels.get("com.docker.compose.project") != "swarm-phase0" or labels.get("com.docker.compose.service") != service:
                raise SandboxError("Bootstrap ownership mismatch")
            mounts = info.get("Mounts", [])
            if not any(m.get("Name") == profile["profile_volume"] and m.get("Destination") == "/home/node" for m in mounts):
                raise SandboxError("Bootstrap profile mismatch")
            if info.get("State", {}).get("Running"):
                processes = self._docker("top", bootstrap, "-eo", "pid,comm").stdout.decode().splitlines()[1:]
                if not processes or any(p.split()[-1] not in ("docker-init", "sleep", "tini") for p in processes):
                    raise SandboxError("Bootstrap is not idle")
                self._docker("stop", "--time", "2", bootstrap, timeout=15)
                stopped = self._inspect(bootstrap).get("State", {})
                if stopped.get("Running") or stopped.get("Pid", 0) != 0:
                    raise SandboxError("Bootstrap stop not verified")
        if self._running_mounts(profile["profile_volume"]):
            raise SandboxError("Profile volume is already in use")

    def _create(self, workspace_volume: str, run_id: str, job_id: str,
                profile_id: str, network: str, proxy: str | None,
                image: str, profile_volume: str | None = None, helper: bool = False, read_only: bool = False):
        volume = self._volume(workspace_volume)
        if (volume.get("Labels") or {}).get("run") != run_id:
            raise SandboxError("Workspace belongs to another run")
        args = ["create", "--interactive", "--init", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
                "--pids-limit", "128", "--memory", "2g", "--cpus", "2", "--network", network,
                "--label", "app=swarmbridge", "--label", "run=" + run_id,
                "--label", "job=" + job_id, "--label", "profile=" + profile_id,
                "--mount", "type=volume,src=" + workspace_volume + ",dst=/workspace" + (',readonly' if read_only else '')]
        if profile_volume:
            # Docker's atomic name claim closes cross-service admission races.
            args += ['--name', 'swarmbridge-profile-' + hashlib.sha256(profile_volume.encode()).hexdigest()[:24],
                     "--mount", "type=volume,src=" + profile_volume + ",dst=/home/node"]
        if proxy:
            for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
                args += ["--env", key + "=" + proxy]
        args += ["--entrypoint", "sleep" if helper else "python3", image]
        args += ["infinity"] if helper else ["-u", "/opt/swarmbridge/worker.py"]
        cid = self._docker(*args).stdout.decode().strip()
        handle = SandboxHandle(cid, run_id, job_id, profile_id)
        self._handles[cid] = handle
        self._owned(handle)
        return handle

    def start(self, profile: dict, workspace_volume: str, job_id: str, run_id: str, read_only: bool = False):
        self.release_bootstrap(profile)
        handle = self._create(workspace_volume, run_id, job_id, profile["id"], profile["network"],
                              profile.get("proxy"), profile.get("image", self.image), profile["profile_volume"], read_only=read_only)
        try:
            handle.process = subprocess.Popen(["docker", "start", "--attach", "--interactive", handle.container_id],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except BaseException:
            if self.stop(handle):
                self.remove(handle)
            raise
        threading.Thread(target=handle._read, daemon=True).start()
        return handle

    def start_helper(self, workspace_volume: str, run_id: str, job_id: str,
                     network: str = "none", proxy: str | None = None):
        handle = self._create(workspace_volume, run_id, job_id, "integration", network, proxy, self.image, helper=True)
        self._docker("start", handle.container_id)
        # The image initializes /workspace for UID1000; no runtime capabilities.
        probe = self.command(handle, ["python3", "-c", "import os; assert os.getuid()==1000; assert os.access('/workspace',os.W_OK)"])
        if probe.returncode:
            self.stop(handle)
            raise SandboxError("Workspace must be writable by the image's unprivileged user")
        return handle

    def stop(self, handle: SandboxHandle) -> bool:
        try:
            self._owned(handle)
            self._docker("stop", "--time", "2", handle.container_id, timeout=15)
            info = self._owned(handle).get("State", {})
            if info.get("Running") or info.get("Pid", 0) != 0:
                return False
            if handle.process and handle.process.poll() is None:
                handle.process.kill()
                handle.process.wait(timeout=5)
            return True
        except (SandboxError, subprocess.SubprocessError, OSError, ValueError):
            return False

    def remove(self, handle: SandboxHandle) -> None:
        info = self._owned(handle)
        if info.get("State", {}).get("Running") or info.get("State", {}).get("Pid", 0):
            raise SandboxError("Refusing to remove a running container")
        self._docker("rm", handle.container_id)
        self._handles.pop(handle.container_id, None)

    def command(self, handle: SandboxHandle, argv: list[str], timeout: float = 120):
        self._owned(handle)
        if not argv or not all(isinstance(a, str) and "\0" not in a for a in argv):
            raise SandboxError("Invalid argv")
        return self._docker("exec", handle.container_id, *argv, timeout=timeout, check=False)

    def _local(self, path: Path) -> Path:
        original = Path(path).absolute()
        resolved = original.resolve()
        if not resolved.is_relative_to(self.runtime_dir) or original != resolved:
            raise SandboxError("Copy path must be inside runtime directory without symlinks")
        return resolved

    def _copy_container(self, cid: str):
        handle = self._handles.get(cid)
        if not handle:
            raise SandboxError("Unknown container")
        self._owned(handle)

    @staticmethod
    def _container_path(path: str):
        p = PurePosixPath(path)
        if not p.is_absolute() or ".." in p.parts or str(p) != path or not (path.startswith("/tmp/") or path.startswith("/workspace/")):
            raise SandboxError("Invalid container copy path")

    def copy_to(self, container_id: str, local: Path, container_path: str):
        self._copy_container(container_id)
        self._container_path(container_path)
        local = self._local(local)
        if not local.is_file():
            raise SandboxError("Copy source must be a regular file")
        if local.stat().st_size > 50 * 1024 * 1024:
            raise SandboxError('Copy source exceeds 50 MB')
        # Docker cp cannot reliably target tmpfs on a read-only root. Stream one
        # bounded regular file through the unprivileged process instead.
        script = "import os,sys; f=os.open(sys.argv[1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600); data=sys.stdin.buffer.read(52428801); assert len(data)<=52428800; os.fdopen(f,'wb').write(data)"
        result = subprocess.run(['docker','exec','-i',container_id,'python3','-c',script,container_path],
            input=local.read_bytes(), capture_output=True, timeout=120)
        if result.returncode:
            raise SandboxError('Sandbox file import failed')

    def copy_from(self, container_id: str, container_path: str, local: Path):
        self._copy_container(container_id)
        self._container_path(container_path)
        local = self._local(local)
        if local.exists():
            raise SandboxError("Copy destination already exists")
        # Read a single regular file through exec rather than extract an untrusted tar.
        handle = self._handles[container_id]
        script = "import os,stat,sys; f=os.open(sys.argv[1],os.O_RDONLY|os.O_NOFOLLOW); s=os.fstat(f); assert stat.S_ISREG(s.st_mode) and s.st_size<=52428800; sys.stdout.buffer.write(os.fdopen(f,'rb').read(52428801))"
        result = self.command(handle, ["python3", "-c", script, container_path])
        if result.returncode or len(result.stdout) > 50 * 1024 * 1024:
            raise SandboxError("Invalid export file")
        local.parent.mkdir(parents=True, exist_ok=True)
        with local.open("xb") as out:
            out.write(result.stdout)
