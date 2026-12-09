"""Rerun just one independent review against a preserved disposable candidate."""
import argparse
import asyncio
import json
from pathlib import Path
import uuid

from swarmbridge.config import home_path, load_config
from swarmbridge.engine import Engine
from swarmbridge.store import Store


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_run')
    parser.add_argument('source_task')
    args=parser.parse_args()
    home=home_path()
    store=Store(home/'state.sqlite3')
    config=load_config(home)
    config['job_timeout']=300
    source=store.get_task(args.source_run,args.source_task)
    run=store.create_run(uuid.uuid4().hex[:16],dict(objective='Targeted independent review regression',status='running',checks=[['python3','-B','verify.py']]))
    profile=next(p for p in config['profiles'] if p['role']=='worker' and p['provider']!=source['provider'])
    task=store.create_task(run['id'],dict(id='review-probe',kind='review',provider=profile['provider'],objective='Read the diff from '+source['base_commit']+' to '+source['commit']+'. Independently verify alpha.py defines answer() returning integer 42, only alpha.py changed, and python3 -B verify.py passes. Do not modify files or commits. Return the required structured review.',paths=['alpha.py']))
    engine=Engine(config,home,store)
    try:
        result=await engine._native(run['id'],task,profile,source['artifact'],source['commit'])
        store.update_task(run['id'],task['id'],status='completed',metadata={'review':result['review']})
        store.update_run(run['id'],status='completed')
        print(json.dumps({'run_id':run['id'],'review':result['review']}))
    except BaseException as exc:
        store.update_run(run['id'],status='failed',error=str(exc))
        print(json.dumps({'run_id':run['id'],'error':str(exc),'events':store.events(run['id'])}))
        raise


if __name__=='__main__':
    asyncio.run(main())
