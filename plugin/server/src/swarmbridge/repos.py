"""Export trusted clean inputs; inspect and integrate worker output only in Docker."""
from __future__ import annotations

import os
import re
import stat
import subprocess
import uuid
from pathlib import Path

MAX_BUNDLE = 50 * 1024 * 1024
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")


class RepoError(RuntimeError):
    pass


def git_env() -> dict:
    # No global/system Git config, injected config, credentials, SSH, or hooks.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0")
    return env


def _git(repo: Path, *args: str, input: bytes | None = None):
    result = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                             "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
                             "-C", str(repo), *args], env=git_env(), input=input,
                            capture_output=True, timeout=120)
    if result.returncode:
        raise RepoError("Git operation failed: " + args[0])
    return result.stdout


def _validate_tree(data: bytes):
    for entry in data.split(b"\0"):
        if not entry:
            continue
        meta, path = entry.split(b"\t", 1)
        mode, kind, _oid = meta.split(b" ", 2)
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise RepoError("Submodules, symlinks and non-file modes are unsupported")
        parts = path.split(b"/")
        if any(p.lower() in (b".git", b".gitmodules") or p in (b"", b".", b"..") for p in parts):
            raise RepoError("Unsafe repository path")
        if b"\\" in path or b":" in path or any(c < 32 or c == 127 for c in path):
            raise RepoError("Unsafe repository path")


def snapshot_repo(repo: Path, output_dir: Path) -> dict:
    repo = Path(repo).resolve(strict=True)
    if not repo.is_dir() or not (repo / ".git").is_dir() or (repo / ".git").is_symlink():
        raise RepoError("Select a normal Git repository root; linked worktrees are unsupported")
    root = Path(os.fsdecode(_git(repo, "rev-parse", "--show-toplevel").strip())).resolve()
    if root != repo:
        raise RepoError("Select the exact Git repository root")
    head = _git(repo, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if not OID.fullmatch(head):
        raise RepoError("A committed HEAD is required")
    status = _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if status:
        paths = status.decode("utf-8", "replace").replace("\0", "; ")
        raise RepoError("Repository must be clean; commit or stash intentionally: " + paths[:4000])
    ignored = _git(repo, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    if ignored:
        raise RepoError("Ignored assets are unsupported v1 inputs; use a clean export repository")
    tree = _git(repo, "ls-tree", "-rz", "--full-tree", head)
    _validate_tree(tree)
    paths = [entry.split(b"\t", 1)[1] for entry in tree.split(b"\0") if entry]
    # Reject every LFS-tracked path even when the optional smudge executable is absent.
    attrs = _git(repo, "check-attr", "-z", "--stdin", "filter", input=b"\0".join(paths) + b"\0")
    if any(value == b"lfs" for value in attrs.split(b"\0")[2::3]):
        raise RepoError("Git LFS inputs are unsupported")
    for path in paths:
        current = repo / os.fsdecode(path)
        if current.is_symlink():
            raise RepoError("Working tree symlinks are unsupported")
    output_dir = Path(output_dir).resolve()
    if output_dir.is_relative_to(repo):
        raise RepoError("Bundle output must be outside the source repository")
    output_dir.mkdir(parents=True, exist_ok=True)
    bundle = output_dir / ("input-" + uuid.uuid4().hex + ".bundle")
    _git(repo, "bundle", "create", str(bundle), "HEAD")
    if bundle.stat().st_size > MAX_BUNDLE:
        bundle.unlink()
        raise RepoError("Input bundle exceeds 50 MB")
    # Detect concurrent edits instead of quietly snapshotting a different state.
    if _git(repo, "rev-parse", "HEAD").decode().strip() != head or _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        bundle.unlink()
        raise RepoError("Repository changed during snapshot")
    return {"repo": str(repo), "base_commit": head, "bundle_path": str(bundle)}


def _oid(value: str) -> str:
    if not isinstance(value, str) or not OID.fullmatch(value):
        raise RepoError("Expected a full commit object id")
    return value


def _bundle(path: Path) -> Path:
    path = Path(path)
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode) or path.stat().st_size > MAX_BUNDLE:
        raise RepoError("Bundle must be a regular file no larger than 50 MB")
    return path


def _run(mgr, handle, args: list[str], check: bool = True):
    result = mgr.command(handle, args)
    if check and result.returncode:
        raise RepoError("Sandbox repository command failed: " + args[0])
    return result


def _cg(*args: str) -> list[str]:
    return ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "protocol.file.allow=always", "-C", "/workspace/repo", *args]


