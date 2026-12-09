"""Credential-free stdio initialization/list-tools check; calls no service tool."""
import asyncio
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    project = Path(__file__).resolve().parent.parent
    args = [str(Path(sys.argv[1]).resolve())] if len(sys.argv)>1 else ['-m','swarmbridge.mcp_server']
    params = StdioServerParameters(command=sys.executable,args=args,
        env={'PYTHONPATH':str(project/'src'),'PYTHONNOUSERSITE':'1'},cwd=str(project))
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write,read_timeout_seconds=15) as session:
            await session.initialize()
            result = await session.list_tools()
            names = sorted(tool.name for tool in result.tools)
            assert names == ['swarm_control','swarm_events','swarm_start','swarm_status'], names
            print('MCP initialization and list-tools PASS: '+', '.join(names))


if __name__=='__main__':
    asyncio.run(main())
