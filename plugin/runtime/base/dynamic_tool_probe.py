"""Harmless experimental app-server dynamic-tool round trip; Phase 0 only.

Protocol sources (pinned to the installed CLI release):
https://learn.chatgpt.com/docs/app-server#dynamic-tool-calls-experimental
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/DynamicToolSpec.ts
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/DynamicToolFunctionSpec.ts
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/DynamicToolCallParams.ts
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/DynamicToolCallResponse.ts
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/DynamicToolCallOutputContentItem.ts
https://raw.githubusercontent.com/openai/codex/rust-v0.173.0/codex-rs/app-server-protocol/schema/typescript/v2/ThreadItem.ts

No raw model text, reasoning, provider errors, credentials, or settings are read
or printed by this client. Built-in tool detection is not execution prevention.
"""
import json
import time

from live_codex import Rpc, emit
from profile_lease import ProfileLease, ProfileLeaseBusy


MODEL = "gpt-6.2-sol"
TOOL = "phase0_ping"
INPUT_NONCE = "phase0-request"
RETURNED_NONCE = "phase0-host-reply-7f3c"
ARGUMENTS = {"nonce": INPUT_NONCE}
OUTPUT_ITEMS = [{"type": "inputText", "text": json.dumps({
    "nonce": RETURNED_NONCE, "ok": True}, separators=(",", ":"))}]


