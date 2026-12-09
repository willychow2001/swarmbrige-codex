# Phase 0 closure — 2026-12-08

**Phase 0 passed; the final independent Codex-profile rerun opened Phase 1.** Both separately logged-in Codex profiles passed native refresh, exact-model live streaming, and cleanup in `results/codex-independent-profiles.json`. The previous member-capacity failure is historical. Phase 1 source implementation and disposable-repository verification have started; its separate completion evidence is recorded in [Phase 1 verification](../phase1/VERIFICATION.md). No dashboard or production deployment is claimed.

## Verified checks

| Area | Evidence and result |
| --- | --- |
| Native credential renewal | Codex forced refresh passed. Gemini was left unchanged until its recorded 04:24:59 UTC expiry; native agy ran afterward, changed its access token, advanced expiry to 05:25:04 UTC, retained mode 0600, and completed a verified Neon stream. No expiry mutation or handcrafted OAuth occurred. |
| Profile ownership | Separate fresh normal-browser logins provisioned Codex worker and coordinator volumes. The final combined test passed for both: native refresh and rotation, mode 0600, exact-model live streaming, exit 0, and cleanup. Eight credential-free lock/admission tests also passed. |
| Coordinator control channel | Pinned Codex 0.173.0 experimental stdio tool round trip passed: exact model, one correlated callback, verified arguments/thread/turn/call, successful tool result, host-returned nonce consumed by the model, and cleanup. No container-to-host HTTP control endpoint is needed. |
| Cancellation and lifecycle | Fourteen state/race tests passed. Credential-free fixtures proved detached-descendant cleanup, client-disconnect survival, and whole-container deadline enforcement. The live Gemini supervisor test then normalized generic ERROR/1 as host cancellation only after verified container stop, reported no provider acknowledgment, and restored the same volume. |
| Isolation and privacy | Egress/DNS predicates passed in all three profile sandboxes: internal DNS available, external DNS denied, exact approved CONNECT allowed, unlisted/private/metadata/IPv6-loopback/forbidden-port/plain-HTTP requests denied. Gemini telemetry was visibly off after renewal and stop/restart. Existing desktop credential stores were never accessed; both newly created temporary host caches were deleted after verified container use. |

The earlier Codex/Gemini pair successfully streamed with about 6.3 s of measured worker overlap. The final independent Codex coordinator/worker rerun also passed: the worker produced 75 deltas/369 characters and the coordinator 91 deltas/415 characters. Sampled Docker-client lifetimes overlapped from 62 ms through 8,699 ms; this is not exact upstream OAuth or model-generation timing. Neither test proves safe concurrent use of a copied refresh-token family; copying caches between active profiles is prohibited.

## Historical capacity blocker — resolved by the final rerun

An earlier authenticated `account/rateLimits/read` returned:

```json
{"limit_reached_type":"workspace_member_credits_depleted","hasCredits":false}
```

At that checkpoint, both new Codex profiles still failed model access after the user's reported refill. A diagnostic retry classified the native error as workspace credits exhausted; subsequent checks used capacity metadata only. No reset credit was consumed, no billing configuration changed, and no owner email was sent. The later final test supersedes that availability result: both profiles refreshed and completed real streams with verified cleanup.

For future reruns, check native capacity first, then run `test-codex-profiles.ps1` against explicitly staged `/tmp` helpers, or use `-ProbeDirectory /opt/phase0` after an intentional current-image service update. Both profiles must pass refresh, exact-model live streaming, and cleanup; a refresh-only or capacity-only result is insufficient.

A future availability failure must block affected work. It does not authorize exporting existing credentials, silently substituting models, changing workspace policy, or executing workers on the host.

## Phase 1 decisions now fixed

1. **One independently logged-in profile per active principal.** The coordinator has its own cache. Default worker limit three is a ceiling; queue work when provisioned profile slots are occupied. Additional slots require independent provisioning, not cache clones.
2. **Trusted host admission through cleanup.** Reserve profiles atomically for the whole job, persist ownership, correlate exact Docker labels, and reconcile/stop an old container before replacement. The tested flock helper is cooperative protection for CLI operations, not a malicious-worker security boundary.
3. **Host cancellation is distinct from provider status.** Ordered host intent plus a stop request plus Running=false/PID=0 permits `cancelled_by_supervisor`; generic native ERROR never asserts provider acknowledgment. Earlier successful completion wins; ambiguous ordering or missing cleanup retains the profile reservation.
4. **Supervise containers, not Docker clients.** Whole-job deadlines and cleanup continue independently of MCP/dashboard client lifetime. The actual deadline and detached-tree fixtures passed; implement the same ownership checks in the headless service.
5. **Preserve tested boundaries and fail closed.** Separate internal networks/profile volumes, no Docker socket or host bind mounts, private native caches, exact configured models, telemetry off, and pinned protocol compatibility. The egress tests do not inspect encrypted request bodies or certify arbitrary hostile workloads. Mode 0600 is private file storage, not a claim of encryption at rest.

## Evidence locations

Sanitized runtime evidence is ignored by Git under `results/`: `gemini-natural-renewal.ndjson`, `gemini-supervisor-cancel.json`, `coordinator-dynamic-tool.ndjson`, `codex-independent-profiles.json`, `codex-capacity.ndjson`, `lifecycle.json`, and the three `egress-*.ndjson` files. Raw token values, token hashes, account emails, model response text, and raw provider logs are not included in these artifacts.

See [STATUS.md](STATUS.md) for earlier checkpoints, [README.md](README.md) for rerun commands, and [architecture](../docs/architecture.md) for implementation constraints. Active credential caches are in dedicated Phase 0 Docker volumes. The known exported auth.json files from both temporary host logins were removed; their protected configuration/log directories remain excluded from Git.
