"""Sanitized Linux-container agy stream/cancel spike; not a production adapter.

Uses the documented init/step_update/result NDJSON protocol. Plan mode is
requested, but tool detection is observational and does not prevent execution.
No provider text, account metadata, stderr, or credentials are printed.
"""
import argparse
import json
import os
import queue
import signal
import subprocess
import threading
import time
import re
import tempfile
from profile_lease import ProfileLease, ProfileLeaseBusy


def emit(check, status, **details):
    print(json.dumps(dict(check=check, status=status, **details)), flush=True)


def process_snapshot():
    """PID + start ticks only; never read command lines or environments."""
    found = set()
    for name in os.listdir("/proc"):
        if not name.isdecimal():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8") as source:
                fields = source.read().rsplit(")", 1)[1].split()
            found.add((int(name), fields[19]))
        except FileNotFoundError:
            continue
        except (PermissionError, IndexError, OSError):
            raise RuntimeError("process_snapshot_incomplete") from None
    return found


def send_signal(proc, sig):
    try:
        os.killpg(proc.pid, sig)
        return True
    except ProcessLookupError:
        return False


def group_exists(proc):
    try:
        os.killpg(proc.pid, 0)
        return True
    except ProcessLookupError:
        return False


def cleanup(proc, deadline):
    """Only our original group is signaled; detached processes are reported."""
    if group_exists(proc):
        send_signal(proc, signal.SIGTERM)
        grace = min(deadline, time.monotonic() + 5)
        while time.monotonic() < grace:
            proc.poll()  # Reap our direct child before checking the group.
            if not group_exists(proc):
                break
            time.sleep(.05)
        if group_exists(proc):
            send_signal(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        emit("agy_original_process_group_cleanup", "FAIL")
        return False
    clean = not group_exists(proc)
    emit("agy_original_process_group_cleanup", "PASS" if clean else "FAIL")
    return clean


def reader(proc, inbox):
    try:
        while True:
            line = proc.stdout.readline(1048577)
            received = time.monotonic()
            if not line:
                inbox.put((received, "eof", None))
                return
            if len(line) > 1048576:
                inbox.put((received, "invalid", None))
                return
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                inbox.put((received, "invalid", None))
                return
            if not isinstance(value, dict):
                inbox.put((received, "invalid", None))
                return
            inbox.put((received, "event", value))
    except (OSError, UnicodeError):
        inbox.put((time.monotonic(), "invalid", None))


def _run(args):
    proc = None
    baseline = None
    passed = False
    clean = False
    residual_clean = False
    started = time.monotonic()
    deadline = started + 120
    deltas = characters = events = 0
    first_content = terminal_at = signal_at = None
    terminal_status = None
    explicit_cancel_error = False
    completed_at = None
    signal_sent = forced_kill = False
    init_seen = model_verified = tool_activity = False
    log_path = None
    try:
        if os.name != "posix" or not os.path.isdir("/proc"):
            raise RuntimeError("linux_container_required")
        baseline = process_snapshot()
        log_fd, log_path = tempfile.mkstemp(prefix="phase0-agy-", suffix=".log", dir="/tmp")
        os.close(log_fd)
        count = 300 if args.cancel else 8
        prompt = (f"Without using any tools, write numbered lines from 1 through {count}. "
                  "Each line must contain a short original sentence about software testing.")
        proc = subprocess.Popen(
            ["agy", "--mode", "plan", "--model", args.model, "--log-file", log_path, "-p", prompt,
             "--output-format", "stream-json"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            start_new_session=True)
        emit("agy_agent_process_started", "OBSERVED", monotonic_ns=time.monotonic_ns())
        inbox = queue.Queue()
        threading.Thread(target=reader, args=(proc, inbox), daemon=True).start()
        while True:
            now = time.monotonic()
            if now >= deadline:
                send_signal(proc, signal.SIGKILL)
                raise TimeoutError("lifetime_limit")
            if signal_at is not None and now >= signal_at + 5 and proc.poll() is None:
                forced_kill = send_signal(proc, signal.SIGKILL) or forced_kill
            try:
                received, kind, event = inbox.get(timeout=min(.1, deadline - now))
            except queue.Empty:
                continue
            if kind == "eof":
                break
            if kind == "invalid":
                raise RuntimeError("invalid_ndjson")
            events += 1
            if events > 10000:
                raise RuntimeError("event_limit")
            if terminal_at is not None:
                raise RuntimeError("events_after_terminal_result")
            name = event.get("event")
            if name == "init":
                if init_seen or events != 1:
                    raise RuntimeError("invalid_init_order")
                init_seen = True
                metadata = event.get("init")
                if not isinstance(metadata, dict):
                    raise RuntimeError("invalid_init_payload")
                actual = metadata.get("model")
                if actual is not None and actual != args.model:
                    raise RuntimeError("model_substitution")
                model_verified = actual == args.model
                emit("agy_model_provenance", "PASS" if model_verified else "UNVERIFIED",
                     requested_model=args.model, metadata_present=actual is not None)
            elif not init_seen:
                raise RuntimeError("missing_init")
            elif name == "step_update":
                step = event.get("step_update")
                if not isinstance(step, dict):
                    raise RuntimeError("invalid_step_payload")
                if (step.get("step_type") == "tool" or step.get("tool_name")
                        or "tool_info" in step or "subagent_info" in step):
                    tool_activity = True
                    emit("agy_tool_activity", "FAIL", prevention=False)
                    send_signal(proc, signal.SIGTERM)
                    raise RuntimeError("unexpected_tool_activity")
                delta = step.get("text_delta")
                if step.get("step_type") == "agent_response" and isinstance(delta, str) and delta:
                    deltas += 1
                    characters += len(delta)
                    if first_content is None:
                        first_content = received
                        emit("agy_first_content", "OBSERVED",
                             milliseconds=round((received - started) * 1000))
                    if args.cancel and signal_at is None:
                        # Check process liveness immediately before signaling. A
                        # queued natural SUCCESS still makes cancellation fail.
                        if proc.poll() is not None:
                            raise RuntimeError("completed_before_cancel_signal")
                        signal_at = time.monotonic()
                        cancel_signal = signal.SIGKILL if args.cancel_mode == "kill" else signal.SIGTERM
                        forced_kill = args.cancel_mode == "kill"
                        signal_sent = send_signal(proc, cancel_signal)
                        if not signal_sent:
                            raise RuntimeError("cancel_signal_not_delivered")
            elif name == "result":
                result = event.get("result")
                if not isinstance(result, dict):
                    raise RuntimeError("invalid_result_payload")
                # Do not print unknown provider statuses or error strings.
                raw_status = result.get("status")
                terminal_status = raw_status if raw_status in {
                    "SUCCESS", "ERROR", "CANCELLED", "CANCELED", "TIMEOUT"} else "UNKNOWN"
                terminal_at = received
                error = result.get("error")
                if isinstance(error, dict):
                    error = error.get("message")
                if isinstance(error, str):
                    # agy may handle SIGTERM and return ERROR/1 rather than
                    # expose a negative signal exit. Recognize only narrow,
                    # explicit cancellation messages; never log raw errors.
                    error_lower = error.lower()
                    explicit_cancel_error = any(label in error_lower for label in (
                        "context canceled", "context cancelled", "operation canceled",
                        "operation cancelled", "request canceled", "request cancelled"))
            else:
                raise RuntimeError("unsupported_event_type")
        try:
            returncode = proc.wait(timeout=max(.01, min(2, deadline - time.monotonic())))
            completed_at = time.monotonic()
        except subprocess.TimeoutExpired:
            raise RuntimeError("stdout_closed_but_process_live") from None
        stream_observed = first_content is not None and (
            terminal_at is None or first_content < terminal_at)
        if args.cancel:
            # A normal exit with a generic ERROR is not proof that our signal
            # interrupted the task. Require signal exit or explicit cancellation.
            explicit_error_after_signal = (explicit_cancel_error and terminal_at is not None
                                           and signal_at is not None and terminal_at >= signal_at)
            cancelled = (returncode in (-signal.SIGTERM, -signal.SIGKILL)
                         or terminal_status in ("CANCELLED", "CANCELED")
                         or explicit_error_after_signal)
            passed = (init_seen and model_verified and stream_observed and signal_sent
                      and cancelled and terminal_status != "SUCCESS" and not tool_activity)
        else:
            passed = (init_seen and model_verified and stream_observed
                      and terminal_status == "SUCCESS" and returncode == 0 and not tool_activity)
        emit("agy_live_cancel" if args.cancel else "agy_live_stream", "PASS" if passed else "FAIL",
             requested_model=args.model, model_verified=model_verified,
             deltas=deltas, characters=characters,
             terminal_status=terminal_status or "NO_RESULT",
             exit_code=returncode, signal_sent=signal_sent, forced_kill=forced_kill,
             cancel_mode=args.cancel_mode if args.cancel else None,
             explicit_cancellation_error=explicit_cancel_error,
             stop_delay_ms=None if signal_at is None else round((completed_at-signal_at)*1000),
             first_delta_ms=None if first_content is None else round((first_content - started) * 1000))
    except (RuntimeError, TimeoutError, OSError, ValueError) as exc:
        reason = str(exc) if type(exc) in (RuntimeError, TimeoutError) else type(exc).__name__
        emit("agy_live_probe", "BLOCKED", reason=reason)
    finally:
        if proc is not None:
            try:
                clean = cleanup(proc, deadline)
            except OSError:
                emit("agy_original_process_group_cleanup", "FAIL")
        if baseline is not None:
            try:
                residual = process_snapshot() - baseline
                residual_clean = not residual
                emit("agy_new_process_residuals", "PASS" if residual_clean else "INCONCLUSIVE",
                     count=len(residual), pids=sorted(pid for pid, _ in residual),
                     unrelated_new_processes_not_killed=True)
            except (OSError, RuntimeError):
                emit("agy_new_process_residuals", "INCONCLUSIVE")
        if log_path is not None:
            try:
                with open(log_path, "rb") as log_stream:
                    log_stream.seek(max(0, os.fstat(log_stream.fileno()).st_size-2097152))
                    diagnostic = log_stream.read().decode("utf-8", "replace")
                refresh_lines = re.findall(r"(?im)^.*(?:token refreshed|refreshed access token).*$", diagnostic)
                expiry_times = []
                for line in refresh_lines:
                    expiry_times.extend(re.findall(
                        r"new expiry[=: ]+([0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9:.]+(?:Z|[+-][0-9:]+)?)", line, re.I))
                emit("agy_native_refresh_diagnostic", "OBSERVED" if refresh_lines else "NOT_OBSERVED",
                     event_count=len(refresh_lines), expiry_timestamps=expiry_times[-5:],
                     raw_logs_suppressed=True, diagnostic_contract_stable=False)
            except OSError:
                emit("agy_native_refresh_diagnostic", "UNAVAILABLE")
            finally:
                try:
                    os.unlink(log_path)
                except OSError:
                    pass
    emit("agy_probe_finished", "OBSERVED", monotonic_ns=time.monotonic_ns())
    return 0 if passed and clean and residual_clean else 2


def main(args):
    try:
        with ProfileLease("/home/node/.gemini/antigravity-cli", "gemini", timeout_seconds=5):
            return _run(args)
    except ProfileLeaseBusy:
        emit("agy_profile_admission", "BLOCKED", reason="dedicated_profile_busy")
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--cancel", action="store_true")
    parser.add_argument("--cancel-mode", choices=("terminate", "kill"), default="terminate")
    raise SystemExit(main(parser.parse_args()))
