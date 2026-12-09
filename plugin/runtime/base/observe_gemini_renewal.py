"""Wait for genuine dedicated-cache expiry, then let agy renew natively.

No credential values leave this process. Never edits expiry or performs OAuth
requests itself. Only the native CLI can write the dedicated credential cache.
"""
import datetime
import json
import os
import subprocess
import time

PATH = "/home/node/.gemini/antigravity-cli/antigravity-oauth-token"


def emit(check, status, **values):
    print(json.dumps(dict(check=check, status=status, **values)), flush=True)


def snapshot():
    with open(PATH, encoding="utf-8") as stream:
        data = json.load(stream)
    token = data.get("token", {})
    expiry = datetime.datetime.fromisoformat(token["expiry"].replace("Z", "+00:00")).timestamp()
    if not token.get("access_token") or not token.get("refresh_token"):
        raise RuntimeError("dedicated_subscription_token_missing")
    return dict(access=token["access_token"], refresh=token["refresh_token"],
                expiry=expiry, private=(os.stat(PATH).st_mode & 0o777) == 0o600)


def main():
    try:
        before = snapshot()
        if not before["private"]:
            raise RuntimeError("dedicated_cache_permissions_not_private")
        target = before["expiry"] + 5
        wait = max(0, target-time.time())
        if wait > 3700:
            raise RuntimeError("expiry_beyond_one_hour_observation_window")
        emit("gemini_natural_expiry_observation", "WAITING",
             expiry_utc=datetime.datetime.fromtimestamp(before["expiry"], datetime.timezone.utc).isoformat(),
             native_probe_after_utc=datetime.datetime.fromtimestamp(target, datetime.timezone.utc).isoformat(),
             wait_seconds=round(wait), expiry_modified=False)
        while time.time() < target:
            time.sleep(min(30, max(.01, target-time.time())))
            current = snapshot()
            if current["access"] != before["access"] or current["expiry"] != before["expiry"]:
                raise RuntimeError("cache_changed_before_planned_expiry_observation")
        dispatch = time.time()
        # The child handles its own native CLI, diagnostics, model checks and cleanup.
        run = subprocess.run(["python3", "/tmp/live_agy.py", "--model", "gemini-4-neon-high"],
                             capture_output=True, text=True, timeout=150)
        after = snapshot()
        checks = []
        for line in run.stdout.splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Only fixed labels and statuses leave this observer.
            if entry.get("check") in ("agy_model_provenance", "agy_live_stream",
                                      "agy_original_process_group_cleanup", "agy_new_process_residuals"):
                checks.append({"check": entry["check"], "status": entry.get("status")})
        required = ("agy_model_provenance", "agy_live_stream", "agy_original_process_group_cleanup",
                    "agy_new_process_residuals")
        inference_pass = run.returncode == 0 and all(
            len([c for c in checks if c["check"] == name and c["status"] == "PASS"]) == 1
            for name in required)
        access_changed = before["access"] != after["access"]
        expiry_advanced = after["expiry"] > before["expiry"] and after["expiry"] > time.time()
        expired_before_dispatch = dispatch > before["expiry"]
        passed = inference_pass and access_changed and expiry_advanced and expired_before_dispatch and after["private"]
        emit("gemini_native_post_expiry_renewal", "PASS" if passed else "UNVERIFIED",
             expired_before_native_dispatch=expired_before_dispatch,
             access_token_changed=access_changed, refresh_token_rotated=before["refresh"] != after["refresh"],
             expiry_advanced=expiry_advanced, private_cache_mode=after["private"],
             new_expiry_utc=datetime.datetime.fromtimestamp(after["expiry"], datetime.timezone.utc).isoformat(),
             live_probe_pass=inference_pass, checks=checks, native_exit_code=run.returncode,
             expiry_modified=False, raw_credentials_output=False, handcrafted_oauth=False)
        return 0 if passed else 2
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        emit("gemini_native_post_expiry_renewal", "BLOCKED", reason=reason)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
