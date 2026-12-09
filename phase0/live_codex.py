"""Live, sanitized Codex app-server feasibility checks; not a production adapter."""
import argparse
import collections
import json
import os
import queue
import signal
import subprocess
import threading
import time
from profile_lease import ProfileLease, ProfileLeaseBusy


def emit(check, status, **details):
    print(json.dumps(dict(check=check, status=status, **details)), flush=True)


class Rpc:
    def __init__(self):
        self.proc = subprocess.Popen(
            ["codex", "-c", 'cli_auth_credentials_store="file"', "app-server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, start_new_session=True)
        self.started_ns = time.monotonic_ns()
        self.inbox = queue.Queue()
        self.saved = collections.deque()
        self.next_id = 0
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        for line in self.proc.stdout:
            try:
                value = json.loads(line)
                value["_phase0_received_at"] = time.monotonic()
                self.inbox.put(value)
            except json.JSONDecodeError:
                pass
        self.inbox.put(None)

    def send(self, value):
        self.proc.stdin.write(json.dumps(value) + "\n")
        self.proc.stdin.flush()

    def request(self, method, params):
        self.next_id += 1
        self.send(dict(id=self.next_id, method=method, params=params))
        return self.next_id

    def response(self, request_id, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = self.inbox.get(timeout=min(1, max(.01, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if event is None:
                raise RuntimeError("server_exited")
            if event.get("id") == request_id and "method" not in event:
                if "error" in event:
                    # Preserve only numeric protocol code; no provider message/token.
                    raise RuntimeError("rpc_error_" + str(event["error"].get("code", "unknown")))
                return event.get("result", {})
            self.saved.append(event)
        raise TimeoutError("rpc_response_timeout")

    def event(self, deadline):
        if self.saved:
            return self.saved.popleft()
        while time.monotonic() < deadline:
            try:
                value = self.inbox.get(timeout=min(1, max(.01, deadline - time.monotonic())))
            except queue.Empty:
                continue
            if value is None:
                raise RuntimeError("server_exited")
            return value
        raise TimeoutError("stream_timeout")

    def initialize(self):
        self.response(self.request("initialize", {
            "clientInfo": {"name": "swarm_phase0", "version": "0.0.1"}}))
        self.send({"method": "initialized"})

    def models(self):
        values, cursor = [], None
        for _ in range(20):
            params = {"limit": 100}
            if cursor:
                params["cursor"] = cursor
            result = self.response(self.request("model/list", params))
            values.extend(result.get("data", []))
            cursor = result.get("nextCursor")
            if not cursor:
                return values
        raise RuntimeError("model_pagination_limit")

    def close(self):
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(timeout=5)
        # An exited server can leave children in its process group.
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.killpg(self.proc.pid, 0)
            except ProcessLookupError:
                emit("codex_original_process_group_cleanup", "PASS")
                return True
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            time.sleep(.1)
        emit("codex_original_process_group_cleanup", "FAIL")
        return False


def _run(args):
    rpc = Rpc()
    emit("codex_agent_process_started", "OBSERVED", monotonic_ns=rpc.started_ns)
    passed = False
    try:
        rpc.initialize()
        models = rpc.models()
        choices = [{"model": m.get("model"), "default": bool(m.get("isDefault"))}
                   for m in models if not m.get("hidden")]
        emit("codex_model_discovery", "PASS", models=choices)
        if args.list_models:
            passed = True
        else:
            if args.model == "provider-default":
                eligible = [m for m in choices if m["default"]]
                if len(eligible) != 1:
                    raise RuntimeError("no_unique_provider_default")
                selected = eligible[0]["model"]
            else:
                selected = args.model
                if selected not in [m["model"] for m in choices]:
                    raise RuntimeError("configured_model_unavailable")
            emit("codex_model_selection", "SELECTED", model=selected,
                 policy=args.model, substitution=False)
            result = rpc.response(rpc.request("thread/start", {
                "model": selected, "cwd": "/tmp", "approvalPolicy": "never",
                "sandbox": "read-only", "ephemeral": True}))
            actual_model = result.get("model")
            if actual_model != selected:
                raise RuntimeError("model_provenance_missing_or_mismatched")
            emit("codex_model_provenance", "PASS", model=actual_model)
            thread_id = result["thread"]["id"]
            count = 300 if args.cancel else 8
            prompt = (f"Without using tools, write numbered lines from 1 through {count}. "
                      "Each line should contain a short original sentence about software testing.")
            started = time.monotonic()
            turn_result = rpc.response(rpc.request("turn/start", {
                "threadId": thread_id, "input": [{"type": "text", "text": prompt}]}))
            turn_id = turn_result["turn"]["id"]
            deadline = started + 120
            deltas, chars, interrupt_id = 0, 0, None
            interrupt_ack = False
            terminal_status = None
            first_delta_ms = None
            tool_activity = False
            error_category = None
            while terminal_status is None or (args.cancel and not interrupt_ack):
                event = rpc.event(deadline)
                if interrupt_id is not None and event.get("id") == interrupt_id:
                    if "error" in event:
                        raise RuntimeError("interrupt_rejected")
                    interrupt_ack = True
                method, params = event.get("method"), event.get("params", {})
                error = params.get("error") if method == "error" else None
                if method == "turn/completed":
                    error = params.get("turn", {}).get("error")
                if error:
                    # Classify only; never output raw provider errors/accounts.
                    diagnostic = json.dumps(error).lower()
                    if "workspace" in diagnostic and ("out of credits" in diagnostic or "credits exhausted" in diagnostic):
                        error_category = "workspace_credits_exhausted"
                    elif "usagelimit" in diagnostic or "usage limit" in diagnostic or "quota" in diagnostic:
                        error_category = "usage_limit"
                    elif "rate limit" in diagnostic or "ratelimit" in diagnostic:
                        error_category = "rate_limit"
                    elif "unauthorized" in diagnostic or "authentication" in diagnostic:
                        error_category = "authentication"
                    else:
                        error_category = "provider_error_unspecified"
                # Deny reverse tool requests. Built-in tools can execute without
                # reverse requests; detect their start below and cancel/fail.
                if "id" in event and method:
                    rpc.send({"id": event["id"], "error": {
                        "code": -32601, "message": "Probe does not authorize tool requests"}})
                if params.get("threadId") != thread_id:
                    continue
                if method == "item/started":
                    item_type = params.get("item", {}).get("type")
                    if item_type not in ("userMessage", "agentMessage", "reasoning", "contextCompaction"):
                        tool_activity = True
                        emit("codex_probe_tool_activity", "FAIL", item_type=item_type)
                        if interrupt_id is None:
                            interrupt_id = rpc.request("turn/interrupt", {
                                "threadId": thread_id, "turnId": turn_id})
                if method == "item/agentMessage/delta" and params.get("delta"):
                    deltas += 1
                    chars += len(params["delta"])
                    if first_delta_ms is None:
                        first_delta_ms = round((event["_phase0_received_at"] - started) * 1000)
                        emit("codex_first_content", "OBSERVED", milliseconds=first_delta_ms)
                    if args.cancel and interrupt_id is None:
                        interrupt_id = rpc.request("turn/interrupt", {
                            "threadId": thread_id, "turnId": turn_id})
                if method == "turn/completed":
                    terminal_status = params.get("turn", {}).get("status", "unknown")
            expected = "interrupted" if args.cancel else "completed"
            passed = deltas > 0 and terminal_status == expected and not tool_activity
            emit("codex_live_cancel" if args.cancel else "codex_live_stream",
                 "PASS" if passed else "FAIL", model=selected, deltas=deltas,
                 characters=chars, terminal_status=terminal_status,
                 interrupt_ack=interrupt_ack, first_delta_ms=first_delta_ms)
            if error_category:
                emit("codex_provider_error_category", "BLOCKED" if not passed else "RECOVERED",
                     category=error_category)
    except (RuntimeError, TimeoutError, OSError, KeyError) as exc:
        # Exception values are locally generated labels; OSError text may contain
        # private paths, so print its type only.
        reason = str(exc) if type(exc) in (RuntimeError, TimeoutError) else type(exc).__name__
        emit("codex_live_probe", "BLOCKED", reason=reason)
    finally:
        clean = rpc.close()
        emit("codex_probe_finished", "OBSERVED", monotonic_ns=time.monotonic_ns())
    return 0 if passed and clean else 2


def main(args):
    try:
        with ProfileLease("/home/node/.codex", "codex", timeout_seconds=5):
            return _run(args)
    except ProfileLeaseBusy:
        emit("codex_profile_admission", "BLOCKED", reason="dedicated_profile_busy")
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--list-models", action="store_true")
    parser.add_argument("--model", default="provider-default")
    parser.add_argument("--cancel", action="store_true")
    raise SystemExit(main(parser.parse_args()))
