# Phase 1 local usage

Use one private `SWARMBRIDGE_HOME` for CLI and plugin. Python dependencies belong in an isolated virtual environment. Existing desktop provider credentials are never a setup source.

## 1. Prepare and configure

The dedicated Phase 0 profiles, restricted networks, proxies, and Gemini telemetry-off consent must already exist. Build the Phase 1 worker image using the repository's supplied Docker files. Configure references to that image and the permitted repository root:

```powershell
$env:SWARMBRIDGE_HOME = Join-Path $PWD '.runtime/service'
& ./.venv/Scripts/python.exe -m swarmbridge configure-phase0 --project 'C:/path/to/allowed/project' --image swarmbridge-worker:local
```

Configuration refuses to overwrite existing settings. Inspect `settings.json` deliberately when changing profile IDs, model names, allowed roots, or image/network references. Never put tokens into settings. The service runtime directory contains an authentication token and must remain private.

## 2. Start a run

The repository must be committed and clean. Supply required checks as arrays of argument strings, executed in the verification container. They are not shell command strings.

```powershell
& ./.venv/Scripts/python.exe -m swarmbridge start 'C:/path/to/allowed/project' 'Implement the requested change and review the result' --checks '[["python3","-m","unittest","discover","-s","tests"]]'
& ./.venv/Scripts/python.exe -m swarmbridge list
& ./.venv/Scripts/python.exe -m swarmbridge status RUN_ID
& ./.venv/Scripts/python.exe -m swarmbridge events RUN_ID --after 0
```

The CLI autostarts or reconnects to the authenticated loopback daemon. To run it visibly in an operator terminal, use `python -m swarmbridge serve`. `--home PATH` is a global option placed before the command. CLI output does not include the service bearer token.

## 3. Control and observe

```powershell
& ./.venv/Scripts/python.exe -m swarmbridge control RUN_ID pause
& ./.venv/Scripts/python.exe -m swarmbridge control RUN_ID resume
& ./.venv/Scripts/python.exe -m swarmbridge control RUN_ID steer --text 'Keep the existing public interface'
& ./.venv/Scripts/python.exe -m swarmbridge control RUN_ID cancel
```

Pause stops dispatch of new work; cancellation stops owned workers. Steering is a coordinator message, not a guarantee that an already-running native turn can be interrupted or redirected. Check persisted state and event history for the resulting action. Interrupted-run retry is unavailable in v1: inspect retained artifacts and create a new run. Eligible transient task failures have one bounded automatic retry; review or conflict repair has one attempt.

The HTTP service provides authenticated `/health`, `/runs`, `/runs/{id}`, `/runs/{id}/history?after=N`, and SSE `/runs/{id}/events`. SSE resumes using `Last-Event-ID`; mutating routes require `Idempotency-Key`. Keep these endpoints loopback-only. Do not paste discovery files, authorization headers, or token-bearing logs into chat.

## 4. Use the Codex plugin

Build the source-only package with `python plugin/package.py --output dist/swarmbridge-plugin.zip`. Extract it into a stable directory and follow [the plugin setup instructions](../plugin/README.md). Package setup explicitly installs pinned dependencies in its own venv; launch performs no package installation. Set `SWARMBRIDGE_HOME` consistently so the plugin reconnects to the same daemon.

MCP exposes `swarm_start`, `swarm_status`, `swarm_events`, and `swarm_control`. Tool discovery is safe without a configured provider; calling a tool may autostart the daemon. No marketplace registration, local installation, or remote upload is performed by packaging.

## 5. Review the output

Inspect run state, verification evidence, reviewer findings, and the returned bundle path. Candidate bundles preserve new/binary files and contain a single candidate commit relative to the task base. A completed run does not merge into the source repository or deploy a change. Import or merge only after reviewing the artifact through your normal repository workflow.

Gemini jobs verify the account-scoped Enable Telemetry setting through a fresh native read-only configuration view and fail closed when that view is not verifiable. They never accept Terms, onboard an account, or change consent. Runtime model selection requires exact native provenance; unavailable or substituted models fail the job. Dedicated profiles are serialized rather than copied for extra workers.
