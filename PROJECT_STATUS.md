# Current project status and workflow

## Check live progress

From this project directory in PowerShell:

```powershell
.\.venv\Scripts\python.exe phase1\status.py --watch
```

The display refreshes every three seconds. It reads the SQLite database directly in read-only mode. It does not start a service, launch models, read credentials, or change the running job. **Ctrl+C closes only the display.** Omit `--watch` for a single snapshot.

## Build progress

| Stage | Current state |
|---|---|
| Phase 0: feasibility | Passed: dedicated Codex coordinator/worker refresh and streaming; Gemini natural renewal; isolation and cancellation checks. |
| Phase 1: headless core and Codex plugin | Passed: live MCP proof, 62 backend tests, two plugin tests, and skill validation. The local plugin is installed/enabled; its installed launcher passed initialization, discovery of four tools, and completed-run status. Reload Codex to discover it; no app restart was performed. |
| Phase 2: monitoring dashboard | Pending. Planned views: runs/tasks, agent communication, artifacts/reviews, and operational controls. The current status display is available now. |

Final verified run: `2f493c18a775460f` passed. Codex implemented alpha, Gemini implemented beta, and each provider independently accepted the other's candidate. Host integration ran beta then alpha with three passing required checks. A credential-free container verified both exported functions return 42/84. Source HEAD was unchanged and clean; all profiles returned to idle after verified cleanup. MCP reconnection and event replay succeeded after client loss while the daemon continued the same job.

Output: `codex/swarm-2f493c18a775460f`, HEAD `cd2a1394b9962b2048c6d3b5331523048ca6cfd9`, in the review bundle recorded by [live proof evidence](phase1/evidence/live-mcp-proof.json). No host merge or deployment occurred. At this checkpoint the loopback service persists idle with no active jobs or job containers. Use the status command above for later changes.

Historical local plugin cache: `<CODEX_HOME>/plugins/cache/swarmbridge-local/swarmbridge/0.1.0`. Installation targeted local plugin configuration only; existing provider-authentication stores were not read or changed. The installed-launcher check is `phase1/check_installed.py`. The current status-display check reports the completed run and all profiles idle.

## Execution workflow

```mermaid
flowchart TD
    U[Your request in Codex] --> P[Swarmbridge MCP plugin]
    P --> H[Local Python control service]
    H <--> S[(SQLite state and event replay)]
    H --> C[Dedicated Codex coordinator]
    C --> D[Validated task DAG and profile admission]
    D --> A[Codex worker in its own Docker sandbox]
    D --> B[Gemini worker in its own Docker sandbox]
    A --> AR[Independent Gemini review: read-only workspace]
    B --> BR[Independent Codex review: read-only workspace]
    AR --> Q[Serialized integration queue]
    BR --> Q
    Q --> T[Required checks in credential-free sandbox]
    T --> R[Named review branch and Git bundle]
    R --> V[Your review before any host merge or deployment]
    AR -. Rejected: one repair attempt .-> A
    BR -. Rejected: one repair attempt .-> B
```

The coordinator assigns tasks and receives state, results, and operator messages through declared host tools. Workers do not directly control each other. The host owns Docker operations, profile reservations, mandatory checks, and integration decisions.

## Boundaries

1. Existing desktop credentials stay untouched; only separately provisioned Docker profiles are used. Profiles are reserved until container cleanup is verified.
2. Gemini telemetry must be verified off before inference; Codex analytics, feedback, and OTel exporters are explicitly disabled. No silent model substitution.
3. Workers receive named volumes with repository snapshots. Reviewers have read-only repository mounts. No Docker socket, sibling workspace, or host repository is mounted.
4. Pause stops new dispatch; cancel stops owned containers. Restart reconciliation blocks interrupted runs for inspection instead of silently resuming uncertain work. Interrupted-run retry rejects explicitly; inspect preserved artifacts and start a new run.
5. Completed work returns a review bundle. It does not merge or deploy automatically.

See [verification evidence](phase1/VERIFICATION.md), [operator commands](phase1/USAGE.md), and [architecture decisions](docs/architecture.md).
