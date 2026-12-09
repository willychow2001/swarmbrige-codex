# Swarmbridge — Windows x64 preview

Run a Codex coordinator with isolated Codex and Gemini workers, then receive an independently reviewed Git bundle. Swarmbridge runs locally: Python owns scheduling/state, Docker owns worker boundaries, and your provider subscriptions supply model access. Completion does not merge or deploy your changes.

**v0.1.2 is a preview.** The existing headless system passed a real two-provider implementation/review/integration smoke test. The portable first-user authentication flow still needs operator verification on a fresh machine; installing this plugin alone does not prove runtime readiness. See [release notes](docs/RELEASE_NOTES_v0.1.2.md) and [verification evidence](phase1/VERIFICATION.md).

Release checks passed: **62 backend tests, 25 plugin tests, and all 45 ZIP entries/checksums**. The extracted ZIP installed into a fresh isolated virtual environment, created private service settings, passed runtime and three onboarding plans, and exposed all four tools through its actual launcher. Packaged Docker contexts built successfully; a credential-free, network-disabled container verified UID1000 workspace writes. These checks sent no native login or model request; the complete fresh-user authentication path remains manual preview verification.

## Get started on Windows

1. On Windows x64, install Python 3.11+, Git for Windows, Docker Desktop using Linux containers, and Node.js 22+. Install the pinned host login CLI with `npm install -g @openai/codex@0.173.0`. You need your own eligible Codex and Gemini subscription access to the selected models.
2. Download the [v0.1.2 plugin ZIP](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/swarmbridge-plugin-0.1.2.zip) and [SHA-256 checksum](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/SHA256SUMS.txt). Compare `Get-FileHash .\swarmbridge-plugin-0.1.2.zip -Algorithm SHA256` with the checksum, extract into a stable directory, and open PowerShell there.
3. Run `py -3 setup.py --configure --allowed-root 'C:/Projects' --runtime`, replacing the example with the parent directory containing your repositories. This explicit step installs the isolated Python environment and prepares Docker resources; it does not authenticate you.
4. Run `py -3 onboard.py codex-coordinator`, `py -3 onboard.py codex-worker`, and `py -3 onboard.py gemini-worker` separately. Complete fresh normal-browser OAuth for each Codex profile. Complete Gemini's native container login manually and turn optional telemetry off. Never copy an existing desktop cache or one profile's credentials into another.
5. Install the plugin from the GitHub marketplace below and reload Codex. Follow the [complete Windows guide](docs/INSTALL.md) for readiness checks and your first clean-repository task.

```powershell
codex plugin marketplace add https://github.com/willychow2001/swarmbrige-codex.git --ref v0.1.2
codex plugin add swarmbridge@swarmbridge
```

The versioned links and `--ref` target the preview release. Before that tag/assets are published, contributors can use the repository's `master` branch by omitting `--ref`; branch installs may change. Your normal Codex installation command manages its own plugin configuration. The provisioning helper does not read your existing desktop provider credentials.

## What is ready, and what is separate

| State | Meaning |
| --- | --- |
| Plugin installed | Codex can discover the four MCP tools after reload. Initial launch can report missing setup/configuration until the explicit setup is complete. |
| Runtime provisioned | The isolated Python environment, worker image, restricted networks/proxies, service settings, and three dedicated profile volumes exist. |
| Profiles authenticated | Two independent Codex browser logins and one Gemini native login completed in dedicated profiles; existing desktop caches were not reused. |
| Ready for a task | Required model access and privacy checks pass, the repository meets input rules, and a disposable smoke task completes with verified cleanup. |

The default models are `gpt-6.2-sol` and `gemini-4-neon-high`. Native model discovery checks the configured model; unavailable access blocks the task rather than substituting another model. Model settings are configurable, but availability is account-dependent. The default provisioned capacity is **two worker slots plus one coordinator**, with one independently logged-in profile per active principal. The two Codex sessions may use the same permitted account/subscription; two paid Codex accounts are not required. Each session still needs its own fresh login and cache, alongside your Gemini subscription.

