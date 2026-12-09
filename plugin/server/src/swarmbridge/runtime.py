"""Single local service with authenticated, per-start discovery."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import uuid

import httpx

from .config import atomic_json, home_path, load_config, private_directory

PROTOCOL = 1


@contextmanager
def service_lock(home):
    """OS-held lock, released on process exit, never inferred from a stale PID."""
    path = Path(home) / "service.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    stream = os.fdopen(fd, "r+b", buffering=0)
    locked = False
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size == 0:
                stream.write(b"\0")
            stream.seek(0)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
        yield
    finally:
        if locked:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        stream.close()


def read_discovery(home):
    try:
        data = json.loads((Path(home) / "service.json").read_text(encoding="utf-8"))
        if (data.get("protocol") != PROTOCOL or type(data.get("port")) is not int
                or not 1 <= data["port"] <= 65535 or type(data.get("pid")) is not int
                or data["pid"] < 1 or not isinstance(data.get("instance"), str)
                or not data["instance"] or not isinstance(data.get("token"), str)
                or len(data["token"]) < 32):
            return None
        # Derive destinations locally; never trust a URL or executable in discovery.
        data["url"] = f"http://127.0.0.1:{data['port']}"
        data["instance_id"] = data["instance"]
        return data
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def probe(discovery):
    if discovery is None:
        return False
    try:
        with httpx.Client(trust_env=False, timeout=1.0) as client:
            response = client.get(f"http://127.0.0.1:{discovery['port']}/health",
                                  headers={"Authorization": "Bearer " + discovery["token"]})
            response.raise_for_status()
            data = response.json()
        return (data.get("protocol") == PROTOCOL and data.get("instance") == discovery["instance"]
                and data.get("pid") == discovery["pid"])
    except (httpx.HTTPError, ValueError, KeyError, AttributeError):
        return False


def ensure_service(home=None):
    home = private_directory(home_path(home))
    discovery = read_discovery(home)
    if probe(discovery):
        return discovery
    # Validate configuration before spawning; discovery never supplies executable paths.
    load_config(home)
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  close_fds=True)
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, "-m", "swarmbridge.runtime", "serve", "--home", str(home)], **kwargs)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        discovery = read_discovery(home)
        if probe(discovery):
            return discovery
        time.sleep(0.1)
    raise RuntimeError("Local service did not become ready; inspect configuration and recovery state")


def serve(home=None):
    home = private_directory(home_path(home))
    with service_lock(home):
        import uvicorn
        from .engine import Engine
        from .service import create_app
        from .store import Store
        config = load_config(home)
        engine = Engine(config, home, Store(home / "state.sqlite3"))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            discovery = dict(protocol=PROTOCOL, instance=str(uuid.uuid4()), pid=os.getpid(),
                             port=sock.getsockname()[1], token=secrets.token_urlsafe(48))
            discovery.update(url=f"http://127.0.0.1:{discovery['port']}", instance_id=discovery["instance"])
            app = create_app(engine, discovery["token"], discovery["port"], discovery["instance"])
            atomic_json(home / "service.json", discovery)
            try:
                uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(sockets=[sock])
            finally:
                current = read_discovery(home)
                if current and current["instance"] == discovery["instance"]:
                    (home / "service.json").unlink(missing_ok=True)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--home")
    args = parser.parse_args()
    serve(args.home)
