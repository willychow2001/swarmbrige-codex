"""Verify a completed alpha/beta smoke bundle in a credential-free container."""
import hashlib
from datetime import datetime
import json
from pathlib import Path
import sys

from swarmbridge.config import home_path, load_config
from swarmbridge import repos
from swarmbridge.sandbox import SandboxManager
from swarmbridge.store import Store


def main():
    home=home_path()
    config=load_config(home)
    store=Store(home/'state.sqlite3')
    run=store.get_run(sys.argv[1])
    if not run or run['status']!='completed':
        raise RuntimeError('A completed run is required')
    bundle=Path(run['metadata']['bundle_path'])
    manager=SandboxManager(home,config['image'])
    volume=manager.create_volume(run['id'],'smoke-export-check')
    handle=None
    try:
        handle=manager.start_helper(volume,run['id'],'smoke-export-check')
        repos.prepare_workspace(manager,handle,bundle,run['metadata']['head'])
        code=('import os,pathlib,json; os.chdir("/workspace/repo"); '
              'assert pathlib.Path("alpha.py").is_file() and pathlib.Path("beta.py").is_file(); '
              'import alpha,beta; a,b=alpha.answer(),beta.answer(); '
              'assert type(a) is int and a==42; assert type(b) is int and b==84; '
              'print(json.dumps({"alpha.py":a,"beta.py":b}))')
        result=manager.command(handle,['python3','-B','-c',code])
        if result.returncode:
            raise RuntimeError('Exported module existence/type/value verification failed')
        values=json.loads(result.stdout)
        # Run the requested test from its repository working directory.
        result=manager.command(handle,['python3','-B','-c','import os,subprocess; os.chdir("/workspace/repo"); raise SystemExit(subprocess.call(["python3","-B","verify.py"]))'])
        if result.returncode:
            raise RuntimeError('Exported verify.py check failed')
        changed=manager.command(handle,repos._cg('diff','--name-only',run['base_commit'],run['metadata']['head']))
        if changed.returncode or set(changed.stdout.decode().splitlines())!={'alpha.py','beta.py'}:
            raise RuntimeError('Unexpected final changed files')
    finally:
        stopped=manager.stop(handle) if handle else True
        if not stopped:
            raise RuntimeError('Verification container cleanup unverified')
        if handle:
            manager.remove(handle)
        manager.destroy_volume(volume)
    source=Path(run['repo'])
    assert not repos._git(source,'status','--porcelain=v1','-z','--untracked-files=all')
    assert repos._git(source,'rev-parse','HEAD').decode().strip()==run['base_commit']
    tasks=store.tasks(run['id'])
    reviews=[t for t in tasks if t['kind']=='review']
    assert len(reviews)==2 and all(t['status']=='completed' and t['metadata']['review']['verdict']=='accept' for t in reviews)
    assert all(p['status']=='IDLE' for p in store.profiles())
    events=[]
    cursor=0
    while True:
        batch=store.events(run['id'],after=cursor)
        if not batch:
            break
        events.extend(batch)
        cursor=batch[-1]['seq']
    starts={e['task_id']:datetime.fromisoformat(e['created_at']) for e in events if e['type']=='worker_started' and e['task_id'] in ('alpha','beta')}
    ends={e['task_id']:datetime.fromisoformat(e['created_at']) for e in events if e['type']=='cleanup_verified' and e['task_id'] in ('alpha','beta') and e['payload']['verified']}
    overlap=(min(ends.values())-max(starts.values())).total_seconds()
    assert len(starts)==2 and len(ends)==2 and overlap>0
    checks=[e['payload'] for e in events if e['type']=='check_result']
    assert len(checks)>=3 and all(c['exit_code']==0 for c in checks)
    report=dict(run_id=run['id'],status='PASS',branch=run['branch'],head=run['metadata']['head'],
        bundle_path=str(bundle),bundle_sha256=hashlib.sha256(bundle.read_bytes()).hexdigest(),
        exported_values=values,verify_py_exit_code=0,only_requested_files_changed=True,
        source_head_unchanged=True,source_clean=True,verification_container_stopped=True,all_profiles_idle=True,
        worker_lifecycle_overlap_seconds=round(overlap,3),overlap_scope='Worker container lifetimes, not exact upstream inference timing',
        mandatory_checks_passed=len(checks),
        reviews=[{'task':t['review_of'],'provider':t['provider'],'verdict':t['metadata']['review']['verdict']} for t in reviews])
    output=Path(__file__).resolve().parent/'evidence'/('swarm-smoke-'+run['id']+'.json')
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(dict(report,evidence=str(output)),indent=2))


if __name__=='__main__':
    main()
