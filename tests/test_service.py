import asyncio
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from swarmbridge.service import COMMAND_RUN, create_app
from swarmbridge.store import Store


class FakeEngine:
    def __init__(self, path):
        self.store = Store(path)
        self.starts = 0
        self.controls = 0
        self.recovered = self.stopped = False

    async def recover(self):
        self.recovered = True

    async def shutdown(self):
        self.stopped = True

    async def start(self, repo, objective, checks):
        self.starts += 1
        return self.store.create_run(f"r{self.starts}", dict(repo=repo, objective=objective, checks=checks))

    async def control(self, run_id, action, payload):
        self.controls += 1
        if payload.get("fail"):
            raise ValueError("uncertain command outcome")
        return self.store.update_run(run_id, status={"pause": "paused", "resume": "running"}.get(action, "cancelled"))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = FakeEngine(Path(self.tmp.name) / "state.db")
        self.app = create_app(self.engine, "fixture-token", 4567, "fixture-instance")
        self.client = TestClient(self.app, base_url="http://127.0.0.1:4567",
                                 headers={"Authorization": "Bearer fixture-token"})
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def start(self, key="start-1"):
        return self.client.post("/runs", json={"repo": "/fixture", "objective": "fixture", "checks": []},
                                headers={"Idempotency-Key": key})

    def test_auth_host_origin_and_hidden_schema(self):
        self.assertTrue(self.engine.recovered)
        self.assertEqual(self.client.get("/health").json()["instance"], "fixture-instance")
        for headers, status in [({"Authorization": ""}, 401), ({"Authorization": "Bearer wrong"}, 401),
                                ({"Host": "localhost:4567"}, 403), ({"Host": "127.0.0.1:99"}, 403),
                                ({"Origin": "https://evil.invalid"}, 403), ({"Origin": "null"}, 403)]:
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get("/health", headers=headers).status_code, status)
        self.assertEqual(self.client.get("/health", headers={"Origin": "http://127.0.0.1:4567"}).status_code, 200)
        self.assertEqual(self.client.get("/health", headers=[("Host", "127.0.0.1:4567"), ("Host", "evil")]).status_code, 403)
        response = self.client.options("/runs", headers={"Origin": "https://evil.invalid"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assertEqual(self.client.get("/openapi.json").status_code, 404)

    def test_start_and_control_durable_replay_and_conflict(self):
        first = self.start()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(self.start().json(), first.json())
        self.assertEqual(self.engine.starts, 1)
        self.assertEqual(len(self.client.get("/runs").json()), 1)
        self.assertEqual(self.client.get(f"/runs/{COMMAND_RUN}").status_code, 404)
        self.assertEqual(self.client.post("/runs", json={"repo": "/different", "objective": "fixture"},
                                         headers={"Idempotency-Key": "start-1"}).status_code, 409)
        headers = {"Idempotency-Key": "pause-1"}
        paused = self.client.post("/runs/r1/pause", json={}, headers=headers)
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(self.client.post("/runs/r1/pause", json={}, headers=headers).json(), paused.json())
        self.assertEqual(self.engine.controls, 1)
        self.assertEqual(self.client.post("/runs/r1/resume", json={}, headers=headers).status_code, 409)
        self.assertEqual(self.client.post("/runs/r1/pause", json={"new": True}, headers=headers).status_code, 409)
        # A new app/process sees the same completed result without executing again.
        restarted = FakeEngine(Path(self.tmp.name) / "state.db")
        with TestClient(create_app(restarted, "new-token", 4567, "new-instance"),
                        base_url="http://127.0.0.1:4567", headers={"Authorization": "Bearer new-token"}) as client:
            self.assertEqual(client.post("/runs/r1/pause", json={}, headers=headers).json(), paused.json())
            self.assertEqual(restarted.controls, 0)
            self.assertEqual(client.post("/runs", json={"repo": "/fixture", "objective": "fixture", "checks": []},
                                         headers={"Idempotency-Key": "start-1"}).json(), first.json())
            self.assertEqual(restarted.starts, 0)
        self.assertTrue(restarted.stopped)

    def test_required_keys_pending_claim_and_request_validation(self):
        self.assertEqual(self.client.post("/runs", json={"repo": "x", "objective": "x"}).status_code, 400)
        self.assertEqual(self.client.post("/runs", json={"repo": "x", "objective": "x", "unexpected": 1},
                                         headers={"Idempotency-Key": "bad"}).status_code, 422)
        self.start()
        self.assertEqual(self.client.post("/runs/r1/pause", json={}).status_code, 400)
        self.assertEqual(self.client.post("/runs/r1/pause", json=[], headers={"Idempotency-Key": "array"}).status_code, 400)
        self.assertEqual(self.client.post("/runs/missing/pause", json={}, headers={"Idempotency-Key": "missing"}).status_code, 404)
        headers = {"Idempotency-Key": "uncertain"}
        self.assertEqual(self.client.post("/runs/r1/pause", json={"fail": True}, headers=headers).status_code, 400)
        self.assertEqual(self.client.post("/runs/r1/pause", json={"fail": True}, headers=headers).status_code, 409)
        self.assertEqual(self.engine.controls, 1)
        self.engine.store.begin_command(COMMAND_RUN, "pending-start", "start",
                                        {"repo": "/fixture", "objective": "fixture", "checks": []})
        self.assertEqual(self.start("pending-start").status_code, 409)
        self.assertEqual(self.engine.starts, 1)
        restarted = FakeEngine(Path(self.tmp.name) / "state.db")
        with TestClient(create_app(restarted, "new-token", 4567, "new-instance"),
                        base_url="http://127.0.0.1:4567", headers={"Authorization": "Bearer new-token"}) as client:
            self.assertEqual(client.post("/runs/r1/pause", json={"fail": True}, headers=headers).status_code, 409)
            self.assertEqual(client.post("/runs", json={"repo": "/fixture", "objective": "fixture", "checks": []},
                                         headers={"Idempotency-Key": "pending-start"}).status_code, 409)
            self.assertEqual(restarted.starts, 0)
            self.assertEqual(restarted.controls, 0)

    def test_history_cursor_and_run_isolation(self):
        self.start()
        a = self.engine.store.event("r1", "a", {"value": 1})
        self.engine.store.create_run("other", {})
        self.engine.store.event("other", "unrelated", {})
        b = self.engine.store.event("r1", "b", {"value": 2})
        response = self.client.get(f"/runs/r1/history?after={a['seq']}")
        self.assertEqual(response.json(), [b])
        self.assertEqual(self.client.get("/runs/r1/history?after=-1").status_code, 400)
        self.assertEqual(self.client.get("/runs/r1/events", headers={"Last-Event-ID": "invalid"}).status_code, 400)
        self.assertEqual(self.client.get("/runs/missing/history").status_code, 404)

    def test_sse_replays_after_cursor(self):
        self.start()
        first = self.engine.store.event("r1", "one", {})
        second = self.engine.store.event("r1", "two", {})
        endpoint = next(route.endpoint for route in self.app.routes if getattr(route, "path", "") == "/runs/{run_id}/events")

        class Request:
            headers = {"last-event-id": str(first["seq"])}
            async def is_disconnected(self):
                return False

        async def read_one():
            response = await endpoint("r1", Request())
            try:
                return await anext(response.body_iterator)
            finally:
                await response.body_iterator.aclose()

        chunk = asyncio.run(read_one())
        self.assertIn(f"id: {second['seq']}\n", chunk)
        self.assertIn('"type": "two"', chunk)
