"""Install an extracted release into fresh private test data; no native logins."""
import argparse
import asyncio
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from check_release import verify


async def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',required=True,type=Path)
    args=parser.parse_args()
    archive=args.archive.resolve()
    inspection=verify(archive)
    project=Path(__file__).resolve().parents[1]
    work=(project/'.release-work').resolve()
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='portable-',dir=work) as directory:
        root=Path(directory).resolve()
        assert root.is_relative_to(work)
        extracted=root/'plugin'
        with zipfile.ZipFile(archive) as package:
            package.extractall(extracted)  # All paths were verified above.
        data=root/'private-data'
        allowed=root/'repositories'
        allowed.mkdir()
        env={k:v for k,v in os.environ.items() if not k.startswith(('CODEX_','OPENAI_','GEMINI_','OTEL_'))
             and k not in {'SWARMBRIDGE_HOME','SWARMBRIDGE_PYTHON','PYTHONPATH','PYTHONHOME','GOOGLE_API_KEY','GH_TOKEN','GITHUB_TOKEN'}}
        env['SWARMBRIDGE_PLUGIN_DATA']=str(data)
        setup=[sys.executable,str(extracted/'setup.py'),'--configure','--allowed-root',str(allowed)]
        installed=subprocess.run(setup,env=env,capture_output=True,text=True,timeout=240)
        if installed.returncode:
            print(installed.stdout[-5000:],file=sys.stderr)
            print(installed.stderr[-5000:],file=sys.stderr)
            raise RuntimeError('Fresh extracted package setup failed')
        python=data/'venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
        result=subprocess.run([str(python),'-I','-c',
            'import swarmbridge,importlib.metadata,json; print(json.dumps({"version":importlib.metadata.version("swarmbridge"),"module":swarmbridge.__file__}))'],
            env=env,capture_output=True,text=True,check=True,timeout=20)
        identity=json.loads(result.stdout)
        assert identity['version']==inspection['version'] and Path(identity['module']).resolve().is_relative_to(data/'venv')
        settings=json.loads((data/'settings.json').read_text())
        assert Path(settings['service_home'])==data/'service'
        service=json.loads((data/'service'/'settings.json').read_text())
        assert service['allowed_repo_roots']==[str(allowed)]
        runtime=subprocess.run([sys.executable,str(extracted/'setup.py'),'--runtime','--plan'],
            env=env,capture_output=True,text=True,check=True,timeout=20)
        assert len(json.loads(runtime.stdout)['commands'])>=4
        for profile in ('codex-coordinator','codex-worker','gemini-worker'):
            plan=subprocess.run([sys.executable,str(extracted/'onboard.py'),profile,'--plan'],
                env=env,capture_output=True,text=True,check=True,timeout=20)
            assert json.loads(plan.stdout)['profile']==profile
        params=StdioServerParameters(command=sys.executable,args=[str(extracted/'launch.py')],env=env,cwd=str(extracted))
        async with stdio_client(params) as (read,write):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools=await session.list_tools()
                names=sorted(t.name for t in tools.tools)
                assert names==['swarm_control','swarm_events','swarm_start','swarm_status']
        assert not (data/'service'/'service.json').exists(),'Tool discovery unexpectedly launched daemon'
        assert not list(data.rglob('auth.json')),'A test unexpectedly created auth credentials'
        report=dict(status='PASS',version=identity['version'],fresh_venv_install=True,package_module_isolated=True,
            private_service_config=True,onboarding_plan_profiles=3,portable_runtime_plan=True,
            actual_extracted_launcher_tools=names,daemon_not_started=True,native_logins_not_performed=True,
            archive_sha256=inspection['sha256'])
        (work/'fresh-install-result.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report))


if __name__=='__main__':
    asyncio.run(main())
