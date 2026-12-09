"""Cooperative admission guard: one CLI operation per dedicated provider profile.

Linux flock protects a stable inode in an explicitly supplied profile directory.
It releases automatically when the owning process closes its descriptor or exits.
This is a cooperative guard, not a security boundary: keep the directory stable,
never delete live lock files, and have every participating launcher acquire it.
It neither makes copied refresh-token families safe nor revokes authentication.
No credential file is read, copied, hashed, or modified by this module.
"""
import errno
import math
import os
import stat
import time

try:
    import fcntl as _fcntl
except ImportError:
    _fcntl = None


class InvalidProfileLease(ValueError):
    """Invalid provider, timeout, directory, or unsafe lock-file metadata."""


class ProfileLeaseBusy(TimeoutError):
    """Another cooperating operation held this profile through the deadline."""


class ProfileLease:
    """Hold with ``with ProfileLease(existing_absolute_dir, "codex", 5): ...``.

    Providers are exactly ``codex`` and ``gemini``. Timeout is a finite,
    nonnegative number of seconds; zero makes one nonblocking attempt. The
    caller owns creating/provisioning the dedicated directory. Only the fixed
    mode-0600 ``.phase0-<provider>.lease`` file is created or chmodded here.
    """

    def __init__(self, profile_dir, provider, timeout_seconds=5.0):
        if not isinstance(provider, str) or provider not in ("codex", "gemini"):
            raise InvalidProfileLease("provider must be codex or gemini")
        if (isinstance(timeout_seconds, bool)
                or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or timeout_seconds < 0):
            raise InvalidProfileLease("timeout must be finite and nonnegative")
        try:
            profile_path = os.fspath(profile_dir)
        except TypeError:
            raise InvalidProfileLease("profile directory must be an absolute path") from None
        if not isinstance(profile_path, str) or not os.path.isabs(profile_path):
            raise InvalidProfileLease("profile directory must be an absolute path")
        self.profile_dir = profile_path
        self.provider = provider
        self.timeout_seconds = float(timeout_seconds)
        self.lock_name = ".phase0-" + provider + ".lease"
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def acquire(self):
        if _fcntl is None or os.name != "posix":
            raise RuntimeError("Linux flock is required")
        if self.held:
            raise InvalidProfileLease("lease instance is already held")
        directory_fd = None
        lock_fd = None
        try:
            directory_fd = os.open(
                self.profile_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
            lock_fd = os.open(
                self.lock_name,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600, dir_fd=directory_fd)
            metadata = os.fstat(lock_fd)
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                    or metadata.st_uid != os.geteuid()):
                raise InvalidProfileLease("lock must be a regular user-owned file with one directory entry")
            os.fchmod(lock_fd, 0o600)
            deadline = time.monotonic() + self.timeout_seconds
            while True:
                try:
                    _fcntl.flock(lock_fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                    self._fd, lock_fd = lock_fd, None
                    return self
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise ProfileLeaseBusy("dedicated provider profile is busy") from None
                    time.sleep(min(0.05, remaining))
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
                raise InvalidProfileLease("profile or lock path is missing or unsafe") from None
            raise
        finally:
            if lock_fd is not None:
                os.close(lock_fd)
            if directory_fd is not None:
                os.close(directory_fd)

    def release(self):
        if self._fd is not None:
            descriptor, self._fd = self._fd, None
            os.close(descriptor)

    def __enter__(self):
        return self.acquire()

    def __exit__(self, exc_type, exc_value, traceback):
        self.release()
        return False
