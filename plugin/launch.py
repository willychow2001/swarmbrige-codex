"""Launch the preinstalled isolated Python MCP server; never install packages."""
import os
import json
import subprocess
from pathlib import Path
import sys

from setup import data_path


def main():
    root = Path(__file__).resolve().parent
    data = data_path()
    settings = {}
    for config_file in (data/'settings.json',root/'local-config.json'):
        if config_file.is_file():
            value = json.loads(config_file.read_text(encoding='utf-8'))
            if not isinstance(value,dict) or set(value)-{'service_home','python'}:
                raise ValueError('Invalid local plugin configuration')
            settings.update(value)
    service_home = os.environ.get('SWARMBRIDGE_HOME') or settings.get('service_home')
    if not isinstance(service_home,str) or not Path(service_home).is_absolute():
        print('Set SWARMBRIDGE_HOME to the configured absolute service directory, or run setup.py --service-home PATH.',file=sys.stderr)
        return 1
    override = os.environ.get('SWARMBRIDGE_PYTHON') or settings.get('python')
    python = Path(override) if override else data/'venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    if not python.is_absolute() or not (python.parent.parent/'pyvenv.cfg').is_file():
        print('SWARMBRIDGE_PYTHON must select an existing isolated virtual environment.',file=sys.stderr)
        return 1
    if not python.is_file() or not (root/'server'/'pyproject.toml').is_file():
        print('Swarmbridge requires explicit setup: run Python 3.11+ on setup.py in this plugin directory. No packages were installed.',file=sys.stderr)
        return 1
    env = dict(os.environ)
    env['SWARMBRIDGE_HOME'] = service_home
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONUNBUFFERED'] = '1'
    env.pop('PYTHONPATH',None)
    env.pop('PYTHONHOME',None)
    argv = [str(python),'-I','-m','swarmbridge.mcp_server']
    if os.name=='nt':
        # CRT exec does not reliably preserve inherited MCP pipe handles on Windows.
        return subprocess.call(argv,env=env,stdin=sys.stdin,stdout=sys.stdout,
            stderr=sys.stderr,creationflags=subprocess.CREATE_NO_WINDOW)
    os.execve(str(python),argv,env)
    return 1


if __name__=='__main__':
    raise SystemExit(main())
