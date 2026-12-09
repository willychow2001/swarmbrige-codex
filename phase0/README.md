# Phase 0 verification

**Current result: Phase 0 passed.** The final independent Codex coordinator/worker rerun passed native refresh, exact-model live streaming, and cleanup for both profiles. Gemini natural-expiry renewal, telemetry-off verification, supervisor cancellation, coordinator tools, and isolation predicates also passed. The commands below are rerun procedures; they do not authorize fresh provider calls, service recreation, or credential access. See [closure evidence](CLOSURE.md) and [Phase 1 verification](../phase1/VERIFICATION.md).

Run commands from the repository root. The image contains Codex CLI 0.173.0 and agy 1.5.25. The base image is digest-pinned and agy is verified against the recorded vendor SHA-512 manifest. Debian packages are not snapshot-pinned, so image reconstruction is not fully bit-reproducible. The downloaded installer is retained for inspection only; the Dockerfile does not execute it.

## Docker and egress

```powershell
docker version
docker compose -f phase0/compose.yaml build
docker compose -f phase0/compose.yaml up -d
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/probe.py network
```

Required: Linux server; allowed HTTPS through proxy; explicit proxy denials for unlisted/private destinations; blocked direct internet. Proxy readiness must be checked before interpreting results. There are no published ports or host bind mounts. The default worker has a dedicated home volume; the optional Gemini services add a separate worker, internal network, proxy, and home volume. Do not add credentials until network tests pass.

```powershell
docker compose -f phase0/compose.yaml --profile gemini up -d
./phase0/test-host-boundary.ps1
./phase0/test-peer-boundary.ps1
```

The host test calibrates a temporary loopback listener through the outbound proxy container before testing the restricted worker against the same resolved address. The peer test creates a credential-free listener on the other worker network, verifies its positive control, and removes only that fixture. DNS failures and connection refusals do not count as successful isolation.

## Codex and agy startup

```powershell
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/probe.py codex
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/probe.py agy
```

Codex exit code 2 means live checks are pending, not a broken handshake. `PRESENT` from account/read means cached account metadata exists, not that an inference succeeded. agy help only proves binary/flag availability and also exits 2 to keep the gate open. Neither startup probe makes a billable model request.

## Authentication and live streaming — gate still required

1. Subscription login is selected for both providers. API billing is not selected. No API keys were present during initial host inspection. Never paste credentials into chat or commit them.
2. Codex device login is disallowed by this workspace; do not retry it or change policy. The authorized alternative passed: fresh private host CODEX_HOME, standard browser OAuth, stdin transfer of only its new cache into the unprivileged container with mode 0600, then removal of only that temporary host cache after verified inference/restart. Existing desktop credentials were untouched. Do not copy the existing desktop cache or add host mounts. See https://learn.chatgpt.com/docs/auth#login-on-headless-devices.
3. agy: fresh container OAuth reached onboarding; the user continued manually after automatic review blocked Terms-screen interactions. Eligibility then failed because our allowlist omitted two observed dependencies. Both were fixed. The account's `/config` showed Enable Telemetry on; under explicit user authorization it was set to off and verified in a new TUI process before live model prompts. Never assume manual onboarding left sharing disabled. A Windows Credential Manager login is not evidence of Linux portability.
4. Discover/select exact models. Prove a harmless successful inference for each; require streamed content before a successful terminal event. Record event names/counts/timing, not raw auth material. Re-run after restart to exercise persistence/refresh.
5. Start a bounded long task; interrupt Codex with turn/interrupt, then verify terminal `interrupted`. For agy use bounded process/container termination; EOF is not cancellation. Verify no descendants remain. Verify refresh/concurrency and all actual provider endpoints through the proxy before passing Phase 0.

## Live Codex probe

After building the current image and recreating the worker (preserving its home volume):

```powershell
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/live_codex.py --list-models
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/live_codex.py --model gpt-6.2-sol
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/live_codex.py --model gpt-6.2-sol --cancel
```

