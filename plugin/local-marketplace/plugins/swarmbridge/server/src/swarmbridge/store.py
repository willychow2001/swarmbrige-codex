"""Durable control-plane state. Each operation owns its SQLite transaction.

Only configuration metadata belongs here: callers must redact event payloads and
must never put credentials in profiles. Reservations survive process restarts.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3


def _now():
    return datetime.now(timezone.utc).isoformat()


RUN_DEFAULTS = dict(status="created", objective="", repo="", base_commit=None,
                    branch=None, checks=[], error=None, metadata={})
TASK_DEFAULTS = dict(kind="implement", objective="", provider=None, model=None,
                     status="queued", depends_on=[], paths=[], review_of=None,
                     attempt=0, base_commit=None, commit=None, error=None,
                     summary=None, artifact=None, metadata={})
PROFILE_FIELDS = {"provider", "role", "volume", "model", "metadata"}


class Store:
    def __init__(self, path):
        self.path = str(Path(path))
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection(initialize=True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS tasks (
                    run_id TEXT NOT NULL REFERENCES runs(id), id TEXT NOT NULL,
                    data TEXT NOT NULL, PRIMARY KEY(run_id,id));
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL REFERENCES runs(id), task_id TEXT,
                    event_type TEXT NOT NULL, actor TEXT NOT NULL,
                    payload TEXT NOT NULL, created_at TEXT NOT NULL,
                    FOREIGN KEY(run_id,task_id) REFERENCES tasks(run_id,id));
                CREATE INDEX IF NOT EXISTS events_replay ON events(run_id,seq);
                CREATE TABLE IF NOT EXISTS commands (
                    run_id TEXT NOT NULL REFERENCES runs(id), key TEXT NOT NULL,
                    command TEXT NOT NULL, payload TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','completed')),
                    result TEXT, PRIMARY KEY(run_id,key));
                CREATE TABLE IF NOT EXISTS profiles (
                    id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    run_id TEXT, task_id TEXT, container_id TEXT,
                    reason TEXT, data TEXT NOT NULL,
                    FOREIGN KEY(run_id,task_id) REFERENCES tasks(run_id,id));
            """)

    @contextmanager
    def _connection(self, write=False, initialize=False):
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        try:
            if initialize:
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _validate(fields, defaults):
        unknown = set(fields) - set(defaults)
        if unknown:
            raise ValueError(f"Unsupported or immutable fields: {sorted(unknown)}")
        for key in ("metadata",):
            if key in fields and not isinstance(fields[key], dict):
                raise ValueError(f"{key} must be a dict")
        for key in ("depends_on", "paths", "checks"):
            if key in fields and not isinstance(fields[key], list):
                raise ValueError(f"{key} must be a list")
        if "checks" in fields and any(not isinstance(c, list) or not c or
                any(not isinstance(a, str) for a in c) for c in fields["checks"]):
            raise ValueError("checks must contain nonempty argv lists")
        if "kind" in fields and fields["kind"] not in ("implement", "review", "repair", "coordinator"):
            raise ValueError("Invalid task kind")
        if "attempt" in fields and (type(fields["attempt"]) is not int or fields["attempt"] < 0):
            raise ValueError("attempt must be a nonnegative integer")
        if "status" in fields:
            allowed = ({"queued", "running", "completed", "failed", "blocked", "cancelled",
                        "reviewed", "integrated"} if defaults is TASK_DEFAULTS else
                       {"created", "planning", "running", "paused", "cancelling", "cancelled",
                        "completed", "failed", "blocked"})
            if fields["status"] not in allowed:
                raise ValueError("Invalid status")
        json.dumps(fields, allow_nan=False)

    @staticmethod
    def _id(value):
        if not isinstance(value, str) or not value:
            raise ValueError("IDs must be nonempty strings")

    @staticmethod
    def _get(db, table, where, args):
        row = db.execute(f"SELECT data FROM {table} WHERE {where}", args).fetchone()
        return json.loads(row["data"]) if row else None

    def create_run(self, run_id: str, data: dict) -> dict:
        self._id(run_id)
        self._validate(data, RUN_DEFAULTS)
        now = _now()
        result = dict(json.loads(json.dumps(RUN_DEFAULTS)), **data, id=run_id, created_at=now, updated_at=now)
        with self._connection(True) as db:
            db.execute("INSERT INTO runs VALUES (?,?)", (run_id, json.dumps(result)))
        return result

    def get_run(self, run_id):
        with self._connection() as db:
            return self._get(db, "runs", "id=?", (run_id,))

    def list_runs(self):
        with self._connection() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT data FROM runs ORDER BY rowid")]

    def update_run(self, run_id, **fields):
        return self._update("runs", "id=?", (run_id,), fields, RUN_DEFAULTS)

    def create_task(self, run_id, spec: dict):
        task_id = spec.get("id")
        self._id(task_id)
        fields = {k: v for k, v in spec.items() if k != "id"}
        self._validate(fields, TASK_DEFAULTS)
        now = _now()
        result = dict(json.loads(json.dumps(TASK_DEFAULTS)), **fields, id=task_id, run_id=run_id,
                      created_at=now, updated_at=now)
        with self._connection(True) as db:
            db.execute("INSERT INTO tasks VALUES (?,?,?)", (run_id, task_id, json.dumps(result)))
        return result

    def get_task(self, run_id, task_id):
        with self._connection() as db:
            return self._get(db, "tasks", "run_id=? AND id=?", (run_id, task_id))

    def tasks(self, run_id):
        with self._connection() as db:
            return [json.loads(r[0]) for r in db.execute(
                "SELECT data FROM tasks WHERE run_id=? ORDER BY rowid", (run_id,))]

    def update_task(self, run_id, task_id, **fields):
        return self._update("tasks", "run_id=? AND id=?", (run_id, task_id), fields, TASK_DEFAULTS)

    def _update(self, table, where, args, fields, defaults):
        self._validate(fields, defaults)
        with self._connection(True) as db:
            result = self._get(db, table, where, args)
            if result is None:
                raise KeyError(args)
            result.update(fields, updated_at=_now())
            db.execute(f"UPDATE {table} SET data=? WHERE {where}", (json.dumps(result), *args))
            return result

    def event(self, run_id, event_type, payload: dict, task_id=None, actor="service"):
        if not isinstance(payload, dict):
            raise ValueError("payload must be a dict")
        serialized = json.dumps(payload, allow_nan=False)
        now = _now()
        with self._connection(True) as db:
            seq = db.execute("INSERT INTO events(run_id,task_id,event_type,actor,payload,created_at) "
                             "VALUES (?,?,?,?,?,?)", (run_id, task_id, event_type, actor, serialized, now)).lastrowid
        return dict(seq=seq, run_id=run_id, task_id=task_id, type=event_type,
                    actor=actor, payload=payload, created_at=now)

    def events(self, run_id, after=0, limit=200):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("Invalid replay cursor or limit")
        with self._connection() as db:
            rows = db.execute("SELECT * FROM events WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?",
                              (run_id, after, limit))
            return [dict(seq=r["seq"], run_id=r["run_id"], task_id=r["task_id"],
                         type=r["event_type"], actor=r["actor"], payload=json.loads(r["payload"]),
                         created_at=r["created_at"]) for r in rows]

    def register_profile(self, profile_id, data: dict):
        self._id(profile_id)
        self._validate(data, PROFILE_FIELDS)
        self._profile_metadata(data.get("metadata", {}))
        now = _now()
        values = dict(provider=None, role=None, volume=None, model=None, metadata={})
        values.update(data, created_at=now, updated_at=now)
        with self._connection(True) as db:
            db.execute("INSERT INTO profiles(id,status,data) VALUES (?,'IDLE',?)",
                       (profile_id, json.dumps(values)))
            return self._profile(db, profile_id)

    @staticmethod
    def _profile_metadata(value):
        """Reject credential-shaped configuration; profile auth stays in volumes."""
        if isinstance(value, dict):
            forbidden = {"token", "access_token", "refresh_token", "id_token", "api_key",
                         "apikey", "secret", "password", "credentials", "authorization"}
            if any(str(key).lower() in forbidden for key in value):
                raise ValueError("Profile metadata cannot contain credentials")
            for child in value.values():
                Store._profile_metadata(child)
        elif isinstance(value, list):
            for child in value:
                Store._profile_metadata(child)

    @staticmethod
    def _profile(db, profile_id):
        row = db.execute("SELECT * FROM profiles WHERE id=?", (profile_id,)).fetchone()
        if row is None:
            return None
        result = json.loads(row["data"])
        result.update({key: row[key] for key in ("id", "status", "run_id", "task_id", "container_id", "reason")})
        return result

    def profile(self, profile_id):
        with self._connection() as db:
            return self._profile(db, profile_id)

    def profiles(self):
        with self._connection() as db:
            return [self._profile(db, row[0]) for row in db.execute("SELECT id FROM profiles ORDER BY rowid")]

    def reserve_profile(self, profile_id, run_id, task_id):
        for value in (profile_id, run_id, task_id):
            self._id(value)
        with self._connection(True) as db:
            profile = self._profile(db, profile_id)
            if profile is None:
                raise KeyError(profile_id)
            if profile["status"] == "RESERVED":
                return (profile["run_id"], profile["task_id"]) == (run_id, task_id)
            if profile["status"] != "IDLE":
                return False
            # Composite FK requires a real task, preventing orphan ownership.
            db.execute("UPDATE profiles SET status='RESERVED',run_id=?,task_id=? WHERE id=?",
                       (run_id, task_id, profile_id))
            return True

    def record_container(self, profile_id, run_id, task_id, container_id):
        for value in (profile_id, run_id, task_id, container_id):
            self._id(value)
        with self._connection(True) as db:
            return db.execute("UPDATE profiles SET container_id=? WHERE id=? AND status='RESERVED' "
                              "AND run_id=? AND task_id=? AND (container_id IS NULL OR container_id=?)",
                              (container_id, profile_id, run_id, task_id, container_id)).rowcount == 1

    def release_profile(self, profile_id, run_id, task_id, cleanup_verified: bool):
        for value in (profile_id, run_id, task_id):
            self._id(value)
        if cleanup_verified is not True:
            return False
        with self._connection(True) as db:
            return db.execute("UPDATE profiles SET status='IDLE',run_id=NULL,task_id=NULL,"
                              "container_id=NULL,reason=NULL WHERE id=? AND status='RESERVED' "
                              "AND run_id=? AND task_id=?", (profile_id, run_id, task_id)).rowcount == 1

    def quarantine_profile(self, profile_id, reason):
        if not isinstance(reason, str) or not reason:
            raise ValueError("A quarantine reason is required")
        with self._connection(True) as db:
            if db.execute("UPDATE profiles SET status='QUARANTINED',reason=? WHERE id=?",
                          (reason, profile_id)).rowcount != 1:
                raise KeyError(profile_id)
            return self._profile(db, profile_id)

    def begin_command(self, run_id, key, command, payload: dict):
        """Claim once; a pending claim remains pending after a caller crash."""
        for value in (run_id, key, command):
            self._id(value)
        if not isinstance(payload, dict):
            raise ValueError("payload must be a dict")
        encoded = json.dumps(payload, sort_keys=True, allow_nan=False)
        with self._connection(True) as db:
            row = db.execute("SELECT command,payload,status,result FROM commands WHERE run_id=? AND key=?",
                             (run_id, key)).fetchone()
            if row is not None:
                if row["command"] != command or row["payload"] != encoded:
                    raise ValueError("Idempotency key is already used for a different command or payload")
                return dict(claimed=False, status=row["status"],
                            result=json.loads(row["result"]) if row["result"] is not None else None)
            db.execute("INSERT INTO commands(run_id,key,command,payload,status) VALUES (?,?,?,?,'pending')",
                       (run_id, key, command, encoded))
            return dict(claimed=True, status="pending", result=None)

    def complete_command(self, run_id, key, result: dict):
        for value in (run_id, key):
            self._id(value)
        if not isinstance(result, dict):
            raise ValueError("result must be a dict")
        encoded = json.dumps(result, sort_keys=True, allow_nan=False)
        with self._connection(True) as db:
            row = db.execute("SELECT status,result FROM commands WHERE run_id=? AND key=?",
                             (run_id, key)).fetchone()
            if row is None:
                raise KeyError((run_id, key))
            if row["status"] == "completed" and row["result"] != encoded:
                raise ValueError("Completed command result is immutable")
            db.execute("UPDATE commands SET status='completed',result=? WHERE run_id=? AND key=?",
                       (encoded, run_id, key))
            return dict(claimed=False, status="completed", result=json.loads(encoded))
