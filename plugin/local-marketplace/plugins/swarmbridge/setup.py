"""Explicit local setup. Creates one isolated venv; pip may access the network."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import venv


def data_path():
    # Stable across explicit setup and Codex installation, whose PLUGIN_DATA differs.
    if os.environ.get('SWARMBRIDGE_PLUGIN_DATA'):
        return Path(os.environ['SWARMBRIDGE_PLUGIN_DATA']).resolve()
    parent = (Path(os.environ.get('LOCALAPPDATA',Path.home())) if os.name=='nt' else
              Path(os.environ.get('XDG_DATA_HOME',Path.home()/'.local'/'share')))
    return parent/'swarmbridge'/'plugin'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline',action='store_true',help='Disable package indexes; use cached packages or --wheelhouse')
    parser.add_argument('--wheelhouse',type=Path)
    parser.add_argument('--service-home',type=Path,help='Configured daemon home shared with CLI')
    parser.add_argument('--python',type=Path,help='Reuse an existing isolated environment with Swarmbridge installed')
    parser.add_argument('--configure-only',action='store_true',help='Write paths only; do not create a venv or run pip')
    args = parser.parse_args()
    if sys.version_info < (3,11):
        parser.error('Python 3.11 or newer is required')
    source = Path(__file__).resolve().parent/'server'
    if not (source/'pyproject.toml').is_file():
        parser.error('Bundled source missing. Maintainer must run package.py first.')
    settings = {}
    if args.service_home:
        settings['service_home'] = str(args.service_home.resolve())
    if args.python:
        interpreter = args.python.resolve()
        if not interpreter.is_file() or not (interpreter.parent.parent/'pyvenv.cfg').is_file():
            parser.error('--python must point into an isolated virtual environment')
        settings['python'] = str(interpreter)
    if settings:
        data_path().mkdir(parents=True,exist_ok=True)
        config_file = data_path()/'settings.json'
        if config_file.is_file():
            previous = json.loads(config_file.read_text(encoding='utf-8'))
            previous.update(settings)
            settings = previous
        fd = os.open(config_file.with_suffix('.new'),os.O_CREAT|os.O_TRUNC|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as stream:
            json.dump(settings,stream,indent=2)
        os.replace(config_file.with_suffix('.new'),config_file)
    if args.configure_only:
        print('Plugin paths configured; no packages installed.')
        return
    destination = data_path()/'venv'
    if not destination.exists():
        venv.EnvBuilder(with_pip=True,system_site_packages=False).create(destination)
    python = destination/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
    argv = [str(python),'-I','-m','pip','--isolated','install','--no-input',
            '--disable-pip-version-check',str(source)]
    if args.offline:
        argv.append('--no-index')
    if args.wheelhouse:
        argv += ['--find-links',str(args.wheelhouse.resolve())]
    subprocess.run(argv,check=True)
    print('Isolated plugin environment ready: '+str(destination))
    print('Set SWARMBRIDGE_HOME to the same absolute service directory used during configure-phase0.')


if __name__=='__main__':
    main()