The last two commands consume subscription quota. Models must be explicitly discovered and selected; this example model was verified in this workspace. The probe emits only event counts, model metadata, status, and timing. A cancellation pass requires content, interrupt acknowledgment, terminal status `interrupted`, and original-process-group cleanup. Inspect the whole container for detached descendants as a separate check; an empty original group alone is insufficient. Successful restart persistence does not prove expired-token refresh or concurrent refresh safety.

## Resume Gemini onboarding manually

```powershell
docker compose -f phase0/compose.yaml exec gemini agy
```

Complete only with optional interaction-data sharing visibly unchecked. If that condition cannot be met, exit without accepting. This continues the dedicated container login; it does not use Windows Gemini credentials. Do not use a guessed settings.json telemetry key: the official CLI docs describe telemetry as an account setting, not a local JSON setting.

## Gemini eligibility diagnostics and live probe

The observed `Forbidden` messages were proxy denials, not verified account rejection. Required exact hosts include `daily-cloudcode-pa.googleapis.com` for loadCodeAssist and `www.googleapis.com` for OAuth userinfo. A CONNECT response with `Server: squid/5.7` and `ERR_ACCESS_DENIED` identifies the proxy failure before upstream TLS. Verify both approved tunnels return 200 while unlisted/private hosts remain denied; do not add wildcard Google domains or change the provider backend URL.

After rebuilding/recreating the image while preserving the dedicated home volume:

```powershell
docker compose -f phase0/compose.yaml exec -T gemini agy models
docker compose -f phase0/compose.yaml exec -T gemini python3 /opt/phase0/live_agy.py --model gemini-4-neon-high
docker compose -f phase0/compose.yaml exec -T gemini python3 /opt/phase0/live_agy.py --model gemini-4-neon-high --cancel
docker compose -f phase0/compose.yaml exec -T gemini python3 /opt/phase0/live_agy.py --model gemini-4-neon-high --cancel --cancel-mode kill
```

Live probes consume subscription quota and require the exact discovered model. They print no model response text, credentials, or raw provider errors. A generic `ERROR`/exit 1 does not prove cancellation; the probe requires a verified signal exit, explicit canceled status, or a narrowly recognized cancellation error received after our signal. It also checks original process-group cleanup and new residual processes without killing unrelated sessions. Plan mode is not claimed to prevent every tool; unexpected tool activity fails the probe.

The default `terminate` cancellation test currently returns an ambiguous ERROR/1 after SIGTERM and therefore does not pass its semantic-cancellation check, even when cleanup succeeds. `--cancel-mode kill` is an explicit supervisor fallback that sends SIGKILL only to this synthetic task's process group; it must observe a signal exit and no new residual processes. Keep these outcomes separate. A future production worker must be a dedicated task container so container-level stop can enforce cancellation if descendants escape the original group.

## Credential refresh

`refresh_codex.py` uses the documented managed-ChatGPT `account/read` request with `refreshToken: true`. It reads only the dedicated container cache, compares secrets in memory, and prints only change flags/expiry metadata. A passing result requires token change, refresh marker/expiry advancement, successful subscription auth, and mode 0600. Run serially with other Codex work stopped: refresh tokens may rotate. Never point this probe at the desktop's existing credentials.

```powershell
docker compose -f phase0/compose.yaml build
docker compose -f phase0/compose.yaml --profile gemini up -d
docker compose -f phase0/compose.yaml exec -T worker python3 /opt/phase0/refresh_codex.py
```

The first two commands update/recreate only this disposable Compose project's services, preserving dedicated volumes. Building alone does not update running containers. The probe passed and a later Codex inference used the renewed cache successfully.

No supported Gemini force-refresh command was found. `live_agy.py` collects native diagnostics in a unique private `/tmp` log, emits recognized renewal-event counts/expiry timestamps only, then removes that log. The later natural-expiry observer passed: native agy changed the access token, advanced expiry, retained mode 0600, and completed exact-model streaming. The earlier diagnostic-only NOT_OBSERVED result is historical. A fresh prompt, restart, quota call, file mtime, or proxy connection alone cannot prove renewal. Do not falsify expiry, handcraft OAuth requests, copy refresh tokens, or claim cached login is refresh proof. Diagnostic formats are version-specific and not a stable provider API contract.

