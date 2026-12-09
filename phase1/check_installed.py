"""Check the installed plugin launcher against an existing completed run."""
import asyncio
import json
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    launcher=Path(sys.argv[1]).resolve()
    params=StdioServerParameters(command=sys.executable,args=[str(launcher)],cwd=str(launcher.parent))
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as session:
            await session.initialize()
            tools=await session.list_tools()
            names=sorted(t.name for t in tools.tools)
            assert names==['swarm_control','swarm_events','swarm_start','swarm_status']
            response=await session.call_tool('swarm_status',{'run_id':sys.argv[2]})
            assert not response.is_error
            result=response.structured_content or json.loads(response.content[0].text)
            assert result['status']=='completed'
            print(json.dumps({'installed_launcher':'PASS','tools':names,'run_id':result['id'],'status':result['status']}))


if __name__=='__main__':
    asyncio.run(main())
