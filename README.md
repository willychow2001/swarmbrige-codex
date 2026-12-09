# Parallel sandbox agents — headless Phase 1

Status: **Phase 0 and the Phase 1 headless live proof passed.** Run `2f493c18a775460f` completed parallel Codex/Gemini implementation, independent cross-provider acceptance, serialized integration, three passing host checks, and a verified review bundle. See [Phase 0 closure](phase0/CLOSURE.md), [Phase 1 verification](phase1/VERIFICATION.md), and [current project status](PROJECT_STATUS.md).

The Python headless service, SQLite state, native provider workers, and local MCP/plugin source are present. MCP start survived client loss; a fresh MCP client reconnected to status and event replay. The exported modules were imported in a credential-free container and returned 42 and 84; the source repository stayed clean at its original HEAD. All provider profiles returned to idle after verified cleanup. The local plugin is installed and enabled; its installed launcher passed tool discovery and completed-run status checks. **Reload Codex to discover the installed plugin.** No app restart was performed automatically.

Validation: **62 backend tests, two plugin tests, and skill validation passed.** See [operator commands](phase1/USAGE.md) to start and monitor a run.

The service remains idle on loopback with no active jobs or job containers at this verification checkpoint. No React dashboard, host merge, or production deployment has been performed.

The agreed build order is **Phase 0: isolated CLI feasibility → Phase 1: headless core/plugin → Phase 2: dashboard/failure matrix**. Grok is deferred until two live adapters establish the contract. See [implementation decisions](docs/architecture.md) and [Phase 0 checks](phase0/README.md).

Interrupted runs become blocked after restart reconciliation; they do not resume automatically. The retry control fails explicitly with instructions to inspect preserved artifacts and start a new run. Profile cleanup uncertainty retains or quarantines the reservation.
