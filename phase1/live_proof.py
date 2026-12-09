"""Disposable input only. No desktop profiles or original repository changes."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import uuid

from swarmbridge.config import home_path, phase0_config, private_directory, atomic_json
from swarmbridge.engine import Engine
from swarmbridge.repos import git_env
from swarmbridge.store import Store


async def main():
    project = Path(__file__).resolve().parents[1]
    home = private_directory(project / '.runtime' / 'service')
    config_path = home / 'settings.json'
    if not config_path.exists():
        atomic_json(config_path, phase0_config(home, project, 'swarmbridge-worker:local'))
    config = json.loads(config_path.read_text())
    config['job_timeout'] = 600
    repo = project / '.runtime' / ('proof-input-' + uuid.uuid4().hex[:8])
    repo.mkdir()
    (repo / 'README.md').write_text('Swarmbridge disposable integration fixture.\n')
    (repo / 'AGENTS.md').write_text('Only change requested files. Never inspect credentials. Keep telemetry disabled. No downloads needed.\n')
    (repo / 'verify.py').write_text('import importlib.util, pathlib\nfor name, expected in [("alpha", 42), ("beta", 84)]:\n p=pathlib.Path(name+".py")\n if not p.exists(): continue\n spec=importlib.util.spec_from_file_location(name,p); m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m); assert m.answer()==expected\nprint("existing module checks passed")\n')
    def git(*args):
        subprocess.run(['git','-c','core.hooksPath=NUL','-c','user.name=Proof','-c','user.email=proof@localhost','-c','commit.gpgsign=false','-C',str(repo),*args], env=git_env(), check=True, capture_output=True)
    git('init'); git('add','.'); git('commit','-m','Disposable proof input')
    store = Store(home / 'state.sqlite3')
    engine = Engine(config, home, store)
    await engine.recover()
    objective = ('Create two independent tiny modules in parallel. Submit exactly two tasks with no dependencies: '
        'alpha uses codex, allowed paths ["alpha.py"], create answer() returning integer 42; '
        'beta uses gemini, allowed paths ["beta.py"], create answer() returning integer 84. '
        'No other files should change. Both tasks must run the configured verify.py check. '
        'Wait for independent cross-provider reviews and host integration before finishing.')
    run = await engine.start(str(repo), objective, [['python3','-B','verify.py']])
    print(json.dumps({'run_id':run['id'], 'repo':str(repo)}), flush=True)
    cursor = 0
    while not engine.jobs[run['id']].done():
        for event in store.events(run['id'], after=cursor):
            cursor = event['seq']
            if event['type'] not in ('message_delta', 'coordinator_response', 'tool_progress') and (event['type'] != 'coordinator_call' or event['payload']['name'] in ('swarm_submit_plan','swarm_finish')):
                print(json.dumps(event), flush=True)
        await asyncio.sleep(1)
    await engine.jobs[run['id']]
    final = store.get_run(run['id'])
    if final['status'] == 'completed':
        volume, helper = await engine._workspace(run['id'], 'artifact-proof', final['metadata']['bundle_path'], final['metadata']['head'])
        try:
            result = await asyncio.to_thread(engine.manager.command, helper, ['python3','-B','-c',
                'import os; os.chdir("/workspace/repo"); import alpha,beta; assert alpha.answer()==42 and beta.answer()==84; print("both exported modules verified")'])
            if result.returncode:
                raise RuntimeError('Final artifact completeness check failed')
            print(json.dumps({'artifact_completeness':'PASS','head':final['metadata']['head']}),flush=True)
        finally:
            if await engine._dispose(helper):
                await asyncio.to_thread(engine.manager.destroy_volume, volume)
    print(json.dumps({'final':final,'tasks':store.tasks(run['id'])}), flush=True)
    sys.exit(0 if final['status']=='completed' else 1)


if __name__ == '__main__':
    asyncio.run(main())
