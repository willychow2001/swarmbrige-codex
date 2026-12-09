"""Codex stdio tools. The independently supervised daemon owns running jobs."""
import asyncio
from mcp.server.mcpserver import MCPServer
from .cli import request

server = MCPServer('swarmbridge', log_level='WARNING', instructions='Run isolated multi-provider tasks. Inspect status and event history; completion returns a review bundle, never a host merge.')


@server.tool()
async def swarm_start(repo: str, objective: str, checks: list[list[str]]) -> dict:
    """Start a clean committed repository snapshot with explicit sandbox check argv."""
    return await asyncio.to_thread(request, 'POST', '/runs', dict(repo=repo, objective=objective, checks=checks))


@server.tool()
async def swarm_status(run_id: str) -> dict:
    """Read persisted run and task state."""
    return await asyncio.to_thread(request, 'GET', '/runs/' + run_id)


@server.tool()
async def swarm_events(run_id: str, after: int = 0) -> list[dict]:
    """Replay up to 200 ordered progress and inter-agent communication events."""
    return await asyncio.to_thread(request, 'GET', f'/runs/{run_id}/history?after={after}')


@server.tool()
async def swarm_control(run_id: str, action: str, text: str = '') -> dict:
    """Pause dispatch, resume, cancel all owned containers, or steer the coordinator."""
    if action not in ('pause', 'resume', 'cancel', 'steer'):
        raise ValueError('Unsupported action')
    return await asyncio.to_thread(request, 'POST', f'/runs/{run_id}/{action}', {'text':text} if text else {})


def main():
    server.run(transport='stdio')


if __name__ == '__main__':
    main()
