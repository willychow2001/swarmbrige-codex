"""Check the portable plugin archive without executing setup or reading credentials."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import zipfile


def verify(archive, tag=None):
    archive=Path(archive)
    with zipfile.ZipFile(archive) as bundle:
        names=bundle.namelist()
        if len(names)!=len(set(names)) or bundle.testzip():
            raise ValueError('Duplicate or corrupt ZIP entry')
        forbidden={'.runtime','.venv','__pycache__','local-marketplace','.release-work'}
        forbidden_files={'local-config.json','auth.json','credentials.json','service.json','settings.json','.env'}
        for name in names:
            path=PurePosixPath(name)
            if path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name:
                raise ValueError('Unsafe ZIP path')
            if any(p in forbidden for p in path.parts) or path.name in forbidden_files or name.endswith(('.bundle','.sqlite3','.pyc')):
                raise ValueError('Machine-specific/runtime file in ZIP: '+name)
        required={'plugin.json','mcp.json','.codex-plugin/plugin.json','.mcp.json','setup.py','onboard.py','launch.py',
                  'LICENSE','README.md','skills/swarmbridge/SKILL.md','SOURCE-SHA256.json',
                  'server/pyproject.toml','server/src/swarmbridge/worker.py',
                  'runtime/base/Dockerfile','runtime/compose.yaml','runtime/worker.Dockerfile'}
        if not required<=set(names):
            raise ValueError('Missing installation files: '+str(sorted(required-set(names))))
        manifest=json.loads(bundle.read('plugin.json'))
        version=manifest['version']
        if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?',version) or manifest['name']!='swarmbridge':
            raise ValueError('Unexpected plugin identity')
        if tag is not None and tag!='v'+version:
            raise ValueError('Tag and package version differ')
        overlay=json.loads(bundle.read('.codex-plugin/plugin.json'))
        if overlay['version']!=version:
            raise ValueError('Manifest versions differ')
        checksums=json.loads(bundle.read('SOURCE-SHA256.json'))
        if set(checksums)!=set(names)-{'SOURCE-SHA256.json'}:
            raise ValueError('Checksum allowlist does not cover the complete archive')
        for name,digest in checksums.items():
            content=bundle.read(name)
            if hashlib.sha256(content).hexdigest()!=digest:
                raise ValueError('Checksum mismatch: '+name)
            if re.search(rb'[A-Za-z]:[\\/]+Users[\\/]+[^\s"\'/\\]+',content,re.I):
                raise ValueError('Developer machine path in ZIP: '+name)
            if re.search(rb'(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}|sk-proj-[A-Za-z0-9_-]{30,})',content):
                raise ValueError('Potential credential in ZIP: '+name)
        if b'MIT License' not in bundle.read('LICENSE'):
            raise ValueError('MIT license missing')
    return dict(status='PASS',version=version,files=len(names),sha256=hashlib.sha256(archive.read_bytes()).hexdigest())


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',required=True,type=Path)
    parser.add_argument('--tag')
    args=parser.parse_args()
    print(json.dumps(verify(args.archive,args.tag)))


if __name__=='__main__':
    main()
