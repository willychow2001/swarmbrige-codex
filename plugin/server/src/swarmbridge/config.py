"""Non-secret configuration. Credentials remain exclusively in profile volumes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}\Z")


def home_path(value=None):
    return Path(value or os.environ.get("SWARMBRIDGE_HOME") or
                Path.cwd() / ".runtime" / "service").resolve()


def private_directory(path):
    path = Path(path).resolve()
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Restrict only this newly selected service runtime directory.
        import getpass
        user = os.environ.get("USERDOMAIN", "") + "\\" + getpass.getuser()
        result = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                                 user + ":(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
                                capture_output=True, timeout=15)
        if result.returncode:
            raise RuntimeError("Could not restrict service runtime permissions")
    else:
        path.chmod(0o700)
    return path


def atomic_json(path, data):
    path = Path(path)
    temporary = path.with_name(path.name + ".new")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
    os.replace(temporary, path)


def phase0_config(home, project, image):
    project = Path(project).resolve()
    common = dict(image=image)
    profiles = [
        dict(common, id="codex-coordinator", provider="codex", role="coordinator", model="gpt-6.2-sol",
             profile_volume="swarm-phase0_coordinator-home", network="swarm-phase0_coordinator_restricted",
             proxy="http://coordinator-proxy:3128", bootstrap_container="swarm-phase0-coordinator-1"),
        dict(common, id="codex-worker", provider="codex", role="worker", model="gpt-6.2-sol",
             profile_volume="swarm-phase0_worker-home", network="swarm-phase0_restricted",
             proxy="http://proxy:3128", bootstrap_container="swarm-phase0-worker-1"),
        dict(common, id="gemini-worker", provider="gemini", role="worker", model="gemini-4-neon-high",
             profile_volume="swarm-phase0_gemini-home", network="swarm-phase0_gemini_restricted",
             proxy="http://gemini-proxy:3128", bootstrap_container="swarm-phase0-gemini-1"),
    ]
    return dict(protocol=1, image=image, max_workers=3, job_timeout=300,
                allowed_repo_roots=[str(project)], profiles=profiles,
                verification_network="swarm-phase0_verification_restricted",
                verification_proxy="http://verifier-proxy:3128")


def load_config(home):
    path = Path(home) / "settings.json"
    if not path.is_file():
        raise RuntimeError("Run 'swarmbridge configure-phase0' before starting the service")
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("protocol") != 1 or config.get("max_workers") not in (1, 2, 3):
        raise ValueError("Unsupported service configuration")
    seen, volumes = set(), set()
    for profile in config["profiles"]:
        if not all(NAME.fullmatch(profile[k]) for k in ("id", "profile_volume", "network")):
            raise ValueError("Invalid profile reference")
        if profile["id"] in seen or profile["profile_volume"] in volumes:
            raise ValueError("Profiles must have distinct identities and volumes")
        seen.add(profile["id"])
        volumes.add(profile["profile_volume"])
        if profile["provider"] not in ("codex", "gemini") or profile["role"] not in ("worker", "coordinator"):
            raise ValueError("Unsupported provider or role")
    coordinators = [p for p in config["profiles"] if p["role"] == "coordinator"]
    if len(coordinators) != 1 or coordinators[0]["provider"] != "codex":
        raise ValueError("Exactly one verified Codex coordinator is required")
    return config
