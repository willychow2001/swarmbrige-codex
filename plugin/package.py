"""Build a deterministic, self-contained plugin using explicit source allowlists."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import zipfile

ROOT_FILES = ('plugin.json', 'mcp.json', '.mcp.json', '.codex-plugin/plugin.json',
              'launch.py', 'setup.py', 'onboard.py', 'package.py', 'README.md', 'LICENSE',
              'skills/swarmbridge/SKILL.md', 'skills/swarmbridge/agents/openai.yaml')
BASE_HELPERS = ('probe.py', 'live_codex.py', 'live_agy.py', 'refresh_codex.py',
                'profile_lease.py', 'test_profile_lease.py', 'observe_gemini_renewal.py',
                'dynamic_tool_probe.py', 'supervisor_outcome.py',
                'test_supervisor_outcome.py', 'egress_matrix.py', 'read_codex_capacity.py')
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


class PackageError(RuntimeError):
    pass


def contained(path, boundary):
    path, boundary = Path(path).absolute(), Path(boundary).absolute()
    if not path.resolve().is_relative_to(boundary.resolve()):
        raise PackageError('Package path escaped its declared boundary')
    for part in (path, *path.parents):
        if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
            raise PackageError('Links are not permitted in package inputs or outputs')
        if part == boundary:
            break
    return path


def source_bytes(path, boundary):
    path = contained(path, boundary)
    if not path.is_file():
        raise PackageError('Missing required package input: ' + path.name)
    # Every allowlisted input is text. Normalize checkout line endings before
    # hashing/copying so Windows and Linux create identical source archives.
    return path.read_bytes().replace(b'\r\n', b'\n')


def write_generated(root, name, content):
    path = contained(root / name, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def copy_sources(dockerfile):
    """Recognize only static local COPY inputs, never broad directory copies."""
    values = []
    for line in dockerfile.splitlines():
        if not re.match(r'^\s*COPY\s', line, re.IGNORECASE):
            continue
        command = re.sub(r'^\s*COPY\s+', '', line, flags=re.IGNORECASE)
        if command.rstrip().endswith('\\'):
            raise PackageError('Multiline COPY requires an explicit packaging update')
        try:
            tokens = json.loads(command) if command.lstrip().startswith('[') else shlex.split(command)
        except (ValueError, TypeError):
            raise PackageError('Unsupported Docker COPY syntax') from None
        if not isinstance(tokens, list) or len(tokens) < 2 or not all(isinstance(t, str) for t in tokens):
            raise PackageError('Unsupported Docker COPY syntax')
        for token in tokens[:-1]:
            parsed = PurePosixPath(token)
            if (not token or parsed.is_absolute() or '..' in parsed.parts
                    or any(char in token for char in '*?$\\') or token.startswith('--')):
                raise PackageError('Docker COPY must use explicit local file inputs')
            values.append(token)
    return values


def runtime_files(project, root):
    """Package runtime source inputs without Docker or provider calls."""
    phase0 = project / 'phase0'
    dockerfile = source_bytes(phase0 / 'Dockerfile', phase0).decode('utf-8')
    manifests = sorted((phase0 / 'vendor').glob('agy*.json'))
    allowed = {'squid.conf', *BASE_HELPERS, *('vendor/' + path.name for path in manifests)}
    referenced = copy_sources(dockerfile)
    if not referenced or any(name not in allowed for name in referenced):
        raise PackageError('Base image COPY input is outside the runtime allowlist')
    inputs = {'Dockerfile': dockerfile.encode('utf-8')}
    for name in sorted(set(referenced) | {'squid.conf'} | {'vendor/' + path.name for path in manifests}):
        inputs[name] = source_bytes(phase0 / name, phase0)
    files = {}
    for name, content in inputs.items():
        packaged = 'runtime/base/' + name
        files[packaged] = write_generated(root, packaged, content)
    ignores = ['*', '!Dockerfile', '!vendor/'] + ['!' + name for name in sorted(inputs) if name != 'Dockerfile']
    name = 'runtime/base/.dockerignore'
    files[name] = write_generated(root, name, ('\n'.join(ignores) + '\n').encode())
    compose = source_bytes(phase0 / 'compose.yaml', phase0).decode('utf-8')
    compose, count = re.subn(r'(?m)^(\s*)build:\s*\.\s*$', r'\1build: ./base', compose)
    if count != 1:
        raise PackageError('Expected exactly one Phase 0 base build context')
    name = 'runtime/compose.yaml'
    files[name] = write_generated(root, name, compose.encode('utf-8'))
    worker = source_bytes(project / 'phase1' / 'Dockerfile', project).decode('utf-8')
    worker, count = re.subn(r'(?m)^COPY src/swarmbridge/worker\.py ',
                          'COPY server/src/swarmbridge/worker.py ', worker)
    if count != 1:
        raise PackageError('Expected exactly one worker source COPY')
    name = 'runtime/worker.Dockerfile'
    files[name] = write_generated(root, name, worker.encode('utf-8'))
    name = 'runtime/worker.Dockerfile.dockerignore'
    ignore = ('*\n!server/\n!server/src/\n!server/src/swarmbridge/\n'
              '!server/src/swarmbridge/worker.py\n!runtime/\n!runtime/worker.Dockerfile\n')
    files[name] = write_generated(root, name, ignore.encode())
    return files


def build_package(project, output, sha256=None, local_service_home=None, local_python=None):
    project, output = Path(project).resolve(), Path(output).resolve()
    root = project / 'plugin'
    if output.is_relative_to(root):
        raise PackageError('Archive must be outside plugin directory')
    if (root / 'local-config.json').exists() or (root / 'local-config.json').is_symlink():
        raise PackageError('Remove machine-local local-config.json from plugin root before release')
    files = {name: contained(root / name, root) for name in ROOT_FILES}
    for path in files.values():
        source_bytes(path, root)
    for name in ('plugin.json', 'mcp.json', '.mcp.json', '.codex-plugin/plugin.json'):
        json.loads(files[name].read_text(encoding='utf-8'))
    source = contained(project / 'src' / 'swarmbridge', project)
    paths = sorted(source.glob('*.py'))
    if not paths:
        raise PackageError('Python package source is missing')
    for path in paths:
        name = 'server/src/swarmbridge/' + path.name
        files[name] = write_generated(root, name, source_bytes(path, source))
    name = 'server/pyproject.toml'
    files[name] = write_generated(root, name, source_bytes(project / 'pyproject.toml', project))
    files.update(runtime_files(project, root))
    # Delete only stale generated files named by our previous explicit manifest.
    checksum = contained(root / 'SOURCE-SHA256.json', root)
    if checksum.is_file():
        previous = json.loads(checksum.read_text(encoding='utf-8'))
        for name in previous:
            parsed = PurePosixPath(name)
            if parsed.is_absolute() or '..' in parsed.parts or '\\' in name or str(parsed) != name:
                raise PackageError('Unsafe previous generated-file manifest')
            if name not in files and (name.startswith('server/') or name.startswith('runtime/')):
                path = contained(root / name, root)
                if path.is_file():
                    path.unlink()
    # Freeze all allowlisted bytes once: concurrent source edits cannot desynchronize
    # the archive from its own checksum manifest or the optional local copy.
    contents = {name: source_bytes(path, root) for name, path in sorted(files.items())}
    digests = {name: hashlib.sha256(content).hexdigest() for name, content in contents.items()}
    contents[checksum.name] = (json.dumps(digests, indent=2, sort_keys=True) + '\n').encode('utf-8')
    files[checksum.name] = write_generated(root, checksum.name, contents[checksum.name])
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, content in sorted(contents.items()):
            info = zipfile.ZipInfo(name, date_time=ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    with zipfile.ZipFile(output) as archive:
        if set(archive.namelist()) != set(files) or archive.testzip():
            raise PackageError('Archive verification failed')
        for name, expected in digests.items():
            if hashlib.sha256(archive.read(name)).hexdigest() != expected:
                raise PackageError('Archived source checksum verification failed')
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    if sha256:
        checksum_output = Path(sha256).resolve()
        if checksum_output.is_relative_to(root) or checksum_output == output:
            raise PackageError('Release checksum must be outside plugin directory and differ from archive')
        checksum_output.parent.mkdir(parents=True, exist_ok=True)
        checksum_output.write_bytes((digest + '  ' + output.name + '\n').encode('utf-8'))
    marketplace = None
    # Local copies are opt-in; ordinary release builds preserve existing local installations.
    if local_service_home is not None or local_python is not None:
        local_config = {}
        if local_service_home is not None:
            local_config['service_home'] = str(Path(local_service_home).resolve())
        if local_python is not None:
            interpreter = Path(local_python).resolve()
            if not interpreter.is_file() or not (interpreter.parent.parent / 'pyvenv.cfg').is_file():
                raise PackageError('--local-python requires an existing isolated environment')
            local_config['python'] = str(interpreter)
        marketplace = root / 'local-marketplace'
        for name, content in contents.items():
            write_generated(root, 'local-marketplace/plugins/swarmbridge/' + name, content)
        write_generated(root, 'local-marketplace/plugins/swarmbridge/local-config.json',
                        (json.dumps(local_config, indent=2) + '\n').encode())
        catalog = {'name': 'swarmbridge-local', 'interface': {'displayName': 'Swarmbridge Local'},
            'plugins': [{'name': 'swarmbridge', 'source': {'source': 'local', 'path': './plugins/swarmbridge'},
                         'policy': {'installation': 'AVAILABLE', 'authentication': 'ON_INSTALL'},
                         'category': 'Productivity'}]}
        write_generated(root, 'local-marketplace/.agents/plugins/marketplace.json',
                        (json.dumps(catalog, indent=2) + '\n').encode())
    return {'archive': str(output), 'files': len(files),
            'marketplace': str(marketplace) if marketplace else None, 'sha256': digest}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path, help='ZIP outside plugin directory')
    parser.add_argument('--sha256', type=Path, help='Optional external release checksum file')
    parser.add_argument('--local-service-home', type=Path, help='Opt-in machine-local marketplace copy only')
    parser.add_argument('--local-python', type=Path, help='Opt-in isolated interpreter for local copy only')
    args = parser.parse_args()
    try:
        result = build_package(Path(__file__).resolve().parent.parent, args.output, args.sha256,
                               args.local_service_home, args.local_python)
    except (PackageError, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result))


if __name__ == '__main__':
    main()
