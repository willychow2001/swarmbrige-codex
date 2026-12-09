# Windows installation — v0.1.2 preview

Use this guide for a fresh Windows x64 setup with Linux containers. The bundled agy binary is Linux amd64; macOS/ARM support has not been established. Plugin installation, Docker provisioning, provider login and a verified task are separate steps. The package is self-hosted; there is no hosted credential service. The existing system's live smoke test passed, but a fresh user's complete browser-login/onboarding journey is not yet a verified release claim.

## 1. Prepare the computer

1. Install Python 3.11+, Git for Windows, Node.js 22+, and Docker Desktop. Start Docker Desktop in **Linux containers** mode.
2. Install the pinned host Codex CLI: `npm install -g @openai/codex@0.173.0`. This host CLI is needed for normal browser OAuth into fresh dedicated homes; device login is not the onboarding route.
3. Confirm prerequisites in PowerShell with `py -3 --version`, `git --version`, `node --version`, `codex --version`, and `docker info --format '{{.OSType}}'`. Docker should report `linux`.
4. Confirm your own Codex and Gemini subscriptions can access the intended models. Defaults are `gpt-6.2-sol` and `gemini-4-neon-high`. Provisioning does not buy access, add credits, switch billing mode or silently replace unavailable models.
5. Choose a repository parent directory, such as `C:/Projects`. Only explicitly permitted roots can be used by the service. Start with a disposable committed repository before selecting important work.

The host install command uses Codex's normal plugin-management flow. That CLI may manage its own ordinary user session. Swarmbridge's provisioning automation does not read or copy existing desktop provider caches.

## 2. Download and provision the runtime