def _run():
    rpc = None
    started = time.monotonic()
    deadline = started + 90
    passed = clean = model_verified = dynamic_success = nonce_observed = False
    callbacks = starts = completions = deltas = characters = 0
    terminal_status = None
    failure = None
    thread_id = turn_id = item_id = call_id = None
    callback_sent_at = None
    final_texts = []

    def request(method, params):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("probe_deadline")
        return rpc.response(rpc.request(method, params), timeout=min(30, remaining))

    def check_scope(params):
        if params.get("threadId") != thread_id or params.get("turnId") != turn_id:
            raise RuntimeError("tool_or_item_scope_mismatch")

    def check_tool(value):
        if value.get("tool") != TOOL or value.get("arguments") != ARGUMENTS:
            raise RuntimeError("tool_name_or_arguments_mismatch")
        if value.get("namespace") is not None:
            raise RuntimeError("unexpected_tool_namespace")

    try:
        rpc = Rpc()
        request("initialize", {
            "clientInfo": {"name": "swarm_phase0_dynamic_tool", "version": "0.0.1"},
            "capabilities": {"experimentalApi": True}})
        rpc.send({"method": "initialized"})
        result = request("thread/start", {
            "model": MODEL, "cwd": "/tmp", "approvalPolicy": "never",
            "sandbox": "read-only", "ephemeral": True,
            "dynamicTools": [{
                "type": "function", "name": TOOL,
                "description": "Harmless host echo probe. Call once using the fixed input nonce; returns a host-generated nonce.",
                "inputSchema": {"type": "object", "properties": {
                    "nonce": {"type": "string", "enum": [INPUT_NONCE]}},
                    "required": ["nonce"], "additionalProperties": False}}]})
        if result.get("model") != MODEL:
            raise RuntimeError("model_provenance_missing_or_mismatched")
        model_verified = True
        thread_id = result["thread"]["id"]
        emit("codex_dynamic_tool_model_provenance", "PASS", model=MODEL)
        result = request("turn/start", {
            "threadId": thread_id, "input": [{"type": "text", "text": (
                f"Invoke {TOOL} exactly once with nonce {INPUT_NONCE}. "
                "Use no other tools, commands, searches, or agents. "
                "After that tool returns, report only the nonce from its returned JSON. "
                "Do not guess or repeat the input nonce.")} ]})
        turn_id = result["turn"]["id"]

        while terminal_status is None:
            if time.monotonic() >= deadline:
                raise TimeoutError("probe_deadline")
            event = rpc.event(deadline)
            method = event.get("method")
            params = event.get("params", {})
            if "id" in event and method:
                if method != "item/tool/call":
                    rpc.send({"id": event["id"], "error": {
                        "code": -32601, "message": "Only the declared probe callback is permitted"}})
                    raise RuntimeError("unexpected_server_request")
                check_scope(params)
                check_tool(params)
                callbacks += 1
                call_id = params.get("callId")
                if callbacks != 1 or starts != 1 or not call_id or call_id != item_id:
                    rpc.send({"id": event["id"], "error": {
                        "code": -32602, "message": "Probe callback correlation failed"}})
                    raise RuntimeError("callback_count_or_correlation_mismatch")
                rpc.send({"id": event["id"], "result": {
                    "contentItems": OUTPUT_ITEMS, "success": True}})
                callback_sent_at = time.monotonic()
                emit("codex_dynamic_tool_callback", "OBSERVED", callbacks=callbacks,
                     tool_name_verified=True, arguments_verified=True,
                     thread_turn_verified=True, call_item_verified=True)
                continue
            if method in ("item/started", "item/completed", "item/agentMessage/delta"):
                check_scope(params)
            if method in ("item/started", "item/completed"):
                item = params.get("item", {})
                item_type = item.get("type")
                if item_type == "dynamicToolCall":
                    check_tool(item)
                    if method == "item/started":
                        starts += 1
                        item_id = item.get("id")
                        if starts != 1 or not item_id or item.get("status") != "inProgress":
                            raise RuntimeError("unexpected_dynamic_item_start")
                    else:
                        completions += 1
                        if (completions != 1 or callbacks != 1 or item.get("id") != call_id
                                or item.get("status") != "completed" or item.get("success") is not True
                                or item.get("contentItems") != OUTPUT_ITEMS):
                            raise RuntimeError("dynamic_item_result_mismatch")
                        dynamic_success = True
                elif item_type == "functionCallOutput":
                    if (callbacks != 1 or item.get("name") != TOOL
                            or item.get("namespace") is not None):
                        raise RuntimeError("unexpected_function_output")
                elif item_type not in ("userMessage", "agentMessage", "reasoning", "plan"):
                    emit("codex_dynamic_tool_other_activity", "FAIL", prevention=False)
                    raise RuntimeError("unexpected_builtin_or_unknown_item")
                if item_type == "agentMessage" and method == "item/completed":
                    text = item.get("text")
                    if callback_sent_at is not None and isinstance(text, str):
                        final_texts.append(text)
            elif method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str) and delta:
                    deltas += 1
                    characters += len(delta)
            elif method == "turn/completed":
                if params.get("threadId") != thread_id or params.get("turn", {}).get("id") != turn_id:
                    raise RuntimeError("terminal_turn_scope_mismatch")
                terminal_status = params.get("turn", {}).get("status")
            elif method == "error":
                raise RuntimeError("provider_error_notification")
        nonce_observed = RETURNED_NONCE in "\n".join(final_texts)
        passed = (model_verified and callbacks == starts == completions == 1
                  and dynamic_success and nonce_observed and terminal_status == "completed")
    except (RuntimeError, TimeoutError, OSError, KeyError, TypeError, ValueError) as exc:
        failure = str(exc) if type(exc) in (RuntimeError, TimeoutError) else type(exc).__name__
    finally:
        if rpc is not None:
            try:
                clean = rpc.close()
            except OSError:
                clean = False
    passed = passed and clean
    emit("codex_dynamic_tool_roundtrip", "PASS" if passed else "FAIL", model=MODEL,
         model_verified=model_verified, callbacks=callbacks, item_starts=starts,
         item_completions=completions, tool_success=dynamic_success,
         returned_nonce_observed=nonce_observed, deltas=deltas, characters=characters,
         completed=terminal_status == "completed", original_group_cleanup=clean,
         milliseconds=round((time.monotonic() - started) * 1000), failure=failure)
    return 0 if passed else 2


def main():
    try:
        with ProfileLease("/home/node/.codex", "codex", timeout_seconds=5):
            return _run()
    except ProfileLeaseBusy:
        emit("codex_dynamic_tool_roundtrip", "BLOCKED", reason="dedicated_profile_busy")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
