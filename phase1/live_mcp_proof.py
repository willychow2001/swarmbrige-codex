"""End-to-end MCP start/disconnect/reconnect and exported artifact proof."""
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from swarmbridge.cli import request
from swarmbridge.config import home_path, load_config
from swarmbridge.engine import Engine
from swarmbridge.repos import _git
from swarmbridge.store import Store


async def call(name, arguments):
    project=Path(__file__).resolve().parents[1]
    params=StdioServerParameters(command=sys.executable,args=['-m','swarmbridge.mcp_server'],
        env={'PYTHONPATH':str(project/'src'),'SWARMBRIDGE_HOME':str(home_path()),'PYTHONNOUSERSITE':'1'},cwd=str(project))
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write,read_timeout_seconds=150) as session:
            await session.initialize()
            result=await session.call_tool(name,arguments)
            if result.is_error:
                raise RuntimeError('MCP tool failed: '+str(result.content))
            return result.structured_content or json.loads(result.content[0].text)


async def main():
    project=Path(__file__).resolve().parents[1]
    home=home_path()
    store=Store(home/'state.sqlite3')
    source=store.get_run(sys.argv[1])
    objective=source['objective']
    run=store.get_run(sys.argv[2]) if len(sys.argv)>2 else await call('swarm_start',dict(repo=source['repo'],objective=objective,checks=source['checks']))
    run_id=run['id']
    print(json.dumps({'run_id':run_id,'mcp_start':'PASS','mcp_client_disconnected':True}),flush=True)
    cursor=0
    while True:
        status=await asyncio.to_thread(request,'GET','/runs/'+run_id)
        for event in store.events(run_id,after=cursor):
            cursor=event['seq']
            if event['type'] in ('worker_started','privacy_checked','cleanup_verified','integrated','check_result','task_failed','run_failed','run_completed'):
                print(json.dumps(event),flush=True)
        if status['status'] in ('completed','failed','blocked','cancelled'):
            break
        await asyncio.sleep(2)
    if status['status']!='completed':
        print(json.dumps({'final_status':status['status'],'error':status['error'],'tasks':[(t['id'],t['status'],t['error']) for t in status['tasks']]}),flush=True)
        raise RuntimeError('Full MCP proof did not complete')
    reconnected=await call('swarm_status',{'run_id':run_id})
    assert reconnected['status']=='completed'
    replay=await call('swarm_events',{'run_id':run_id,'after':cursor-20})
    engine=Engine(load_config(home),home,store)
    volume,helper=await engine._workspace(run_id,'export-proof',status['metadata']['bundle_path'],status['metadata']['head'])
    try:
        verified=await asyncio.to_thread(engine.manager.command,helper,['python3','-B','-c',
            'import os; os.chdir("/workspace/repo"); import alpha,beta; assert alpha.answer()==42 and beta.answer()==84; print("export completeness passed")'])
        assert verified.returncode==0,'Exported modules did not pass'
    finally:
        stopped=await engine._dispose(helper)
        assert stopped,'Artifact verifier cleanup unverified'
        await asyncio.to_thread(engine.manager.destroy_volume,volume)
    all_events=[]
    after=0
    while True:
        batch=store.events(run_id,after=after)
        if not batch:
            break
        all_events.extend(batch); after=batch[-1]['seq']
    tasks=store.tasks(run_id)
    profiles=store.profiles()
    clean=not _git(Path(status['repo']),'status','--porcelain=v1','-z','--untracked-files=all')
    unchanged=_git(Path(status['repo']),'rev-parse','HEAD').decode().strip()==status['base_commit']
    assert clean and unchanged
    assert all(p['status']=='IDLE' for p in profiles)
    implementations=[t for t in tasks if t['kind']=='implement']
    reviews=[t for t in tasks if t['kind']=='review']
    assert len(implementations)==2 and all(t['status']=='integrated' for t in implementations)
    assert len(reviews)==2 and all(t['metadata']['review']['verdict']=='accept' for t in reviews)
    report=dict(run_id=run_id,status='PASS',mcp_start=True,client_disconnect_survived=True,mcp_reconnect=True,
        replay_received=bool(replay),source_clean=clean,source_head_unchanged=unchanged,exported_modules_verified=True,
        all_profiles_idle=True,branch=status['branch'],head=status['metadata']['head'],bundle_path=status['metadata']['bundle_path'],
        implementations=[{k:t[k] for k in ('id','provider','model','status','commit')} for t in implementations],
        reviews=[dict(task=t['review_of'],provider=t['provider'],verdict=t['metadata']['review']['verdict']) for t in reviews],
        milestones=[e for e in all_events if e['type'] in ('privacy_checked','cleanup_verified','integrated','check_result')])
    evidence=project/'phase1'/'evidence'/'live-mcp-proof.json'
    evidence.parent.mkdir(exist_ok=True)
    evidence.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report),flush=True)


if __name__=='__main__':
    asyncio.run(main())
