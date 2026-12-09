# v0.1.2 — Windows portable preview

This release prepares Swarmbridge for a user's own Windows x64 computer with Linux containers. The bundled agy binary is Linux amd64; tested macOS/ARM support is not claimed. It remains a preview until the complete first-user native authentication/onboarding flow is independently exercised by an operator. Existing live smoke evidence proves the already-provisioned system's headless task path; it does not prove a fresh machine or every subscription is ready.

## Included

- A canonical GitHub-root marketplace named `swarmbridge`, installing plugin `swarmbridge@swarmbridge` from [willychow2001/swarmbrige-codex](https://github.com/willychow2001/swarmbrige-codex), default branch `master`.
- A self-contained plugin ZIP with Python source, explicit isolated-venv setup, Docker build contexts and manual onboarding helpers. The launcher does not install dependencies, build images, log into providers or accept consent.
- Explicit runtime configuration for an allowed repository root, dedicated restricted networks/proxies and independently authenticated profile volumes. Default capacity is a Codex coordinator plus Codex and Gemini worker slots.
- Native model discovery and provenance checks. Defaults are `gpt-6.2-sol` and `gemini-4-neon-high`; configured unavailable models block rather than silently substituting.
- An updated Windows install guide separating plugin installation, runtime provisioning, authentication and successful task verification.

## Install and prerequisites

Use the [Windows guide](INSTALL.md). Requirements: Python 3.11+, Git for Windows, Docker Desktop with Linux containers, Node.js 22+, pinned host Codex CLI 0.173.0, and your own eligible provider subscriptions. Container native CLI versions remain pinned to Codex 0.173.0 and agy 1.5.25. Container image reconstruction is not fully bit-reproducible because Debian packages are not snapshot-pinned.

Codex login is normal browser OAuth in a fresh dedicated home for each principal, never device login or a desktop-cache export. Coordinator and worker may use the same permitted account/subscription through separate fresh sessions; two paid Codex accounts are not required. Gemini requires your own eligible subscription, with native OAuth/Terms and telemetry consent handled manually inside its dedicated container. Keep optional telemetry off for both providers. No shared credential family, hosted credential service, automatic model fallback, billing-policy change or API-mode conversion is provided.

Release assets: [swarmbridge-plugin-0.1.2.zip](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/swarmbridge-plugin-0.1.2.zip) and [SHA-256 checksum](https://github.com/willychow2001/swarmbrige-codex/releases/download/v0.1.2/SHA256SUMS.txt). Compare the downloaded ZIP with the published checksum before extraction. These links target the v0.1.2 preview tag; assets are available only after publication.

## Verification scope

The existing Phase 1 live MCP proof completed parallel Codex/Gemini implementation, two accepted independent cross-provider reviews, serialized integration, required checks, bundle verification, client-disconnect survival/reconnection and terminal cleanup while preserving the source repository. Its evidence is documented in [Phase 1 verification](../phase1/VERIFICATION.md). This historical live proof was not repeated through fresh-user authentication for the portable release.

The final release-specific checks passed:

1. **62 backend tests and 25 plugin tests** passed. The release audit verified all 45 ZIP entries, including the MIT license and every recorded file checksum.
2. An actual extracted ZIP created a fresh isolated virtual environment and installed Swarmbridge 0.1.2 into its own site-packages. Private service settings used the selected allowed root and service home.
3. The extracted runtime plan and all three onboarding plans passed. The extracted launcher initialized and exposed all four MCP tools without starting a daemon, native login or provider request.
4. Both Docker images built from the packaged contexts under isolated image tags. A network-disabled, credential-free container with an anonymous volume verified UID1000 and writable workspace ownership; no authenticated profile volumes were used.
5. The frozen ZIP SHA-256 is `6c773a7c1c23251ca90a020e50b922af308a4f1ecf4c8dc1126a6c4120821974`. The release workflow is configured to check Windows/Ubuntu and image builds before publishing the preview; hosted workflow completion is separate from the local results above.

Fresh-user native login and a complete first-install model task remain operator verification steps for this preview. Installing the marketplace or listing four MCP tools is not equivalent to those checks. The initial launcher may report an actionable missing-runtime/configuration error until explicit setup is complete.

## Limits carried forward

- Clean committed normal Git roots only. Ignored assets, linked worktrees, submodules, symlinks and Git LFS remain unsupported.
- Dedicated profiles are reserved through verified cleanup. Restart reconciliation blocks interrupted runs; it does not resume uncertain work. Interrupted-run retry is explicitly unavailable.
- Completion returns a named review branch and Git bundle. Host merge, publication and deployment require separate actions.
- The Phase 2 browser dashboard and broader crash/restart/failure matrix are not included.
- Project code and the bundled workflow skill use the owner-selected [MIT license](../LICENSE). Third-party CLIs, dependencies and container images retain their respective licenses.

Windows CI test fixtures canonicalize temporary paths so short 8.3 aliases and long user-directory names compare consistently. The earlier v0.1.1 tag did not publish a release because CI withheld it.
