"""Explicit portable setup; never invoked by MCP launch. Python 3.11+ required."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv


def data_path():
    if os.environ.get('SWARMBRIDGE_PLUGIN_DATA'):
        return Path(os.environ['SWARMBRIDGE_PLUGIN_DATA']).resolve()
    parent = (Path(os.environ.get('LOCALAPPDATA', Path.home())) if os.name == 'nt' else
              Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local' / 'share')))
    return parent / 'swarmbridge' / 'plugin'


def bundled_config(root):
    path = Path(root) / 'server' / 'src' / 'swarmbridge' / 'config.py'
    spec = importlib.util.spec_from_file_location('_swarmbridge_setup_config', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_json(path, value, *, overwrite=True):
    """Publish a private complete file; no-overwrite also closes create races."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.new', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(value, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        if overwrite:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def plugin_settings(data):
    path = Path(data) / 'settings.json'
    if not path.is_file():
        return {}
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or set(value) - {'service_home', 'python'}:
        raise ValueError('Invalid plugin settings')
    return value


def runtime_commands(root):
    root = Path(root).resolve()
    compose = ['docker', 'compose', '-p', 'swarm-phase0', '-f', str(root / 'runtime' / 'compose.yaml'),
               '--profile', 'gemini', '--profile', 'coordinator', '--profile', 'verify']
    return [
        ['docker', 'build', '-t', 'swarm-phase0:local', str(root / 'runtime' / 'base')],
        ['docker', 'build', '-f', str(root / 'runtime' / 'worker.Dockerfile'),
         '-t', 'swarmbridge-worker:local', str(root)],
        compose + ['up', '-d', '--no-deps', 'proxy', 'gemini-proxy', 'coordinator-proxy', 'verifier-proxy'],
        compose + ['create', '--no-recreate', '--no-deps', 'worker', 'gemini', 'coordinator'],
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--offline', action='store_true', help='Use only cached/wheelhouse Python packages')
    parser.add_argument('--wheelhouse', type=Path)
    parser.add_argument('--service-home', type=Path, help='Override stable per-user service home')
    parser.add_argument('--python', type=Path, help='Reuse an already installed isolated environment; skip pip')
    parser.add_argument('--configure-only', action='store_true', help='Skip venv/pip; configure paths/runtime only')
    parser.add_argument('--configure', action='store_true', help='Create initial service settings; preserve existing settings')
    parser.add_argument('--allowed-root', type=Path, help='Required with --configure: repository parent directory')
    parser.add_argument('--runtime', action='store_true', help='Build images, start four proxies, create stopped bootstrap containers')
    parser.add_argument('--plan', action='store_true', help='Print planned actions without writes, installs, or Docker calls')
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.error('Python 3.11 or newer is required')
    root = Path(__file__).resolve().parent
    source = root / 'server'
    if not (source / 'pyproject.toml').is_file():
        parser.error('Bundled source missing; maintainer must run package.py first')
    if args.configure and (args.allowed_root is None or not args.allowed_root.is_dir()):
        parser.error('--configure requires --allowed-root pointing to an existing repository parent directory')
    if args.allowed_root and not args.configure:
        parser.error('--allowed-root requires --configure')
    if args.runtime and any(not p.is_file() for p in
                            (root / 'runtime' / 'compose.yaml', root / 'runtime' / 'base' / 'Dockerfile',
                             root / 'runtime' / 'worker.Dockerfile')):
        parser.error('Portable runtime missing; maintainer must run package.py first')
    data = data_path()
    settings = plugin_settings(data)
    home = Path(args.service_home or os.environ.get('SWARMBRIDGE_HOME') or
                settings.get('service_home') or data / 'service').resolve()
    destination = data / 'venv'
    python = (args.python.resolve() if args.python else
              destination / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
    if args.python and (not python.is_file() or not (python.parent.parent / 'pyvenv.cfg').is_file()):
        parser.error('--python must point into an existing isolated virtual environment')
    pip = [str(python), '-I', '-m', 'pip', '--isolated', 'install', '--no-input',
           '--disable-pip-version-check', str(source)]
    if args.offline:
        pip.append('--no-index')
    if args.wheelhouse:
        pip += ['--find-links', str(args.wheelhouse.resolve())]
    actions = [] if args.configure_only or args.python else [pip]
    if args.runtime:
        actions += runtime_commands(root)
    if args.plan:
        print(json.dumps(dict(service_home=str(home), configure=args.configure,
                              preserve_existing_service_settings=True, commands=actions), indent=2))
        return 0
    helpers = bundled_config(root)
    helpers.private_directory(data)
    helpers.private_directory(home)
    if args.configure:
        config = helpers.phase0_config(home, args.allowed_root.resolve(), 'swarmbridge-worker:local')
        try:
            write_json(home / 'settings.json', config, overwrite=False)
            print('Created service settings: ' + str(home / 'settings.json'))
        except FileExistsError:
            print('Preserved existing service settings: ' + str(home / 'settings.json'))
    if not args.configure_only and not args.python:
        if destination.exists() and not (destination / 'pyvenv.cfg').is_file():
            raise RuntimeError('Refusing to reuse a non-venv directory: ' + str(destination))
        if not destination.exists():
            venv.EnvBuilder(with_pip=True, system_site_packages=False).create(destination)
        subprocess.run(pip, check=True)
    settings.update(service_home=str(home))
    if args.python or not args.configure_only:
        settings['python'] = str(python)
    write_json(data / 'settings.json', settings)
    if args.runtime:
        result = subprocess.run(['docker', 'info', '--format', '{{.OSType}}'],
                                capture_output=True, text=True, check=True)
        if result.stdout.strip() != 'linux':
            raise RuntimeError('Docker Desktop must use Linux containers')
        for command in runtime_commands(root):
            subprocess.run(command, check=True)
    print('Plugin setup complete; service home: ' + str(home))
    if args.runtime:
        print('Images/proxies prepared. Bootstrap containers are stopped; fresh account onboarding is still required.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
