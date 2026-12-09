# Implementation decisions

## Delivery gates

1. Phase 0 must prove Linux container authentication, real streaming, bounded cancellation, and restricted egress for both Codex app-server and agy. A CLI handshake or help output is not authentication proof. No host execution fallback.
2. Phase 1 builds Python FastAPI + SQLite + Python MCP + skills. One background Codex coordinator controls up to three workers; messages route through it. Prove independent cross-provider review and serialized integration on a disposable repo before React work.
3. Phase 2 adds a browser-first React/TypeScript/Vite dashboard: tasks, workers, messages, and changes/checks. Add full restart, failure, and isolation coverage. No Grok scaffold in v1.

## Close the five architectural gaps

### 1. Container authentication

Use fresh, dedicated credentials, never an entire host profile mount. This workspace disallows Codex device login. The authorized, verified Codex route is normal browser OAuth in a fresh private CODEX_HOME, transfer of only that fresh cache through stdin to the unprivileged container with mode 0600, then removal of the temporary host cache after verified inference/restart. Existing desktop credentials stay untouched. Gemini uses fresh container OAuth; verify optional Enable Telemetry is off in a fresh process before model prompts. Do not silently change subscription users to billable API mode. API mode requires explicit selection, `GEMINI_API_KEY`, and `modelProvider=gemini` settings. Test credential refresh and concurrent workers before claiming readiness. Runtime model discovery must verify the configured model; never silently substitute.

### 2. Coordinator control plane

Use host-mediated app-server stdio: coordinator tool requests travel over its host-owned stdio connection; workers receive no control-plane endpoint or token. Phase 0 verified a pinned Codex 0.173.0 dynamic-tool round trip: exact tool/arguments/thread/turn/call correlation, one callback, host-returned nonce, and successful completion. `dynamicTools` remains experimental: verify pinned-version compatibility at startup, with no silent network fallback. The host validates every request against run/role scopes; the coordinator may schedule tasks and submit messages, but cannot invoke arbitrary Docker commands. Worker app-server connections do not register coordinator tools. No host HTTP service is exposed to containers.

### 3. Workspaces and output

Require an existing committed Git HEAD and a clean worktree for v1. Report dirty/untracked paths and stop without changing them. The user can commit or stash intentionally. Export a local Git bundle at the exact base commit; import into one named volume per worker and a separate integration volume. Do not bind-mount the working tree, `.git`, hooks, or host Git config. Disable repository hooks in integration commands.

Collect output as commits plus a verified Git bundle, including newly added, deleted, renamed, executable, and binary files. Stage task changes explicitly with `git add -A` inside the disposable worker clone; never stage provider homes or secrets. Detect nested repositories, submodules, Git LFS, or required ignored assets and block as unsupported v1 inputs. Validate bundle refs/base ancestry, paths, symlinks, file modes, and size before importing into the isolated integration volume. Never check untrusted worker output out onto host paths. Review and test the resulting tree before returning a review branch/bundle. Serialize cherry-picks, allow one conflict-repair attempt, then request an operator decision. Publishing remains separate.

### 4. Service lifecycle and localhost security

Python MCP auto-starts/discovers one Python service for the configured private runtime home. CLI and plugin must select the same home. An OS-held lock excludes another service for that home; Docker atomic profile-container names additionally prevent competing homes from admitting the same profile. Private discovery contains PID, instance identity, loopback port, protocol version, and per-start random token. Probe authenticated health rather than trusting a PID or stale file alone. Service binds only to 127.0.0.1; MCP never forwards arbitrary executable paths from discovery files. Phase 1 HTTP uses bearer authentication and strict Host/Origin checks.

The following browser session design is planned for Phase 2, not implemented in the headless service: dashboard launch uses a single-use random capability in the URL fragment, not a query string. JavaScript exchanges it via POST for a short-lived HttpOnly SameSite=Strict session, removes the fragment, and retains no token in localStorage. Validate exact Host and Origin, reject cross-origin CORS, require CSRF tokens for mutations, and enforce origin checks on event connections. Disable third-party scripts and redact capabilities. Refresh discovery after a service restart invalidates old tokens. Phase 1 already provides durable SSE event IDs/replay and idempotency keys for controls.

### 5. Scope and lifecycle

Python owns MCP, HTTP, SQLite, and orchestration. Node is needed for the Codex CLI and later frontend tooling; no separate Node orchestration server. Eligible transient failures get one retry; review/conflict repair has a one-attempt budget. Worker concurrency has a ceiling of three and is limited by provisioned dedicated profiles (currently two worker slots). Pause stops dispatch; cancellation stops owned containers with bounded escalation. Reconcile labeled containers before admitting replacements; interrupted runs become blocked instead of resuming automatically. Cross-provider review is required. Unavailable models, unverified telemetry, or cleanup uncertainty block. No automatic merge, publication, or deployment.

### 6. Profile ownership and cancellation decisions

Each concurrently active principal has its own independently logged-in profile volume. Never initialize parallel profiles by copying an existing refresh-token cache. Phase 0 has separate Codex coordinator and worker profiles plus a Gemini worker profile; adding another slot requires another independently provisioned profile. The worker limit of three is a ceiling: queue work when available profile slots are occupied. The coordinator consumes its own profile slot and does not borrow a worker cache.

The trusted host scheduler must reserve a profile atomically for the full job through terminal container cleanup, persist the reservation in SQLite, and correlate it with exact Docker ownership labels. The mode-0600 flock guard is an additional cooperative CLI-operation guard, verified by eight fixture tests; it is not a worker-resistant security boundary. After an owner crash, the OS can release its lock while a detached CLI survives. Reconcile and stop the old owned container before admitting its replacement, even if flock is available. Do not mount one writable profile volume into concurrent containers.

Cancellation is a host event ordered against completion. A native agy ERROR/1 alone is not cancellation proof. With recorded cancellation intent, a supervisor stop request, and verified Running=false/init PID=0, report `cancelled_by_supervisor`, retaining `provider_cancel_acknowledged=false`. An earlier successful completion wins the result race; unknown/equal ordering or missing cleanup retains the profile reservation. Fourteen pure tests cover these rules. Container fixtures verify detached descendants, client-disconnect survival, and whole-container deadline enforcement. Production must implement the host reservation/deadline rules; the Phase 0 fixtures are verification primitives, not the service itself.

## Egress boundary

Phase 0 uses a separate internal-only network and dual-network Squid proxy for each profile. Only CONNECT to exact approved hostnames on port 443 is allowed; private, loopback, and link-local destinations are denied. Proxy environment variables are convenience, not the boundary. Across all three sandboxes, tests verified internal proxy-name DNS works, external example.com DNS fails, approved CONNECT succeeds, and unlisted hosts (including another OpenAI hostname), private/metadata/IPv6-loopback targets, forbidden ports, and plaintext proxy requests are denied. These are destination/transport tests, not inspection of encrypted request bodies or a comprehensive security certification. Workers have no external network, published ports, extra capabilities, or Docker socket. Image builds use internet separately and have no provider credentials. Keep the tested per-profile topology and host/control-plane separation in Phase 1; expose no proxy management surface to workers.

## Sources

- https://learn.chatgpt.com/docs/auth
- https://learn.chatgpt.com/docs/app-server
- https://antigravity.google/docs/install/?tab=cli
- https://antigravity.google/docs/cli/headless/
- https://github.com/Ovich/swarmstorm
