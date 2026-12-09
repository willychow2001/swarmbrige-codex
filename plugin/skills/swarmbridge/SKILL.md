---
name: swarmbridge
description: Run and monitor isolated parallel Codex and Gemini coding tasks using the local Swarmbridge MCP tools, then inspect independently reviewed Git bundles.
---

# Swarmbridge

Use the connected `swarm_start`, `swarm_status`, `swarm_events`, and `swarm_control` tools. If they are unavailable, report that the local plugin needs enabling or a tool reload; do not substitute host workers.

1. Establish the requested repository, objective, and concrete checks as argument arrays. Start requires the exact root of a clean committed normal Git repository within configured allowed roots. Dirty files, ignored assets, linked worktrees, LFS, and symlinks are unsupported inputs; report the specific blocker without automatically committing, discarding, or moving user work.
2. Call `swarm_start`. The host validates the coordinator's task DAG, schedules available dedicated profiles, and independently reviews each candidate using the other provider. Do not copy login caches to create more concurrency or silently change a model.
3. Inspect `swarm_status` and replay `swarm_events` using the last returned sequence. Report task ownership, review findings, required check results, and cleanup state. The daemon continues if this MCP client disconnects. Pausing prevents new dispatch; cancellation requests whole-container cleanup. Steering records a coordinator message and does not promise native mid-turn delivery.
4. Treat `completed` as a reviewed artifact result. Give the branch, commit, bundle path, and validation limits. It does not imply a host merge or deployment. Interrupted runs block after reconciliation; inspect retained artifacts before creating a new run. Do not repeatedly retry authentication, telemetry, or uncertain cleanup failures.

Credentials belong only in separately provisioned Docker profile volumes. Gemini telemetry must be verified off for each job; the adapter fails closed if unavailable. Never include service discovery tokens, native auth caches, or raw provider logs in progress reports or shared artifacts.
