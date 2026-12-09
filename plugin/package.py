"""Build an allowlisted source plugin; never traverse runtime or credential trees."""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile


ROOT_FILES = ('plugin.json','mcp.json','.mcp.json','.codex-plugin/plugin.json',
              'launch.py','setup.py','package.py','README.md',
              'skills/swarmbridge/SKILL.md','skills/swarmbridge/agents/openai.yaml')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path,help='ZIP outside plugin directory')
    parser.add_argument('--local-service-home',type=Path,help='Nonsecret service path for local marketplace only')
    parser.add_argument('--local-python',type=Path,help='Isolated installed interpreter for local marketplace only')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    project = root.parent
    output = args.output.resolve()
    if output.is_relative_to(root):
        parser.error('Archive must be outside plugin directory')
    source = project/'src'/'swarmbridge'
    if source.is_symlink() or not source.resolve().is_relative_to(project.resolve()):
        parser.error('Source must remain inside the project')
    paths = sorted(source.glob('*.py'))
    if not paths or any(path.is_symlink() for path in paths):
        parser.error('Expected regular local Python source files')
    files = {name:root/name for name in ROOT_FILES}
    if any(path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root)
           for path in files.values()):
        parser.error('Expected regular plugin files inside package root')
    for name in ('plugin.json','mcp.json','.mcp.json','.codex-plugin/plugin.json'):
        json.loads(files[name].read_text(encoding='utf-8'))
    # Snapshot only the explicit package source and build metadata; no recursive copy.
    bundled = root/'server'
    target_source = bundled/'src'/'swarmbridge'
    for target_directory in (bundled,bundled/'src',target_source):
        if target_directory.is_symlink():
            parser.error('Symlink in bundle directory')
    target_source.mkdir(parents=True,exist_ok=True)
    for existing in target_source.glob('*.py'):
        if existing.name not in {path.name for path in paths}:
            existing.unlink()
    for path in paths:
        target = target_source/path.name
        if target.is_symlink():
            parser.error('Symlink in bundle target')
        target.write_bytes(path.read_bytes())
        files['server/src/swarmbridge/'+path.name] = target
    metadata = project/'pyproject.toml'
    if metadata.is_symlink():
        parser.error('Symlink build metadata')
    if (bundled/'pyproject.toml').is_symlink():
        parser.error('Symlink in bundle metadata')
    (bundled/'pyproject.toml').write_bytes(metadata.read_bytes())
    files['server/pyproject.toml'] = bundled/'pyproject.toml'
    digests = {name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in files.items()}
    checksum = root/'SOURCE-SHA256.json'
    if checksum.is_symlink():
        parser.error('Symlink checksum target')
    checksum.write_text(json.dumps(digests,indent=2)+'\n',encoding='utf-8')
    files[checksum.name] = checksum
    output.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED) as archive:
        for name,path in sorted(files.items()):
            if path.is_symlink() or not path.is_file():
                parser.error('Expected regular package file: '+name)
            archive.writestr(name,path.read_bytes())
    with zipfile.ZipFile(output) as archive:
        if set(archive.namelist()) != set(files) or archive.testzip():
            raise RuntimeError('Archive verification failed')
    marketplace = root/'local-marketplace'
    marketplace_plugin = marketplace/'plugins'/'swarmbridge'
    for name,path in files.items():
        target = marketplace_plugin/name
        for parent in (target,*target.parents):
            if parent == root:
                break
            if parent.is_symlink():
                parser.error('Symlink in local marketplace target')
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(path.read_bytes())
    catalog = marketplace/'.agents'/'plugins'/'marketplace.json'
    for parent in (catalog,*catalog.parents):
        if parent == root:
            break
        if parent.is_symlink():
            parser.error('Symlink in local marketplace catalog')
    catalog.parent.mkdir(parents=True,exist_ok=True)
    catalog.write_text(json.dumps({'name':'swarmbridge-local',
        'interface':{'displayName':'Swarmbridge Local'},'plugins':[{
            'name':'swarmbridge','source':{'source':'local','path':'./plugins/swarmbridge'},
            'policy':{'installation':'AVAILABLE','authentication':'ON_INSTALL'},
            'category':'Productivity'}]},indent=2)+'\n',encoding='utf-8')
    local_config = {}
    if args.local_service_home:
        local_config['service_home'] = str(args.local_service_home.resolve())
    if args.local_python:
        interpreter = args.local_python.resolve()
        if not interpreter.is_file() or not (interpreter.parent.parent/'pyvenv.cfg').is_file():
            parser.error('--local-python requires an existing isolated environment')
        local_config['python'] = str(interpreter)
    if local_config:
        destination = marketplace_plugin/'local-config.json'
        if destination.is_symlink():
            parser.error('Symlink local config target')
        destination.write_text(json.dumps(local_config,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'archive':str(output),'files':len(files),
        'marketplace':str(marketplace),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))


if __name__=='__main__':
    main()
