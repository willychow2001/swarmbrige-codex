# Swarmbridge plugin — v0.1.2 preview

This Windows x64-first package exposes `swarm_start`, `swarm_status`, `swarm_events` and `swarm_control` through a local Python stdio MCP client. It includes Python source, explicit virtual-environment setup, Docker build contexts, and manual authentication helpers. It contains no provider credentials or preconfigured user runtime. The bundled agy binary targets Linux amd64; tested macOS/ARM support is not claimed.

## Install and provision

1. Install Python 3.11+, Git, Docker Desktop with Linux containers, and Node.js 22+. Install the pinned host login CLI with `npm install -g @openai/codex@0.173.0`. Use your own eligible Codex/Gemini subscriptions.
2. From the extracted ZIP directory run `py -3 setup.py --configure --allowed-root 'C:/Projects' --runtime`. From a source checkout use `py -3 plugin/setup.py --configure --allowed-root 'C:/Projects' --runtime`. Replace the example allowed root with your repository parent directory.
3. From the extracted directory run `py -3 onboard.py codex-coordinator`, `py -3 onboard.py codex-worker`, and `py -3 onboard.py gemini-worker` separately. Each Codex login uses a fresh private browser-OAuth home. Gemini login and telemetry-off consent are manual inside its dedicated container. Source checkouts use `plugin/onboard.py` instead.
4. Register `https://github.com/willychow2001/swarmbrige-codex.git` using `codex plugin marketplace add https://github.com/willychow2001/swarmbrige-codex.git --ref v0.1.2`, then install with `codex plugin add swarmbridge@swarmbridge` and reload Codex. Before the preview tag exists, omit `--ref` for the changing `master` branch.
5. Confirm all four tools appear. Tool discovery is separate from model readiness; follow the [full Windows guide](https://github.com/willychow2001/swarmbrige-codex/blob/master/docs/INSTALL.md) before starting a task.

Use normal browser OAuth, not device login. Never initialize a profile from desktop credentials or copy a refresh-token cache between profiles. Each concurrently active principal owns one independent profile. The two Codex sessions may use the same permitted account/subscription; they require separate fresh logins, not two paid accounts. Gemini requires your own eligible subscription. The default setup provisions a Codex coordinator, Codex worker, and Gemini worker; it does not provide three worker slots.

## Setup behavior

The launcher never runs pip, provisions Docker resources, logs into providers, or changes consent. Missing environment/configuration is an expected setup error until the explicit setup succeeds. `setup.py --plan` prints intended actions without applying them. `--configure-only` skips pip; `--offline --wheelhouse PATH` supports a prepared dependency directory. `onboard.py PROFILE --plan` previews authentication actions without Docker/auth execution.

Default user data is `%LOCALAPPDATA%/swarmbridge/plugin` on Windows. The isolated interpreter lives in its `venv` directory and the default service home in `service`. `--service-home PATH` selects another private runtime directory; keep that selection consistent for setup, onboarding and launch. `SWARMBRIDGE_PLUGIN_DATA` can select another absolute plugin-data directory and must be consistent across setup and launch. `SWARMBRIDGE_HOME` selects the service home when launching.

To reuse an isolated interpreter with Swarmbridge already installed, use `setup.py --python PATH --service-home PATH --configure-only` or set `SWARMBRIDGE_PYTHON`. The launcher checks that the interpreter belongs to a virtual environment. Runtime settings contain nonsecret paths/profile references; provider caches remain in Docker volumes and the daemon bearer token remains in its private runtime directory. Do not share that directory.

The configured defaults are `gpt-6.2-sol` and `gemini-4-neon-high`. Native discovery must confirm the chosen model; no automatic substitution or API billing-mode conversion occurs. Gemini privacy state must be verifiably off before inference; Codex analytics/feedback/exporters are disabled by the worker path. This is a preview, and fresh-user native authentication still requires operator verification.

## Maintainer packaging

From the repository root:

```powershell
py -3 plugin/package.py --output dist/swarmbridge-plugin-0.1.2.zip --sha256 dist/SHA256SUMS.txt
```

The allowlist includes manifests, setup/launcher/onboarding helpers, the packaged workflow skill, bundled Python source, and required Docker contexts. It excludes runtime state, credentials, local settings, logs, evidence, caches, Git history and candidate bundles. Build output must remain outside `plugin`. Publish only the verified ZIP and checksum, not a working directory containing development leftovers.

Release assets: [ZIP](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/swarmbridge-plugin-0.1.2.zip) · [SHA-256](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/SHA256SUMS.txt). The canonical public marketplace/plugin reference is `swarmbridge@swarmbridge`. Generated local development marketplaces are a separate install source.

The package includes the [Swarmbridge workflow skill](skills/swarmbridge/SKILL.md); no personal development skill collection is required. Runtime uses the local Python MCP/control service, native Codex 0.173.0 and agy 1.5.25 adapters, Docker/Squid and SQLite. See the [project dependency/reference guide](https://github.com/willychow2001/swarmbrige-codex#plugins-skills-and-runtime-components) for the distinction between runtime components, development-only workflows and inspiration.

Project code and the bundled skill use the [MIT license](https://github.com/willychow2001/swarmbrige-codex/blob/master/LICENSE); third-party components retain their respective licenses. Packaging, plugin installation, runtime provisioning, authentication and a verified model task are distinct outcomes. Completion returns reviewable Git artifacts; it never merges or deploys automatically.
