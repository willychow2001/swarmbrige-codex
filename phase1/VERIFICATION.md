# Phase 1 verification — 2026-12-08

**PASS: the headless Phase 1 path completed through MCP on a disposable repository.** The owning evidence is [live-mcp-proof.json](evidence/live-mcp-proof.json), a sanitized local artifact excluded from Git. This closes the implementation/review/integration proof; the broader restart and failure matrix remains Phase 2 work.

## Final live proof

Run `2f493c18a775460f` produced branch `codex/swarm-2f493c18a775460f` and HEAD `cd2a1394b9962b2048c6d3b5331523048ca6cfd9`. The bundle advertises both the named branch and HEAD. Its local output is `.runtime/service/runs/2f493c18a775460f/review.bundle`; it was not merged into the source repository.

| Check | Verified result |
| --- | --- |
| Implementation and independent review | Codex `gpt-6.2-sol` implemented alpha; Gemini `gemini-4-neon-high` implemented beta. Gemini accepted alpha and Codex accepted beta. Gemini telemetry was verified off for both its implementation and review jobs. |
| Serialized integration and required checks | Beta integrated first (event 2217), alpha second (2304). Required `python3 -B verify.py` checks exited 0 after beta (2216), after alpha (2303), and at final verification (2402). |
| Artifact verification | A credential-free helper imported the final bundle and verified both modules explicitly: `alpha.answer()==42` and `beta.answer()==84`. This supplements the incremental check, which permits missing modules before their tasks integrate. |
| Client lifetime and MCP reconnection | MCP started the run. A harness MCP-response field parsing bug ended the initial client; the independent daemon continued the same job. The harness reconnected, monitored that job, and a new MCP client successfully read status and replayed events. No replacement run was substituted for this proof. |
| Cleanup and source preservation | Evidence records source clean, source HEAD unchanged, final modules verified, and all profiles idle. Cleanup was verified for both implementation jobs, both review jobs, and the coordinator. The service remains idle on loopback; no active jobs or job containers remained at the final checkpoint. |

## Local checks and packaging

The final combined run passed **62 backend tests**. Both plugin tests and the skill quick validator also passed. The workflow skill is included in the package and validated.

The local plugin was installed and enabled in the explicitly selected `<CODEX_HOME>` plugin configuration. Its historical cache is `plugins/cache/swarmbridge-local/swarmbridge/0.1.0`. This installation did not read or change existing provider-authentication stores. `phase1/check_installed.py` exercised the actual installed `launch.py`: initialization, discovery of all four MCP tools, and `swarm_status` for the completed proof run passed. **Codex must reload to discover the installed plugin; no automatic app restart occurred.**

The package contains 24 files. ZIP SHA-256: `75b97e85d5e4601eea4cb9e4c90cc25f2b0ef58391f4f2979137cf1e97437509`.

The worker image build passed. A credential-free, network-disabled probe with a read-only root and anonymous workspace volume verified UID1000, `/workspace/repo` owner1000, a successful write/delete, and the worker entry file. Only the new verifier proxy was started by the dedicated verification-proxy command. Subsequent native Gemini automatic-mode/read-only review compatibility was also verified in Docker by the main implementation run.

## Defects resolved during verification

The early failed attempts exposed five groups of issues. Their results were retained as failures until the corrected end-to-end run passed:

1. Gemini privacy-view TTY dimensions prevented reliable telemetry-off recognition; the native view now fails closed unless consent state is verified.
2. Codex nested execution initially produced no candidate changes; native command execution was corrected without host execution fallback.
3. Worker exit raced artifact collection; a bounded 30-second artifact wait permits collection before terminal cleanup.
4. Provider review envelopes and tool-schema numeric semantics required native structured-result handling and validation fixes. Invalid requests remain rejected instead of silently widening authority.
5. Read-only reviewer execution and native Gemini automatic-mode compatibility required a corrected restricted-container path; the resulting review path passed live verification.

The final MCP harness field-name bug affected monitoring, while the daemon continued the job; reconnection and replay verified the separation. A transient execution-permission interruption was resolved through normal approval and was not treated as a provider-authentication defect.

## Boundaries and remaining limits

1. Inputs require committed HEAD, exact normal Git root, and clean tracked/untracked state. Ignored assets block conservatively. Submodules, symlinks, Git LFS and unsafe tree modes/paths are unsupported. Workers and integration use separate named volumes; candidate bundles never receive host checkout.
2. Dedicated independently provisioned provider profiles remain reserved through verified container cleanup. Containers use UID1000, read-only root, temporary `/tmp`, dropped capabilities, no-new-privileges, resource bounds and restricted per-profile networks. No desktop credential directory, host repository, sibling workspace or Docker socket is mounted. No API billing-mode changes or arbitrary model substitution were made.
3. Restart reconciliation checks ownership before stopping containers and blocks interrupted runs for inspection. It does not resume uncertain work automatically. Interrupted-run retry explicitly rejects with instructions to inspect artifacts and start a new run; one bounded eligible transient-task retry and one repair attempt are separate mechanisms.
4. Pause stops new dispatch. Steering records coordinator messages and does not guarantee mid-turn native steering. Cleanup uncertainty retains or quarantines a profile. Client-loss survival is proven by the final run; it is not a claim that the full crash/restart, cancellation-race and failure matrix has passed.
5. The browser dashboard and broader failure/restart matrix remain Phase 2. Desktop reload, host merge, publishing and production deployment are separate actions. The private authenticated loopback daemon remains running and idle; the final `docker ps --filter label=app=swarmbridge` check returned no job containers. The status command reports the completed run and all profiles idle.
