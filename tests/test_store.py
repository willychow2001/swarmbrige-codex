import concurrent.futures
from contextlib import closing
import multiprocessing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from swarmbridge.store import Store


def reserve_in_process(args):
    path, task_id = args
    return Store(path).reserve_profile("worker", "r", task_id)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "state.sqlite3")
        self.store = Store(self.path)
        self.store.create_run("r", {"objective": "test", "checks": [["python", "-V"]]})
        for i in range(12):
            self.store.create_task("r", {"id": str(i)})
        self.store.register_profile("worker", {"provider": "codex", "role": "worker", "volume": "dedicated"})

    def test_roundtrip_and_defaults(self):
        task = self.store.update_task("r", "0", paths=["a.py"], metadata={"cost": 0})
        self.assertEqual(task["status"], "queued")
        self.assertEqual(task["attempt"], 0)
        self.assertEqual(self.store.get_task("r", "0"), task)
        self.assertEqual(len(self.store.tasks("r")), 12)
        self.assertEqual(self.store.list_runs()[0]["checks"], [["python", "-V"]])
        self.store.create_run("other", {})
        self.store.create_task("other", {"id": "0"})
        self.assertEqual(self.store.get_task("other", "0")["run_id"], "other")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")

    def test_immutable_unknown_missing_and_duplicate(self):
        for fields in ({"id": "changed"}, {"created_at": "fake"}, {"surprise": True}):
            with self.assertRaises(ValueError):
                self.store.update_run("r", **fields)
            with self.assertRaises(ValueError):
                self.store.update_task("r", "0", **fields)
        with self.assertRaises(KeyError):
            self.store.update_run("missing", status="completed")
        with self.assertRaises(KeyError):
            self.store.update_task("r", "missing", status="completed")
        self.assertIsNone(self.store.get_run("missing"))
        self.assertIsNone(self.store.get_task("r", "missing"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_run("r", {})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_task("r", {"id": "0"})
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.create_task("missing", {"id": "0"})
        with self.assertRaises(ValueError):
            self.store.create_task("r", {})

    def test_validation_and_profiles_do_not_accept_tokens(self):
        for fields in ({"checks": ["shell"]}, {"checks": [[1]]}, {"metadata": []}):
            with self.assertRaises(ValueError):
                self.store.update_run("r", **fields)
        with self.assertRaises(ValueError):
            self.store.update_task("r", "0", kind="anything")
        with self.assertRaises(ValueError):
            self.store.register_profile("bad", {"token": "not-real"})
        with self.assertRaises(ValueError):
            self.store.register_profile("bad", {"metadata": {"nested": [{"refresh_token": "not-real"}]}})
        with self.assertRaises(ValueError):
            self.store.reserve_profile("worker", "r", None)
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.reserve_profile("worker", "r", "missing")

    def test_thread_contention_exactly_one_owner(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(lambda i: self.store.reserve_profile("worker", "r", str(i)), range(12)))
        self.assertEqual(sum(results), 1)
        owner = str(results.index(True))
        self.assertEqual(self.store.profile("worker")["task_id"], owner)
        self.assertTrue(self.store.reserve_profile("worker", "r", owner))

    def test_process_contention_exactly_one_owner(self):
        with multiprocessing.get_context("spawn").Pool(4) as pool:
            results = pool.map(reserve_in_process, [(self.path, str(i)) for i in range(12)])
        self.assertEqual(sum(results), 1)

    def test_cleanup_ownership_and_restart(self):
        self.assertTrue(self.store.reserve_profile("worker", "r", "0"))
        self.assertFalse(self.store.record_container("worker", "r", "1", "c1"))
        self.assertTrue(self.store.record_container("worker", "r", "0", "c1"))
        self.assertFalse(self.store.record_container("worker", "r", "0", "c2"))
        restart = Store(self.path)
        self.assertEqual(restart.profile("worker")["container_id"], "c1")
        self.assertFalse(restart.release_profile("worker", "r", "0", False))
        self.assertFalse(restart.release_profile("worker", "r", "0", 1))
        self.assertFalse(restart.release_profile("worker", "r", "1", True))
        self.assertFalse(restart.reserve_profile("worker", "r", "1"))
        self.assertTrue(restart.release_profile("worker", "r", "0", True))
        self.assertTrue(restart.reserve_profile("worker", "r", "1"))
        restart.quarantine_profile("worker", "cleanup uncertain")
        again = Store(self.path)
        self.assertEqual(again.profiles()[0]["status"], "QUARANTINED")
        self.assertEqual(again.profile("worker")["task_id"], "1")
        self.assertFalse(again.release_profile("worker", "r", "1", True))
        self.assertFalse(again.reserve_profile("worker", "r", "2"))

    def test_parallel_events_order_and_replay(self):
        self.store.create_run("other", {})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            result = list(pool.map(lambda i: self.store.event("r", "progress", {"i": i}, task_id="0"), range(50)))
        other = self.store.event("other", "started", {})
        last = self.store.event("r", "done", {})
        replay = Store(self.path).events("r")
        seqs = [e["seq"] for e in replay]
        self.assertEqual(seqs, sorted(seqs))
        self.assertEqual(len(set(seqs)), 51)
        self.assertEqual(set(e["seq"] for e in result), set(seqs[:-1]))
        self.assertNotIn(other["seq"], seqs)
        self.assertGreater(last["seq"], other["seq"])
        self.assertEqual(self.store.events("r", after=seqs[20], limit=3), replay[21:24])
        self.assertEqual(self.store.events("r", after=last["seq"]), [])
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.event("r", "bad", {}, task_id="missing")

    def test_command_claim_conflict_restart_and_completion(self):
        first = self.store.begin_command("r", "request-1", "pause", {"a": 1, "b": 2})
        self.assertEqual(first, {"claimed": True, "status": "pending", "result": None})
        restart = Store(self.path)
        self.assertEqual(restart.begin_command("r", "request-1", "pause", {"b": 2, "a": 1}),
                         {"claimed": False, "status": "pending", "result": None})
        for command, payload in (("cancel", {"a": 1, "b": 2}), ("pause", {"a": 2})):
            with self.assertRaises(ValueError):
                restart.begin_command("r", "request-1", command, payload)
        completed = restart.complete_command("r", "request-1", {"status": "paused"})
        self.assertEqual(completed, {"claimed": False, "status": "completed", "result": {"status": "paused"}})
        self.assertEqual(restart.complete_command("r", "request-1", {"status": "paused"}), completed)
        self.assertEqual(Store(self.path).begin_command("r", "request-1", "pause", {"a": 1, "b": 2}), completed)
        with self.assertRaises(ValueError):
            restart.complete_command("r", "request-1", {"status": "cancelled"})
        with self.assertRaises(KeyError):
            restart.complete_command("r", "missing", {})
        self.store.create_run("other", {})
        self.assertTrue(self.store.begin_command("other", "request-1", "pause", {})["claimed"])

    def test_parallel_command_claim_exactly_once(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(lambda _: self.store.begin_command("r", "same", "cancel", {}), range(24)))
        self.assertEqual(sum(result["claimed"] for result in results), 1)
        self.assertTrue(all(result["status"] == "pending" for result in results))


if __name__ == "__main__":
    unittest.main()
