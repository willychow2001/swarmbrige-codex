"""Authenticated loopback HTTP transport. No browser CORS is enabled."""
from contextlib import asynccontextmanager
import asyncio
import json
import os
import secrets
import sqlite3

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

COMMAND_RUN = "__service_commands__"


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str
    objective: str
    checks: list[list[str]] = Field(default_factory=list)


def create_app(engine, token, port, instance):
    store = engine.store
    try:
        store.create_run(COMMAND_RUN, {"objective": "Internal HTTP command ledger"})
    except sqlite3.IntegrityError:
        pass

    @asynccontextmanager
    async def lifespan(app):
        await engine.recover()
        try:
            yield
        finally:
            await engine.shutdown()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=400)

    @app.exception_handler(KeyError)
    async def missing(request, exc):
        return JSONResponse({'detail': 'Run or task not found'}, status_code=404)
    authority = f"127.0.0.1:{port}"
    origin = "http://" + authority

    @app.middleware("http")
    async def authenticate(request, call_next):
        if any(len(request.headers.getlist(name)) > 1 for name in ("host", "origin", "authorization")):
            return JSONResponse({"detail": "Ambiguous security headers"}, status_code=403)
        if request.headers.get("host") != authority:
            return JSONResponse({"detail": "Invalid Host"}, status_code=403)
        if request.headers.get("origin") not in (None, origin):
            return JSONResponse({"detail": "Invalid Origin"}, status_code=403)
        authorization = request.headers.get("authorization", "")
        if not secrets.compare_digest(authorization.encode("utf-8"), ("Bearer " + token).encode("utf-8")):
            return JSONResponse({"detail": "Authentication required"}, status_code=401)
        return await call_next(request)

    def run_or_404(run_id):
        run = None if run_id == COMMAND_RUN else store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "Run not found")
        return run

    async def command(request, run_id, action, payload, execute):
        key = request.headers.get("idempotency-key", "")
        if len(request.headers.getlist("idempotency-key")) != 1 or not key.strip() or len(key) > 200:
            raise HTTPException(400, "A nonempty Idempotency-Key of at most 200 characters is required")
        try:
            claim = store.begin_command(run_id, key, action, payload)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if not claim["claimed"]:
            if claim["status"] == "pending":
                raise HTTPException(409, "Command is pending; inspect run state before further action")
            return claim["result"]
        # An exception leaves a durable pending claim. Never rerun uncertain work.
        result = await execute()
        store.complete_command(run_id, key, result)
        return result

    @app.get("/health")
    async def health():
        return dict(protocol=1, instance=instance, pid=os.getpid())

    @app.get("/runs")
    async def runs():
        return [run for run in store.list_runs() if run["id"] != COMMAND_RUN]

    @app.get("/runs/{run_id}")
    async def run(run_id: str):
        result = run_or_404(run_id)
        return dict(result, tasks=store.tasks(run_id))

    @app.post("/runs")
    async def start(body: StartRequest, request: Request):
        payload = body.model_dump()
        return await command(request, COMMAND_RUN, "start", payload,
                             lambda: engine.start(**payload))

    @app.post("/runs/{run_id}/{action}")
    async def control(run_id: str, action: str, request: Request):
        if action not in {"pause", "resume", "cancel", "steer", "retry"}:
            raise HTTPException(404, "Unknown control")
        run_or_404(run_id)
        try:
            payload = await request.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise HTTPException(400, "A JSON object is required") from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, "A JSON object is required")
        return await command(request, run_id, action, payload,
                             lambda: engine.control(run_id, action, payload))

    @app.get("/runs/{run_id}/events")
    async def events(run_id: str, request: Request):
        run_or_404(run_id)
        try:
            after = int(request.headers.get("last-event-id", "0"))
            if after < 0:
                raise ValueError()
        except ValueError as exc:
            raise HTTPException(400, "Invalid Last-Event-ID") from exc

        async def stream():
            cursor = after
            while not await request.is_disconnected():
                batch = store.events(run_id, after=cursor)
                for event in batch:
                    cursor = event["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=True)}\n\n"
                if not batch:
                    yield ": heartbeat\n\n"
                    await asyncio.sleep(0.5)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get('/runs/{run_id}/history')
    async def history(run_id: str, after: int = 0):
        run_or_404(run_id)
        if after < 0:
            raise HTTPException(400, 'Invalid event cursor')
        return store.events(run_id, after=after, limit=200)

    return app