# This code executes only inside the owned sandbox, before candidate checkout.
_VALIDATE = r'''
import subprocess,sys
g=['git','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-C','/workspace/repo']
def git(*a): return subprocess.check_output(g+list(a))
commit=sys.argv[1]
tree=git('ls-tree','-rz','--full-tree',commit)
paths=[]
for entry in tree.split(b'\0'):
 if not entry: continue
 meta,path=entry.split(b'\t',1); mode,kind,oid=meta.split(b' ',2)
 assert mode in (b'100644',b'100755') and kind==b'blob', 'unsupported mode'
 assert all(p.lower() not in (b'.git',b'.gitmodules') and p not in (b'',b'.',b'..') for p in path.split(b'/')), 'unsafe path'
 assert b'\\' not in path and b':' not in path and not any(c<32 or c==127 for c in path), 'unsafe path'
 paths.append(path)
# Inspect attributes from the candidate tree without checking it out.
for p in paths:
 if p.rsplit(b'/',1)[-1]==b'.gitattributes':
  data=git('show',commit+':'+p.decode('utf-8','strict'))
  assert not any(b'filter=lfs' in line.split() for line in data.splitlines()), 'LFS unsupported'
'''


def prepare_workspace(mgr, handle, bundle_path: Path, base_commit: str) -> dict:
    base_commit = _oid(base_commit)
    mgr.copy_to(handle.container_id, _bundle(bundle_path), "/tmp/input.bundle")
    _run(mgr, handle, ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                       "clone", "--no-checkout", "--no-hardlinks", "/tmp/input.bundle", "/workspace/repo"])
    _run(mgr, handle, _cg("config", "core.hooksPath", "/dev/null"))
    _run(mgr, handle, _cg("config", "core.fsmonitor", "false"))
    _run(mgr, handle, _cg("config", "user.name", "Swarmbridge"))
    _run(mgr, handle, _cg("config", "user.email", "swarmbridge@localhost"))
    head = _run(mgr, handle, _cg("rev-parse", "HEAD")).stdout.decode().strip()
    if head != base_commit:
        raise RepoError("Input bundle HEAD differs from base commit")
    _run(mgr, handle, ["python3", "-c", _VALIDATE, base_commit])
    _run(mgr, handle, _cg("checkout", "--detach", base_commit))
    return {"base_commit": head}


def import_candidate(mgr, integration_handle, bundle_path: Path, base_commit: str, commit: str) -> dict:
    base_commit, commit = _oid(base_commit), _oid(commit)
    remote = "/tmp/candidate-" + uuid.uuid4().hex + ".bundle"
    mgr.copy_to(integration_handle.container_id, _bundle(bundle_path), remote)
    _run(mgr, integration_handle, _cg("bundle", "verify", remote))
    refs = _run(mgr, integration_handle, _cg("bundle", "list-heads", remote)).stdout.decode().splitlines()
    if not refs:
        raise RepoError("Bundle advertises no references")
    for ref in refs:
        object_id, name = ref.split(" ", 1)
        if object_id not in (base_commit, commit) or not (name == "HEAD" or name.startswith("refs/heads/")):
            raise RepoError("Unexpected bundle reference")
    if not any(ref.startswith(commit + " ") for ref in refs):
        raise RepoError("Candidate commit is not advertised")
    _run(mgr, integration_handle, _cg("fetch", "--no-tags", remote, commit))
    _run(mgr, integration_handle, _cg("merge-base", "--is-ancestor", base_commit, commit))
    # Validate all introduced commits, not only the final tree.
    commits = _run(mgr, integration_handle, _cg("rev-list", base_commit + ".." + commit)).stdout.decode().splitlines()
    for candidate in [base_commit, *commits]:
        _run(mgr, integration_handle, ["python3", "-c", _VALIDATE, candidate])
    return {"ok": True, "commit": commit, "base_commit": base_commit}


def cherry_pick(mgr, handle, commit: str) -> dict:
    commit = _oid(commit)
    result = _run(mgr, handle, _cg("cherry-pick", commit), check=False)
    head = _run(mgr, handle, _cg("rev-parse", "HEAD")).stdout.decode().strip()
    conflicts = _run(mgr, handle, _cg("diff", "--name-only", "--diff-filter=U", "-z")).stdout
    return {"ok": result.returncode == 0, "head": head,
            "conflicts": [p.decode("utf-8", "replace") for p in conflicts.split(b"\0") if p]}


def export_review_bundle(mgr, handle, output_path: Path, branch: str | None = None) -> dict:
    head = _run(mgr, handle, _cg("rev-parse", "HEAD")).stdout.decode().strip()
    _run(mgr, handle, ["python3", "-c", _VALIDATE, head])
    remote = "/tmp/review-" + uuid.uuid4().hex + ".bundle"
    ref = 'HEAD'
    if branch is not None:
        if not re.fullmatch(r'codex/swarm-[a-f0-9]{16}', branch):
            raise RepoError('Invalid review branch')
        ref = 'refs/heads/' + branch
        _run(mgr, handle, _cg('update-ref', ref, head))
    _run(mgr, handle, _cg("bundle", "create", remote, *([ref, 'HEAD'] if branch else ['HEAD'])))
    mgr.copy_from(handle.container_id, remote, Path(output_path))
    return {"head": head, "bundle_path": str(output_path)}
