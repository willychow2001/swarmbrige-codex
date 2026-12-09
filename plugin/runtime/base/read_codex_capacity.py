"""Read native capacity flags only; no inference, credit reset, or messages."""
import json
from live_codex import Rpc, emit
from profile_lease import ProfileLease


def main():
    with ProfileLease("/home/node/.codex", "codex", timeout_seconds=5):
        rpc = Rpc()
        try:
            rpc.initialize()
            result = rpc.response(rpc.request("account/rateLimits/read", {}))
            buckets = result.get("rateLimitsByLimitId") or {"default": result.get("rateLimits", {})}
            safe = []
            for bucket in buckets.values():
                credits = bucket.get("credits")
                reached = bucket.get("rateLimitReachedType")
                reached = reached if isinstance(reached, str) and len(reached) < 80 else None
                entry = {"credit_info_present": isinstance(credits, dict), "limit_reached_type": reached}
                if isinstance(credits, dict):
                    for key in ("hasCredits", "unlimited"):
                        if isinstance(credits.get(key), bool):
                            entry[key] = credits[key]
                    balance = credits.get("balance")
                    try:
                        entry["balance_positive"] = float(balance) > 0
                    except (TypeError, ValueError):
                        pass
                safe.append(entry)
            emit("codex_capacity_metadata", "OBSERVED", buckets=safe,
                 inference_requested=False, reset_consumed=False, message_sent=False)
        finally:
            rpc.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
