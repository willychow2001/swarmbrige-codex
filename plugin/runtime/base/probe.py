"""Phase 0 probes. Never print credentials or raw provider output."""
import argparse
import errno
import json
import os
import queue
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request


def emit(check, status, **details):
    print(json.dumps(dict(check=check, status=status, **details)), flush=True)


def network():
    failures = 0
    # Both variants must be removed; urllib consults proxy bypass rules even
    # when the opener has an explicit proxy configuration.
    os.environ.pop("NO_PROXY", None)
    os.environ.pop("no_proxy", None)
    tests = [("allowed_proxy", "https://developers.openai.com", True),
             ("denied_proxy", "https://example.com", False),
             ("private_proxy", "https://127.0.0.1", False)]
    for name, url, allowed in tests:
        try:
            with urllib.request.urlopen(url, timeout=15) as response:
                response.read(1)
            ok = allowed
            reason = "connected"
        except urllib.error.HTTPError as exc:
            # Origin HTTP responses still establish TLS connectivity.
            ok = allowed
            reason = "origin_http_" + str(exc.code)
        except Exception as exc:
            # Only an explicit proxy denial proves allowlist enforcement.
            reason = "proxy_denied" if "403 Forbidden" in str(exc) else type(exc).__name__
            ok = not allowed and reason == "proxy_denied"
        emit(name, "PASS" if ok else "FAIL", outcome=reason)
        failures += not ok
    for name, host, port in [("direct_internet", "1.1.1.1", 443)]:
        outcome = "reachable"
        try:
            with socket.create_connection((host, port), timeout=3):
                pass
            ok = False
        except OSError as exc:
            ok = exc.errno in (errno.ENETUNREACH, errno.EHOSTUNREACH)
            outcome = "route_unreachable" if ok else "inconclusive_" + type(exc).__name__
        emit(name, "PASS" if ok else "FAIL", outcome=outcome,
             note="Single endpoint probe; not exhaustive isolation proof")
        failures += not ok
    emit("host_and_peer_isolation", "NOT_RUN", reason="Needs controlled reachable host and sibling listeners")
    return int(bool(failures))


def codex():
    proc = subprocess.Popen(["codex", "app-server", "--listen", "stdio://"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    messages = queue.Queue()
    def read():
        for line in proc.stdout:
            try:
                messages.put(json.loads(line))
            except json.JSONDecodeError:
                pass
    threading.Thread(target=read, daemon=True).start()
    def send(value):
        proc.stdin.write(json.dumps(value) + "\n")
        proc.stdin.flush()
    def reply(request_id):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                value = messages.get(timeout=1)
            except queue.Empty:
                continue
            if value.get("id") == request_id:
                return value
        raise TimeoutError("app-server response timeout")
    try:
        send({"id": 1, "method": "initialize", "params": {
            "clientInfo": {"name": "swarm_phase0", "version": "0.0.1"}}})
        response = reply(1)
        if "error" in response:
            emit("codex_handshake", "FAIL")
            return 1
        send({"method": "initialized"})
        emit("codex_handshake", "PASS")
        send({"id": 2, "method": "account/read", "params": {"refreshToken": False}})
        response = reply(2)
        account = response.get("result", {}).get("account")
        emit("codex_cached_account", "PRESENT" if account else "BLOCKED", cached_account=bool(account))
        emit("codex_live_stream_cancel", "NOT_RUN", reason="Requires explicit model and authenticated live run")
        return 2
    except (OSError, TimeoutError):
        emit("codex_handshake", "FAIL")
        return 1
    finally:
        import signal
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)


def agy():
    # No billable request: verify the installed binary and expected headless flags.
    result = subprocess.run(["agy", "--help"], capture_output=True, text=True, timeout=20)
    help_text = result.stdout + result.stderr
    ok = "--output-format" in help_text and "--model" in help_text
    emit("agy_binary", "PASS" if ok else "FAIL")
    emit("agy_auth_stream_cancel", "NOT_RUN", reason="Requires container-specific login or selected API auth")
    return 2 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("check", choices=["network", "codex", "agy"])
    args = parser.parse_args()
    raise SystemExit(globals()[args.check]())
