# Swarmbridge local plugin

This package runs a Python stdio MCP client for the local Swarmbridge daemon. The included manifests target Windows and use `py -3`; they need Python 3.11+, Docker Desktop with Linux containers, a built worker image, and independently provisioned dedicated Phase 0 profiles. It does not contain credentials or Docker runtime state. On Linux, change the MCP command to `python3` and remove `-3` from args.

1. Extract the package into a stable local directory.
2. Run `python setup.py` using an installed Python 3.11+ interpreter. This explicit step creates an isolated virtual environment and installs pinned dependencies. It may access package indexes. Use `--offline --wheelhouse PATH` for a prepared offline wheel directory.
3. Set `SWARMBRIDGE_HOME` to the absolute private directory containing your Swarmbridge `settings.json`, or save that nonsecret path with `python setup.py --service-home PATH --configure-only`. Use the same value for CLI and plugin processes. The launcher fails until a service home is selected. Set `SWARMBRIDGE_PLUGIN_DATA` before setup and launch if you need to select the venv location yourself.
4. Add this folder through Codex's supported local plugin/marketplace flow and enable it. The package includes portable `plugin.json` / `mcp.json` plus Codex compatibility files. Reload tools after enabling the plugin.
5. Confirm the four tools appear: `swarm_start`, `swarm_status`, `swarm_events`, and `swarm_control`. Listing tools does not start a provider. The first tool call connects to or autostarts the local daemon.

The launcher never installs packages or changes consent. Setup is always explicit. It prints setup errors to stderr; stdout belongs to MCP. Runtime credentials remain in dedicated Docker home volumes; the daemon bearer token remains in its private runtime directory. Never include that directory when sharing the package.

The default venv location is `%LOCALAPPDATA%/swarmbridge/plugin/venv` on Windows or `$XDG_DATA_HOME/swarmbridge/plugin/venv` (falling back to `~/.local/share`) on Linux. Setup uses pip isolated mode, ignoring user pip configuration and environment. A configured `SWARMBRIDGE_PLUGIN_DATA` must be the same absolute path during setup and launch.

To reuse an existing isolated environment that already has Swarmbridge installed, select its absolute interpreter path through `SWARMBRIDGE_PYTHON`, or save it with `python setup.py --python PATH --service-home PATH --configure-only`. This writes nonsecret paths without running pip. The launcher checks that the interpreter belongs to a virtual environment.

The portable manifest uses `${PLUGIN_ROOT}`. The Codex compatibility manifest uses a plugin-relative working directory and `launch.py`, avoiding reliance on undocumented Codex-specific root variables. See [OpenAI plugin packaging](https://developers.openai.com/plugins/build/plugins) and the [pinned Codex 0.173.0 normalizer](https://github.com/openai/codex/blob/rust-v0.173.0/codex-rs/codex-mcp/src/plugin_config.rs).

## Maintainer packaging

Run `python plugin/package.py --output dist/swarmbridge-plugin.zip` from the source checkout after source changes settle. It refreshes the bundled Python source, records SHA-256 hashes, and creates `plugin/local-marketplace` for local installation. The archive allowlist contains manifests, launcher/setup scripts, this README, Python source, and `pyproject.toml`. It excludes `.runtime`, `.venv`, provider homes, configuration, tests, logs, evidence, caches, Git history, and candidate bundles. Build output must stay outside the plugin directory. Do not share the directory's development leftovers; share the verified ZIP.

Optional `--local-service-home PATH --local-python PATH` writes these nonsecret absolute paths into the generated local marketplace's `local-config.json` only. That machine-specific file is excluded from the portable ZIP. Environment variables override local settings; the package's local settings override saved per-user plugin settings.

After reviewing the package, register the generated local marketplace with `codex plugin marketplace add /absolute/path/to/plugin/local-marketplace` and install using `codex plugin add swarmbridge@swarmbridge-local`. These commands affect the selected Codex profile. Do not set a disposable `CODEX_HOME` when intending to install into your actual desktop profile. Refresh the desktop app and verify tools; a fixture install does not enable the plugin in your current chat. Follow the host's supported local installation flow if managed policy restricts these commands.

Installing the plugin is separate from starting real tasks. A run can execute native provider commands and mandatory sandbox checks. Completion produces reviewable Git artifacts; merging or deploying them requires a separate action.
