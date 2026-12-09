"""Explicit config-only local install. Never reads auth files or runs Codex CLI."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import tomllib


def regular_path(path, boundary):
    if not path.resolve().is_relative_to(boundary.resolve()):
        raise RuntimeError('Install path escaped its declared boundary')
    for part in (path,*path.parents):
        if part.is_symlink() or (hasattr(part,'is_junction') and part.is_junction()):
            raise RuntimeError('Links are not allowed in install paths')
        if part == boundary:
            break


def install(codex_home, marketplace):
    codex_home, marketplace = Path(codex_home).absolute(), Path(marketplace).absolute()
    source = marketplace/'plugins'/'swarmbridge'
    regular_path(source,marketplace)
    manifest = json.loads((source/'plugin.json').read_text(encoding='utf-8'))
    version = manifest.get('version','')
    if manifest.get('name') != 'swarmbridge' or not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?',version):
        raise RuntimeError('Unexpected plugin identity')
    checksums = json.loads((source/'SOURCE-SHA256.json').read_text(encoding='utf-8'))
    for name,digest in checksums.items():
        parsed = PurePosixPath(name)
        if parsed.is_absolute() or '..' in parsed.parts or '\\' in name:
            raise RuntimeError('Unsafe packaged path')
        path = source/name
        regular_path(path,source)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError('Package checksum mismatch')
    config_file = codex_home/'config.toml'
    regular_path(config_file,codex_home)
    existing = config_file.read_bytes() if config_file.is_file() else b''
    # Config only: never inspect auth.json, keychains, provider profiles, or tokens.
    # Parse in memory to avoid duplicate semantic keys, preserving original bytes.
    config = tomllib.loads(existing.decode('utf-8-sig'))
    if 'swarmbridge-local' in config.get('marketplaces',{}) or 'swarmbridge@swarmbridge-local' in config.get('plugins',{}):
        raise RuntimeError('Target plugin/marketplace configuration already exists; inspect deliberately')
    target = codex_home/'plugins'/'cache'/'swarmbridge-local'/'swarmbridge'/version
    regular_path(target,codex_home)
    if target.exists():
        raise RuntimeError('Target plugin version already exists; refusing overwrite')
    appendix = ('\n[marketplaces.swarmbridge-local]\nsource_type = "local"\nsource = '
        + json.dumps(str(marketplace.resolve()))
        + '\n\n[plugins."swarmbridge@swarmbridge-local"]\nenabled = true\n').encode('utf-8')
    tomllib.loads((existing+appendix).decode('utf-8-sig'))
    target.parent.mkdir(parents=True,exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.swarmbridge-install-',dir=target.parent))
    try:
        names = list(checksums)+['SOURCE-SHA256.json']
        if (source/'local-config.json').is_file():
            value = json.loads((source/'local-config.json').read_text(encoding='utf-8'))
            if not isinstance(value,dict) or set(value)-{'service_home','python'}:
                raise RuntimeError('Unexpected machine-local configuration')
            names.append('local-config.json')
        for name in names:
            regular_path(source/name,source)
            destination = staging/name
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(source/name,destination)
        os.rename(staging,target)
        # Detect concurrent config edits before appending. Never rewrite other keys.
        if (config_file.read_bytes() if config_file.is_file() else b'') != existing:
            raise RuntimeError('Configuration changed concurrently; plugin cache copied but config untouched')
        codex_home.mkdir(parents=True,exist_ok=True)
        with config_file.open('ab') as stream:
            stream.write(appendix)
        return {'plugin':'swarmbridge@swarmbridge-local','installed':True,'enabled':True,
                'cache':str(target),'desktop_reload_required':True}
    finally:
        # Only remove our verified temporary staging directory, never existing cache.
        if staging.exists():
            regular_path(staging,target.parent)
            shutil.rmtree(staging)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--codex-home',type=Path,default=Path.home()/'.codex')
    parser.add_argument('--marketplace',type=Path,default=Path(__file__).resolve().parent/'local-marketplace')
    args = parser.parse_args()
    print(json.dumps(install(args.codex_home,args.marketplace)))


if __name__=='__main__':
    main()