1. Download the [plugin ZIP](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/swarmbridge-plugin-0.1.2.zip) and [checksum](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/SHA256SUMS.txt). Compare the checksum text with `Get-FileHash .\swarmbridge-plugin-0.1.2.zip -Algorithm SHA256`. Use the [v0.1.2 release page](https://github.com/willychow2001/swarmbrige-codex/releases/tag/v0.1.2) to inspect the preview status.
2. Extract the archive into a stable directory and open PowerShell in the extracted directory containing `setup.py` and `onboard.py`.
3. Preview the explicit setup: `py -3 setup.py --configure --allowed-root 'C:/Projects' --runtime --plan`. Replace the example root with your chosen directory.
4. Apply it: `py -3 setup.py --configure --allowed-root 'C:/Projects' --runtime`. This installs an isolated virtual environment, saves service settings, builds the supplied Docker contexts, and starts the dedicated proxies. Bootstrap containers are created with `--no-recreate`; existing bootstrap profiles are preserved. Run setup while this runtime is idle because proxy services may be updated.
5. Keep the resulting service-home path. The default is `%LOCALAPPDATA%/swarmbridge/plugin/service`; the isolated environment is `%LOCALAPPDATA%/swarmbridge/plugin/venv`. Do not put runtime state in the extracted release directory or share it with others.

A source checkout uses `py -3 plugin/setup.py ...` instead. The portable ZIP contains its own Python source and Docker contexts; it does not depend on the original developer's checkout. Setup can access package indexes and image/package registries. `--offline --wheelhouse PATH` only supplies Python dependencies; it does not make missing Docker images or provider login available offline.

For another private home, pass `--service-home 'C:/path/to/private-service'` consistently to setup and onboarding. `--configure-only` skips pip; it is not a replacement for an installed isolated interpreter. Existing service settings are preserved rather than silently overwritten. Model/profile changes require deliberate configuration inspection.

## 3. Authenticate three dedicated profiles

1. Run `py -3 onboard.py codex-coordinator`. Complete the normal browser OAuth flow in the fresh private Codex home opened by the helper.
2. Run `py -3 onboard.py codex-worker`. Complete a second independent normal browser login. You may use the same permitted Codex account/subscription for both sessions; two paid Codex accounts are not required. Never seed the worker with the coordinator's cache.
3. Run `py -3 onboard.py gemini-worker`. Complete native OAuth and any account onboarding manually in the dedicated container. Read Terms yourself before accepting. Turn optional **Enable Telemetry** off using the native account setting, then leave the CLI without sending a model prompt.
4. Keep optional telemetry off for **both providers**. The worker disables Codex analytics, feedback and exporters; Gemini must show a verifiable off state before inference. A missing/ambiguous privacy view blocks the job. Neither setup nor the launcher changes consent for you.
5. Keep one active principal per dedicated profile. The default capacity is two worker slots plus a coordinator, with separate profile volumes and networks. Adding slots requires additional independently authenticated profiles, never copied refresh-token caches.

The Codex helper creates a fresh private login home per invocation and refuses to overwrite an existing authenticated target. It transfers only that newly authorized cache to the dedicated container, then removes its temporary host cache. Existing desktop profiles are not an input. Gemini authentication stays in its dedicated Docker profile.

`onboard.py PROFILE --plan` previews actions. If onboarding leaves a stale helper, inspect it before deliberately running `onboard.py PROFILE --cleanup`; cleanup is limited to the helper's own labeled/name-matched container. Do not prune Docker or delete authenticated volumes to retry a login. Use `--codex PATH` if the helper must select a particular installed host CLI.

## 4. Install the Codex plugin

1. Register the versioned public marketplace:

   ```powershell
   codex plugin marketplace add https://github.com/willychow2001/swarmbrige-codex.git --ref v0.1.2
   ```

2. Install the plugin:

   ```powershell
   codex plugin add swarmbridge@swarmbridge
   ```

3. Reload Codex through its supported reload/restart control. Installation does not force an app restart or refresh tools in an already-open chat.
4. Confirm `swarm_start`, `swarm_status`, `swarm_events` and `swarm_control` are discoverable. Discovery starts no provider task. Missing setup/interpreter/service-home messages mean the earlier provisioning stage is incomplete.
5. Keep setup and launcher data paths consistent. If you chose another service home, select it through the saved setup configuration or `SWARMBRIDGE_HOME` in Codex's launch environment.

The canonical reference is `swarmbridge@swarmbridge`; the repository name intentionally remains `swarmbrige-codex`. Before the tag/assets are published, contributors can omit `--ref` to use the changing `master` branch. Managed Codex policy may restrict marketplace installation; follow the application's supported policy flow rather than editing authentication files.

## 5. Verify a first task

1. Check runtime connectivity from PowerShell. With default paths:

   ```powershell
   $swarmPython = Join-Path $env:LOCALAPPDATA 'swarmbridge/plugin/venv/Scripts/python.exe'
   $swarmHome = Join-Path $env:LOCALAPPDATA 'swarmbridge/plugin/service'
   & $swarmPython -m swarmbridge --home $swarmHome list
   ```

   If you selected another service home, replace `$swarmHome` with that same absolute path. The explicit `--home` avoids selecting a runtime under the current directory. This connects to or starts the private authenticated loopback daemon; listing runs is not a model-access test.
2. Select a disposable repository under the allowed root. It needs an existing committed HEAD and a clean tracked/untracked state. Commit or stash intentionally before starting; Swarmbridge does not do that for you. Ignored assets, linked worktrees, submodules, symlinks and Git LFS are unsupported preview inputs.
3. Ask Codex to use `swarm_start` for a small bounded change, giving the repository's absolute path and meaningful required check arguments. Checks run inside the Linux verification container. For a Python repository with existing tests, an example check is `["python3","-m","unittest","discover","-s","tests"]`; choose checks appropriate to your project and available container tools.
4. Inspect `swarm_status` and replay progress with `swarm_events`. The service must verify configured model provenance/privacy, produce a candidate, obtain acceptance from the other provider, run required checks and verify terminal cleanup. Authentication alone does not establish these outcomes.
5. Inspect the returned named review branch and bundle. Confirm the expected files/functions exist, checks passed, profiles returned to idle, and the source repository stayed unchanged. Import or merge through your normal review process only after that inspection.

Default task models can be configured deliberately, but runtime discovery must confirm exact availability. An unavailable model blocks work. The implementation does not silently fall back to another model or a paid API backend.

## Controls and limits

| Situation | Behavior |
| --- | --- |
| Pause | Stops dispatch of new work; active jobs may continue. |
| Steering | Records a coordinator message; active native turns cannot be assumed to accept immediate steering. |
| Cancellation | Stops owned containers and requires observed cleanup before freeing the profile. Uncertainty retains or quarantines ownership. |
| Service restart | Reconciles owned containers and blocks interrupted runs for inspection. It does not resume uncertain work automatically. |
| Retry | Interrupted-run retry rejects explicitly. Inspect retained artifacts and create a new run. Eligible transient task failure has one bounded retry; review/conflict repair has one attempt. |

The service is local and loopback-only. Do not expose its endpoints, bearer token, discovery file, provider caches or raw authentication logs. A completed run never merges, publishes or deploys automatically. The browser dashboard and broader crash/restart/failure matrix remain Phase 2 work.

See [operator commands](../phase1/USAGE.md), [release notes](RELEASE_NOTES_v0.1.2.md), and [architecture](architecture.md). Project code and its bundled skill use the [MIT license](../LICENSE); third-party components retain their respective licenses.
