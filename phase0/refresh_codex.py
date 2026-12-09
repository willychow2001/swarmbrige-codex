"""Force native Codex renewal in the dedicated container; emit no credentials."""
import base64
import json
import os
from live_codex import Rpc, emit
from profile_lease import ProfileLease, ProfileLeaseBusy


def snapshot():
    path = "/home/node/.codex/auth.json"
    with open(path, encoding="utf-8") as stream:
        auth = json.load(stream)
    tokens = auth.get("tokens", {})
    token = tokens.get("access_token", "")
    expiry = None
    try:
        payload = token.split(".")[1]
        expiry = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp")
    except (ValueError, IndexError, UnicodeError):
        pass
    return {"access": token, "refresh": tokens.get("refresh_token"),
            "last_refresh": auth.get("last_refresh"), "expiry": expiry,
            "mode": os.stat(path).st_mode & 0o777}


def _run():
    rpc = None
    passed = False
    clean = False
    try:
        before = snapshot()
        if not before["access"] or not before["refresh"]:
            raise RuntimeError("dedicated_subscription_credentials_missing")
        rpc = Rpc()
        rpc.initialize()
        result = rpc.response(rpc.request("account/read", {"refreshToken": True}), timeout=45)
        after = snapshot()
        account = result.get("account") or {}
        access_changed = before["access"] != after["access"]
        refresh_rotated = before["refresh"] != after["refresh"]
        marker_changed = before["last_refresh"] != after["last_refresh"]
        expiry_advanced = (isinstance(before["expiry"], (int, float))
                           and isinstance(after["expiry"], (int, float))
                           and after["expiry"] > before["expiry"])
        passed = (account.get("type") == "chatgpt" and access_changed and marker_changed
                  and expiry_advanced and after["mode"] == 0o600)
        emit("codex_native_forced_refresh", "PASS" if passed else "UNVERIFIED",
             native_request_succeeded=True, subscription_account=account.get("type") == "chatgpt",
             access_token_changed=access_changed, refresh_token_rotated=refresh_rotated,
             refresh_marker_changed=marker_changed, access_expiry_advanced=expiry_advanced,
             expiry_before=before["expiry"], expiry_after=after["expiry"],
             private_file_mode=after["mode"] == 0o600,
             expiry_metadata_not_signature_validation=True)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        reason = str(exc) if type(exc) in (RuntimeError, TimeoutError) else type(exc).__name__
        emit("codex_native_forced_refresh", "BLOCKED", reason=reason)
    finally:
        if rpc is not None:
            clean = rpc.close()
    return 0 if passed and clean else 2


def main():
    try:
        with ProfileLease("/home/node/.codex", "codex", timeout_seconds=5):
            return _run()
    except ProfileLeaseBusy:
        emit("codex_native_forced_refresh", "BLOCKED", reason="dedicated_profile_busy")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
