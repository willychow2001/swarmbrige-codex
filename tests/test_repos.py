"""Local Git fixtures and mocked Docker only; no providers or Docker daemon."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from swarmbridge.repos import RepoError, _validate_tree, git_env, snapshot_repo
from swarmbridge.sandbox import SandboxError, SandboxHandle, SandboxManager


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@localhost")
        (self.repo / "hello.txt").write_text("base\n", encoding="utf-8")
        (self.repo / "binary.bin").write_bytes(bytes(range(256)))
        self.git("add", "-A")
        self.git("commit", "-qm", "base")

    def git(self, *args):
        result = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                                 "-c", "core.fsmonitor=false", "-C", str(self.repo), *args],
                                env=git_env(), capture_output=True, check=True)
        return result.stdout

    def snapshot(self):
        return snapshot_repo(self.repo, self.root / "runtime")

    def test_clean_snapshot_preserves_commit_and_binary(self):
        snap = self.snapshot()
        self.assertEqual(snap["base_commit"], self.git("rev-parse", "HEAD").decode().strip())
        bundle = Path(snap["bundle_path"])
        self.assertTrue(bundle.is_file())
        # Inspect bundle objects in a new bare fixture without host checkout.
        bare = self.root / "verify.git"
        subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True, env=git_env())
        subprocess.run(["git", "-C", str(bare), "fetch", str(bundle), "HEAD"],
                       check=True, capture_output=True, env=git_env())
        binary = subprocess.check_output(["git", "-C", str(bare), "show", "FETCH_HEAD:binary.bin"], env=git_env())
        self.assertEqual(binary, bytes(range(256)))
        self.assertEqual(self.git("status", "--porcelain"), b"")

    def test_untracked_paths_are_reported_and_not_included(self):
        (self.repo / "new.txt").write_text("uncommitted", encoding="utf-8")
        with self.assertRaisesRegex(RepoError, "new.txt"):
            self.snapshot()
        self.assertFalse((self.root / "runtime").exists())

    def test_dirty_tracked_file_rejected(self):
        (self.repo / "hello.txt").write_text("changed", encoding="utf-8")
        with self.assertRaisesRegex(RepoError, "hello.txt"):
            self.snapshot()

    def test_new_committed_files_are_included(self):
        (self.repo / "new.txt").write_text("committed", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "new file")
        self.assertEqual(self.snapshot()["base_commit"], self.git("rev-parse", "HEAD").decode().strip())

    def test_ignored_assets_blocked(self):
        (self.repo / ".gitignore").write_text("asset.dat\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "ignore")
        (self.repo / "asset.dat").write_bytes(b"required asset")
        with self.assertRaisesRegex(RepoError, "Ignored"):
            self.snapshot()

    def test_lfs_attributes_rejected(self):
        (self.repo / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "lfs attributes")
        with self.assertRaisesRegex(RepoError, "LFS"):
            self.snapshot()

    def test_subdirectory_rejected(self):
        sub = self.repo / "sub"
        sub.mkdir()
        with self.assertRaises(RepoError):
            snapshot_repo(sub, self.root / "runtime")

    def test_output_inside_source_rejected(self):
        with self.assertRaisesRegex(RepoError, "outside"):
            snapshot_repo(self.repo, self.repo / "bundles")

    def test_tree_modes_and_unsafe_paths_rejected(self):
        for mode, path in [(b"120000", b"link"), (b"160000", b"module"),
                           (b"100644", b"nested/.git/config"), (b"100644", b"a\\b")]:
            with self.subTest(path=path), self.assertRaises(RepoError):
                _validate_tree(mode + b" blob " + b"a" * 40 + b"\t" + path + b"\0")

    def test_injected_git_environment_removed(self):
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_DIR": "bad", "GIT_CONFIG_GLOBAL": "bad"}):
            env = git_env()
        self.assertNotIn("GIT_CONFIG_COUNT", env)
        self.assertNotIn("GIT_DIR", env)
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.devnull)


class SandboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.manager = SandboxManager(Path(self.temp.name), "fixture:local")
        self.handle = SandboxHandle("cid", "run1", "job1", "worker1")

    def info(self, running=False):
        return {"Config": {"Labels": {"app": "swarmbridge", "run": "run1", "job": "job1", "profile": "worker1"}},
                "State": {"Running": running, "Pid": 123 if running else 0}}

    def test_foreign_container_is_never_stopped(self):
        info = self.info()
        info["Config"]["Labels"]["run"] = "foreign"
        with patch.object(self.manager, "_inspect", return_value=info), patch.object(self.manager, "_docker") as docker:
            self.assertFalse(self.manager.stop(self.handle))
            docker.assert_not_called()

    def test_stop_requires_observed_stopped_state(self):
        with patch.object(self.manager, "_inspect", return_value=self.info(True)), patch.object(self.manager, "_docker"):
            self.assertFalse(self.manager.stop(self.handle))
        with patch.object(self.manager, "_inspect", return_value=self.info(False)), patch.object(self.manager, "_docker"):
            self.assertTrue(self.manager.stop(self.handle))

    def test_profile_volume_cannot_be_removed(self):
        with patch.object(self.manager, "_inspect", return_value={"Labels": {"app": "swarmbridge", "kind": "profile"}}), patch.object(self.manager, "_docker") as docker:
            with self.assertRaises(SandboxError):
                self.manager.destroy_volume("profile")
            docker.assert_not_called()

    def test_copy_outside_runtime_blocked(self):
        with self.assertRaises(SandboxError):
            self.manager._local(Path(self.temp.name).parent / "outside")

    def test_create_uses_only_named_mounts_and_restrictions(self):
        with patch.object(self.manager, "_volume", return_value={"Labels": {"run": "run1"}}), \
             patch.object(self.manager, "_owned"), \
             patch.object(self.manager, "_docker", return_value=subprocess.CompletedProcess([], 0, b"cid\n", b"")) as docker:
            self.manager._create("work", "run1", "job1", "worker1", "internal", "http://proxy:3128", "image", "profile")
        args = docker.call_args.args
        for expected in ("--read-only", "--init", "--cap-drop", "ALL", "no-new-privileges:true", "internal"):
            self.assertIn(expected, args)
        self.assertNotIn("--publish", args)
        self.assertTrue(all("type=volume" in args[i+1] for i, a in enumerate(args) if a == "--mount"))

    def test_readonly_review_volume_keeps_profile_writable_and_claims_unique_name(self):
        with patch.object(self.manager,'_volume',return_value={'Labels':{'run':'run1'}}), \
             patch.object(self.manager,'_owned'), \
             patch.object(self.manager,'_docker',return_value=subprocess.CompletedProcess([],0,b'cid\n',b'')) as docker:
            self.manager._create('work','run1','job1','worker1','internal',None,'image','profile',read_only=True)
        args=docker.call_args.args
        mounts=[args[i+1] for i,a in enumerate(args) if a=='--mount']
        self.assertIn('type=volume,src=work,dst=/workspace,readonly',mounts)
        self.assertIn('type=volume,src=profile,dst=/home/node',mounts)
        self.assertIn('--name',args)

    def test_foreign_bootstrap_is_not_stopped(self):
        profile = {"id": "worker1", "role": "worker", "provider": "codex", "profile_volume": "home", "bootstrap_container": "bootstrap"}
        with patch.object(self.manager, "_inspect", return_value={"Config": {"Labels": {"com.docker.compose.project": "foreign"}}}), patch.object(self.manager, "_docker") as docker:
            with self.assertRaises(SandboxError):
                self.manager.release_bootstrap(profile)
            docker.assert_not_called()


if __name__ == "__main__":
    unittest.main()