## Concurrent workers

After updating the services as above:

```powershell
./phase0/run-concurrency.ps1 -ProbeDirectory /opt/phase0
```

For already-running older images with explicitly staged current probes in `/tmp`, omit `-ProbeDirectory`. The controller uses structured Docker arguments and runs one Codex and one Gemini job concurrently. Both must pass exact-model, streaming, and cleanup checks, and their measured container-agent/probe lifetimes must overlap. Sanitized evidence is written to ignored `phase0/results/concurrency.json`. This run passed with roughly 6.3 s of overlap. It does not prove simultaneous upstream model generation, same-provider concurrent refresh safety, or the full three-worker ceiling.

The controller's 180 s timeout terminates client processes, not server work. Agy has a 120 s probe lifetime limit; Codex has per-request/turn timeouts. The Phase 0 closure separately verified container deadline/lifecycle primitives, natural Gemini renewal, independent profile admission, and supervisor cancellation. The Phase 1 service implements its own whole-job/container supervision; its verification remains separate from these fixture results.

## Phase 0 closure checks

The optional `coordinator` profile adds a separately logged-in Codex principal, private home volume, internal network, and proxy. It must never be seeded by copying the worker's refresh-token cache. Both temporary host login caches were removed after verified container use; the desktop profiles were never used.

After rebuilding the current image, these credential-free checks use no provider volumes or network:

```powershell
docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL -e PYTHONDONTWRITEBYTECODE=1 swarm-phase0:local python3 -m unittest discover -s /opt/phase0 -p test_profile_lease.py -v
docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL -e PYTHONDONTWRITEBYTECODE=1 swarm-phase0:local python3 -m unittest discover -s /opt/phase0 -p test_supervisor_outcome.py -v
./phase0/test-lifecycle.ps1
```

The eight profile-lease tests and fourteen outcome/race tests passed. Lifecycle fixtures proved detached-descendant cleanup, Docker-client disconnect behavior, and a whole-container deadline. Keep profile reservations until container cleanup is verified; an available flock alone is insufficient after a caller crash.

`dynamic_tool_probe.py` verifies the coordinator's pinned experimental stdio callback. `test-codex-profiles.ps1` checks native refresh plus access for independently logged-in worker/coordinator profiles. Its final rerun passed for both principals. Future inference remains subject to native capacity; `read_codex_capacity.py` only reads allocation flags, without consuming a reset or sending any owner email.

For the independently provisioned coordinator/worker services after a current-image update:

```powershell
docker compose -f phase0/compose.yaml --profile gemini --profile coordinator up -d
./phase0/test-codex-profiles.ps1 -ProbeDirectory /opt/phase0
```

Use the default `/tmp` probe path only when current helpers have explicitly been staged into already-running containers. The current authoritative gate and closure evidence are in [CLOSURE.md](CLOSURE.md).

`observe_gemini_renewal.py` reads only the dedicated Gemini cache's expiry and keeps token comparisons in memory. It waits until five seconds after recorded natural expiry, invokes native agy through the existing probe, then requires a changed access token, advanced expiry, mode 0600, and successful exact-model access. It never changes expiry, crafts OAuth calls, or exports credential values. While this observer is running, leave that profile idle; unrelated native CLI use can renew early and make the observation inconclusive.

Run `test-gemini-supervisor-cancel.ps1` only after the observer finishes. It rejects an already-busy profile, records host cancellation intent, checks the native result, stops the ownership-validated sandbox, proves Running=false/PID=0, normalizes the supervisor outcome, and restarts the same container preserving its volume. Generic native ERROR/1 never becomes a provider acknowledgment. Restart clears `/tmp`; restage probe helpers as needed.

## Cleanup

```powershell
docker compose -f phase0/compose.yaml --profile gemini --profile coordinator down
```

This stops only this Compose project and preserves its dedicated volume. Do not remove the volume after authentication unless intentionally discarding its credentials. Do not prune unrelated Docker resources.
