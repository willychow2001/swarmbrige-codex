"""Credential-free Linux tests. Use unittest discovery with phase0 as start dir."""
import multiprocessing
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest

from profile_lease import InvalidProfileLease, ProfileLease, ProfileLeaseBusy, _fcntl


def hold_lease(directory, ready, release, crash=False):
    with ProfileLease(directory, "codex", timeout_seconds=2):
        ready.set()
        if not release.wait(5):
            raise RuntimeError("fixture release timed out")
        if crash:
            os._exit(23)


@unittest.skipUnless(os.name == "posix" and _fcntl is not None, "Linux flock required")
class ProfileLeaseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = tempfile.TemporaryDirectory(prefix="phase0-profile-lease-")
        self.directory = self.fixture.name
        self.context = multiprocessing.get_context("spawn")
        self.children = []

    def tearDown(self):
        for child, release in self.children:
            release.set()
            child.join(timeout=2)
            if child.is_alive():
                child.terminate()
                child.join(timeout=2)
            child.close()
        self.fixture.cleanup()

    def owner(self, directory=None, crash=False):
        ready, release = self.context.Event(), self.context.Event()
        child = self.context.Process(
            target=hold_lease, args=(directory or self.directory, ready, release, crash))
        child.start()
        self.children.append((child, release))
        self.assertTrue(ready.wait(3), "fixture child failed to acquire lease")
        return child, release

    def test_independent_process_contention_times_out(self):
        self.owner()
        started = time.monotonic()
        with self.assertRaises(ProfileLeaseBusy):
            with ProfileLease(self.directory, "codex", timeout_seconds=0.15):
                self.fail("contending process entered leased profile")
        elapsed = time.monotonic() - started
        self.assertGreaterEqual(elapsed, 0.10)
        self.assertLess(elapsed, 2)

    def test_normal_owner_exit_releases_for_another_process(self):
        child, release = self.owner()
        release.set()
        child.join(timeout=3)
        self.assertEqual(child.exitcode, 0)
        with ProfileLease(self.directory, "codex", timeout_seconds=0.5) as lease:
            self.assertTrue(lease.held)

    def test_crashed_owner_releases_without_pid_cleanup(self):
        child, release = self.owner(crash=True)
        release.set()
        child.join(timeout=3)
        self.assertEqual(child.exitcode, 23)
        with ProfileLease(self.directory, "codex", timeout_seconds=0.5):
            pass

    def test_different_profile_directories_are_independent(self):
        second = Path(self.directory, "second")
        second.mkdir()
        with ProfileLease(self.directory, "codex", timeout_seconds=0):
            child, release = self.owner(str(second))
            self.assertTrue(child.is_alive())
            release.set()
            child.join(timeout=3)
            self.assertEqual(child.exitcode, 0)

    def test_fixed_file_is_private_even_with_permissive_umask(self):
        previous = os.umask(0)
        try:
            with ProfileLease(self.directory, "gemini", timeout_seconds=0):
                lock_path = Path(self.directory, ".phase0-gemini.lease")
                self.assertEqual(stat.S_IMODE(lock_path.stat().st_mode), 0o600)
                self.assertEqual(lock_path.read_bytes(), b"")
        finally:
            os.umask(previous)

    def test_context_exception_releases_and_same_instance_reentry_rejected(self):
        lease = ProfileLease(self.directory, "codex", timeout_seconds=0)
        with self.assertRaisesRegex(RuntimeError, "fixture error"):
            with lease:
                with self.assertRaises(InvalidProfileLease):
                    lease.acquire()
                raise RuntimeError("fixture error")
        self.assertFalse(lease.held)
        with lease:
            self.assertTrue(lease.held)
        lease.release()  # Idempotent.

    def test_invalid_parameters_are_not_busy_errors(self):
        for provider in ("../codex", "Codex", "", None, 1):
            with self.subTest(provider=provider), self.assertRaises(InvalidProfileLease):
                ProfileLease(self.directory, provider)
        for timeout in (-1, float("inf"), float("nan"), True, "1"):
            with self.subTest(timeout=timeout), self.assertRaises(InvalidProfileLease):
                ProfileLease(self.directory, "codex", timeout)
        with self.assertRaises(InvalidProfileLease):
            ProfileLease("relative-profile", "codex")
        with self.assertRaises(InvalidProfileLease):
            with ProfileLease(str(Path(self.directory, "missing")), "codex"):
                pass

    def test_symlink_and_hardlink_lock_paths_are_rejected(self):
        target = Path(self.directory, "fixture-target")
        target.write_bytes(b"fixture only")
        target.chmod(0o644)
        lock_path = Path(self.directory, ".phase0-codex.lease")
        lock_path.symlink_to(target)
        with self.assertRaises(InvalidProfileLease):
            with ProfileLease(self.directory, "codex"):
                pass
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        lock_path.unlink()
        os.link(target, lock_path)
        with self.assertRaises(InvalidProfileLease):
            with ProfileLease(self.directory, "codex"):
                pass
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)


if __name__ == "__main__":
    unittest.main()
