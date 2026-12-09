# Phase 0 evidence — 2026-12-08

**Current gate: Phase 0 passed.** The final `results/codex-independent-profiles.json` records PASS for independently logged-in worker and coordinator profiles, including native refresh, exact-model streaming, and cleanup. Gemini natural renewal, supervisor cancellation, dynamic coordinator tools, and isolation predicates also passed. See [CLOSURE.md](CLOSURE.md) for the authoritative closure and [Phase 1 verification](../phase1/VERIFICATION.md) for implementation progress.

All checkpoints below are historical. Their UNVERIFIED items and “remaining blockers” describe the earlier test state and are superseded by the closure report. Phase 1 source implementation has now begun; its first live attempt blocked safely and a corrected rerun is underway.

## Docker

- Started Docker Desktop; Linux engine 29.9.2, Desktop 4.97.0.
- The restricted shell cannot access the Docker pipe; approved unsandboxed commands can. This is an execution-environment boundary, not Docker failure.
- Built image with Codex 0.173.0, agy 1.5.25, and checksum verification. Existing desktop Codex credentials were never read, copied, or changed. A fresh, explicitly authorized dedicated browser-login cache was transferred separately.

## Egress and isolation

- PASS: allowlisted HTTPS through Squid.
- PASS: explicit proxy denials for an unlisted public destination and a loopback destination.
- PASS: direct connection to a public HTTPS IP returned route-unreachable.
- PASS: controlled host-loopback listener reachable from outbound positive control, route-unreachable from restricted worker using the same resolved address.
- PASS: controlled peer listener reachable from its network's positive control, route-unreachable from the other worker network. Temporary fixture removed.

These are bounded endpoint tests, not a comprehensive security certification. The initial host-alias-only probe returned a DNS error; that weak result was superseded by the positive-control test. DNS policy, all provider endpoints, and broader isolation tests remain open.

### Gemini eligibility proxy fix

- User reported `loadCodeAssist` Forbidden. A credential-free CONNECT probe proved Squid itself returned 403 with `Server: squid/5.7` and `ERR_ACCESS_DENIED` for `daily-cloudcode-pa.googleapis.com`; it was missing from the allowlist. This was not evidence of provider subscription rejection.
- Added only that exact hostname. Model discovery then returned exit 0 and listed Neon high/xhigh/medium/low and other available models.
- Fresh TUI startup exposed a second denied dependency: `www.googleapis.com/oauth2/v2/userinfo`. A separate credential-free probe confirmed the same Squid denial. Added only `www.googleapis.com`.
- Rebuilt the image and recreated only gemini-proxy. Both observed provider hosts returned CONNECT 200; unlisted example.com and loopback 127.0.0.1 still returned 403/ERR_ACCESS_DENIED. Existing worker containers, credentials, and published-port restrictions were unchanged.
- Fresh Gemini TUI then recognized Google AI Pro with Gemini 4 Neon (High), without the earlier eligibility warning. This proves the observed proxy issue is resolved; live model success is still a separate check.

## CLI startup and authentication

- PASS: Linux Codex app-server initialize/initialized handshake.
- PASS: after device sign-in was rejected by workspace policy, the user authorized standard browser login in a fresh dedicated profile. Created a unique profile under ignored `.runtime/`, restricted its ACL to the current user and SYSTEM, and set CODEX_HOME only in that login subprocess. Existing desktop credentials were not accessed. Standard OAuth completed successfully.
- PASS: transferred only the fresh cache through stdin as the unprivileged container user, atomically replacing its cache with mode 0600. Initial docker cp/chown failed because CHOWN is dropped; no extra capability was granted. Verified cached account state and live model access.
- PASS: discovered gpt-6.2-sol as provider default and explicitly selected it. Hardened live probe requires matching model metadata, records no response text, and detects unexpected tool activity. Read-only/never-approve settings are not described as a complete tool-disable boundary.
- PASS: initial streamed completion observed 3,952 deltas. A short probe after container restart completed with verified model provenance, 89 deltas, 412 characters, and first content approximately 4.76 seconds after turn dispatch. No substitution occurred.
- PASS: cancellation received an acknowledgment and terminal status interrupted. Final check observed first content at approximately 4.82 seconds, canceled after 3 deltas, and found only docker-init and sleep in the container immediately after cleanup. No restart was used to hide leftover processes in that final check. Tool-descendant cancellation remains a separate untested scenario.
- PASS: dedicated volume retained credentials across worker restart. Removed only the newly created temporary host auth.json after successful post-restart inference, leaving the container as the sole holder of this fresh cache. Actual expiry/refresh and concurrent refresh are not yet proven.
- PASS: Linux agy help exposes required headless/model flags.
- PASS: fresh container Google OAuth advanced to onboarding. Automated Terms interactions were blocked by approval review; the user continued manually and reported an eligibility error. After fixing proxy dependencies, a new TUI session authenticated and recognized Google AI Pro. Neither Windows Gemini credentials nor the original Codex profile were used.
- PASS: the account's `/config` initially showed Enable Telemetry on after manual onboarding. Under the user's explicit instruction to disable optional sharing, changed that setting to off using the documented settings control. Cleared/reopened the view and then launched a fresh TUI process; both showed Enable Telemetry off. This setting is account-scoped, not a guessed local JSON key. No live model prompt was intentionally sent before this verification. An earlier malformed config command encountered the blocked eligibility check instead of producing a model response.
- PASS: Gemini live probe explicitly selected gemini-4-neon-high and verified matching init metadata. Observed 32 content deltas / 630 characters before terminal SUCCESS / exit 0; first content arrived around 11.28 seconds after process start. Original group cleanup and new-process residual checks passed. No model response text was persisted by the probe.
- LIMITATION: graceful SIGTERM stopped the task, returned generic ERROR / exit 1, and left no new processes, but no explicit cancellation status/message was available. The stricter semantic cancellation test therefore failed rather than attributing any generic error to cancellation. Latest run stopped about 32 ms after signaling; this does not prove a provider acknowledgment.
- PASS: explicit supervisor fallback `--cancel-mode kill` signaled only the synthetic task's process group after first content. It returned signal exit -9 in about 7 ms, no terminal result, and no new residual processes. This proves forced process cancellation, not graceful provider cancellation. Future production tasks require dedicated containers for the final stop boundary.
- PASS: after restarting only the dedicated Gemini container (preserving its home volume), the same exact model completed again with 31 deltas / 617 characters and terminal SUCCESS / exit 0. First content arrived around 16.74 seconds; both cleanup checks passed. No new login was needed.
- UPDATE: Codex forced refresh and mixed-provider concurrency are now verified below. Gemini natural-expiry renewal remains unverified. A native Secret Service has not been provisioned; successful container restart proves observed cache persistence, not encryption-at-rest or broader credential-storage guarantees.