## Current limits

- Use a clean, committed, normal Git repository. Untracked changes and ignored assets block input; linked worktrees, submodules, symlinks and Git LFS are unsupported in this preview.
- Workers use separate named volumes and restricted networks. No host repository or Docker socket is mounted; provider credentials remain in dedicated Docker volumes. Keep optional telemetry off for both providers.
- Pause stops new dispatch. Restart reconciliation blocks interrupted runs for inspection; it does not automatically resume them. Interrupted-run retry rejects explicitly; inspect retained artifacts and start a new run.
- Output is a named review branch and Git bundle. Import, merge, publication and deployment require a separate decision. There is no hosted credential service or automatic API-billing conversion.
- The Phase 2 browser dashboard and broader crash/restart/failure matrix are not included. The bundled agy binary is Linux amd64; macOS/ARM support is not claimed. Start with the [Windows install guide](docs/INSTALL.md), then use the [operator commands](phase1/USAGE.md).

## Plugins, skills and runtime components

These are the components used by the shipped integration. Installing unrelated Codex plugins or the developer's personal skill collection is unnecessary.

| Component | Role |
| --- | --- |
| Swarmbridge Codex plugin + bundled workflow skill | The plugin exposes four local MCP tools; [the bundled Swarmbridge skill](plugin/skills/swarmbridge/SKILL.md) explains when and how Codex should use them. |
| Native Codex CLI 0.173.0 + Antigravity `agy` 1.5.25 | Provider adapters use the native CLI protocols and dedicated subscription-authenticated profiles. The host Codex CLI is also used for fresh normal-browser login. |
| Docker Desktop Linux containers + Squid | Separate worker/profile volumes and internal networks; allowlisted proxy egress. Docker runs locally. |
| Python 3.11+ with FastAPI, Uvicorn, httpx and official MCP SDK 2.3.0 | Local HTTP control service and stdio MCP integration; exact package pins are in [pyproject.toml](pyproject.toml). |
| SQLite | Durable task/profile state and event replay, accessed through Python's standard library. |

### Development-only skills used

These personal Codex workflows helped build the project. They are not bundled dependencies or installation requirements; no public origin is asserted for these local skill files.

| Skill | Development purpose |
| --- | --- |
| `skill-routing` | Choose a focused workflow for each implementation stage. |
| `bot-engineering-delivery` | Implement, check and report engineering changes with evidence. |
| `skill-creator` | Author and validate the bundled Swarmbridge workflow skill. |
| `grill-me` / `grilling` | Stress-test the initial design and surface unresolved decisions. |

### References and inspiration

| Reference | How it relates |
| --- | --- |
| [OpenAI Agents SDK for Python](https://github.com/openai/openai-agents-python) | A design reference for multi-agent workflows. It is not an imported runtime dependency here: Swarmbridge uses custom native CLI adapters and a host-owned scheduler. |
| [Ovich/swarmstorm](https://github.com/Ovich/swarmstorm) | Inspiration for subscription-backed parallel coding and review workflows; it is not required to install or run Swarmbridge. |
| [OpenAI plugin packaging](https://developers.openai.com/plugins/build/plugins) and [Codex app-server](https://developers.openai.com/codex/app-server) | Official references for plugin structure and the native Codex integration protocol. |
| [Model Context Protocol documentation](https://modelcontextprotocol.io/docs/getting-started/intro) | The protocol reference for exposing the local tools. |
| [Google Antigravity CLI documentation](https://antigravity.google/docs/getting-started/?tab=cli) | Official reference for native Gemini/Antigravity installation, authentication and CLI behavior. |

This is an independent project; references do not imply endorsement or affiliation. The project and its bundled skill use the [MIT license](LICENSE). Third-party CLIs, dependencies and container images retain their respective licenses.

Source: [willychow2001/swarmbrige-codex](https://github.com/willychow2001/swarmbrige-codex), default branch `master`. See [architecture](docs/architecture.md) for security and lifecycle decisions and [project status](PROJECT_STATUS.md) for development history.