## Credential refresh

- **PASS — Codex:** invoked documented `account/read` with `refreshToken: true` in managed ChatGPT mode against only `/home/node/.codex/auth.json` in the dedicated volume. The native request succeeded; in-memory comparisons confirmed changed access token, rotated refresh token, changed last-refresh marker, advanced access-token expiry, and retained mode 0600. No token values or hashes were output or persisted. JWT expiry was metadata only, not signature validation.
- **PASS — renewed Codex credentials usable:** the subsequent mixed-provider concurrent inference completed on gpt-6.2-sol using the updated cache. Existing desktop profiles were not accessed. No fresh browser/device login or logout was needed.
- **UNVERIFIED — Gemini:** no supported native force-refresh command was found in the current CLI/auth documentation. Existing native-log inspection found no explicit token-refresh event. The concurrent live probe also emitted `agy_native_refresh_diagnostic: NOT_OBSERVED`, event count 0. Continued authenticated access is proven; renewal after expiry is not.
- The Gemini probe now sends native diagnostics to a unique mode-0600 temporary file inside the container, emits only recognized event counts/expiry timestamps, and deletes the raw log. Diagnostics are version-specific corroboration, not a stable OAuth API contract. No token expiry was falsified; no handcrafted OAuth refresh request, credential copying, or existing-host-profile access was used.
- Fresh dedicated Gemini TUI `/config` views explicitly showed **Enable Telemetry off both before and after** the concurrent run. These verifications changed no setting and sent no model prompt.

## Concurrent Codex/Gemini workers

- **PASS — one worker per provider:** the PowerShell controller launched Codex gpt-6.2-sol and Gemini gemini-4-neon-high concurrently in their existing separate containers, networks, and home volumes. Both verified exact model metadata, streamed content before success, exited 0, and passed original-process-group cleanup. Gemini reported zero newly created residual processes.
- Shared-engine monotonic timestamps recorded about **6,295 ms** of overlap between actual container-agent/probe lifetimes. Docker-client lifetime polling independently observed overlap. This proves concurrent worker execution, not simultaneous upstream GPU/model generation.
- Codex produced 90 deltas / 432 characters, first content around 4.28 s after turn dispatch. Gemini produced 35 deltas / 728 characters, first content around 9.22 s after process start. Those latency origins differ and are not a provider performance benchmark.
- The controller fails on missing/duplicate required checks, model mismatch, failed streams/cleanup, timeout, malformed events, or absent overlap. It retains only allowlisted sanitized fields in ignored `phase0/results/concurrency.json`; no raw stdout/stderr is saved.
- This did **not** test multiple workers refreshing the same provider credential simultaneously. Codex refresh-token rotation makes independent writable copies unsafe to assume. No dedicated credential was copied to a second worker for this test.

## Historical blockers before Phase 1 — subsequently resolved

1. **Gemini natural-expiry renewal:** observe an actual native renewal event with usable credentials afterward. A prompt, restart, quota refresh, file mtime, or proxy connection alone is insufficient. There is no verified immediate native force trigger; use the retained dedicated profile for a later expiry-window run and keep the result unverified until evidence exists.
2. **Same-provider refresh ownership:** select and verify one refresh owner/serialization policy before adding multiple workers that use the same subscription. The background coordinator is another Codex consumer and must be included. The successful two-provider pair does not establish safe same-provider refresh races or the planned three-worker ceiling. Do not duplicate refresh-token caches or share writable credential volumes by assumption; retain one active CLI per dedicated profile until that policy is proven.
3. **Gemini graceful cancellation:** normalize the CLI's generic ERROR/1 under supervisor-requested termination without claiming a provider cancellation acknowledgment. The verified forced-kill path remains available; each production task needs a dedicated container stop boundary.
4. **Security/lifecycle readiness:** broader DNS/egress review, tool-descendant cancellation, and coordinator dynamic-tool round-trip remain unverified. Account-cache persistence does not establish encryption-at-rest. The Codex probe has per-request/turn timeouts; a production supervisor must enforce a whole-job deadline and container cleanup even if its Docker client exits.

Refresh sources: https://learn.chatgpt.com/docs/app-server ; https://antigravity.google/docs/cli/reference/ ; https://antigravity.google/docs/install/?tab=cli ; https://antigravity.google/docs/changelog/?tab=cli

## Artifacts and scope

Compose provides separate home volumes and internal networks for Codex and Gemini, dedicated allowlisted proxies, read-only root filesystems, dropped capabilities, and no published ports or host bind mounts. Containers remain running; Codex is authenticated. The runbook contains project-scoped cleanup commands preserving volumes. Grok, MCP service, plugin installation, and React dashboard are deferred.
