"""Operator-only fresh native login. Never run this from MCP startup or an agent."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import uuid

from setup import bundled_config, data_path, plugin_settings

PROFILES = ('codex-coordinator', 'codex-worker', 'gemini-worker')
PRIVACY = ['-c', 'cli_auth_credentials_store="file"', '-c', 'analytics.enabled=false',
           '-c', 'feedback.enabled=false', '-c', 'otel.exporter="none"',
           '-c', 'otel.trace_exporter="none"', '-c', 'otel.metrics_exporter="none"']
CODEX_AUTH = '/home/node/.codex/auth.json'
GEMINI_AUTH = '/home/node/.gemini/antigravity-cli/antigravity-oauth-token'


class OnboardError(RuntimeError):
    pass


def docker(*args, input=None, interactive=False):
    kwargs = dict(check=False)
    if not interactive:
        kwargs.update(capture_output=True, timeout=60, input=input)
    try:
        result = subprocess.run(['docker', *args], **kwargs)
    except (OSError, subprocess.SubprocessError):
        raise OnboardError('Docker operation failed: ' + args[0]) from None
    if result.returncode:
        raise OnboardError('Docker operation failed: ' + args[0] + '; no existing credentials were replaced')
    return result


def profile_name(profile):
    return 'swarmbridge-profile-' + hashlib.sha256(profile['profile_volume'].encode()).hexdigest()[:24]


def inspect_container(target):
    return json.loads(docker('container', 'inspect', target).stdout)[0]


def owned_container(target, profile, nonce=None):
    info = inspect_container(target)
    labels = info.get('Config', {}).get('Labels') or {}
    if (labels.get('app') != 'swarmbridge-onboard' or labels.get('profile') != profile['id']
            or labels.get('volume') != profile['profile_volume']
            or not labels.get('onboard_session') or (nonce and labels['onboard_session'] != nonce)
            or info.get('Name', '').lstrip('/') != profile_name(profile)
            or not any(m.get('Type') == 'volume' and m.get('Name') == profile['profile_volume']
                       and m.get('Destination') == '/home/node' for m in info.get('Mounts', []))):
        raise OnboardError('Refusing to alter a container without exact onboarding ownership')
    return info


def cleanup(profile, target, nonce=None):
    info = owned_container(target, profile, nonce)
    if info.get('State', {}).get('Running') or info.get('State', {}).get('Pid', 0):
        docker('stop', '--time', '2', target)
    state = owned_container(target, profile, nonce).get('State', {})
    if state.get('Running') or state.get('Pid', 0):
        raise OnboardError('Cleanup could not verify a stopped container; profile remains blocked')
    docker('rm', target)


def running_users(profile):
    return docker('ps', '-q', '--filter', 'volume=' + profile['profile_volume']).stdout.decode().split()


def create_sandbox(profile):
    if running_users(profile):
        raise OnboardError('Profile volume is active; stop its current owner before onboarding')
    network = json.loads(docker('network', 'inspect', profile['network']).stdout)[0]
    if network.get('Internal') is not True:
        raise OnboardError('Onboarding requires the configured internal-only profile network')
    docker('volume', 'inspect', profile['profile_volume'])
    nonce = uuid.uuid4().hex
    args = ['create', '--name', profile_name(profile), '--interactive', '--tty', '--init',
            '--user', 'node', '--read-only', '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m',
            '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
            '--pids-limit', '128', '--memory', '2g', '--cpus', '2',
            '--network', profile['network'], '--label', 'app=swarmbridge-onboard',
            '--label', 'profile=' + profile['id'], '--label', 'volume=' + profile['profile_volume'],
            '--label', 'onboard_session=' + nonce,
            '--mount', 'type=volume,src=' + profile['profile_volume'] + ',dst=/home/node',
            '--env', 'HOME=/home/node', '--env', 'OTEL_SDK_DISABLED=true', '--env', 'DO_NOT_TRACK=1']
    for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        args += ['--env', key + '=' + profile['proxy']]
    args += ['--entrypoint', 'sleep', 'swarm-phase0:local', 'infinity']
    # Docker atomically claims the same profile-volume name used by the scheduler.
    target = docker(*args).stdout.decode().strip()
    try:
        owned_container(target, profile, nonce)
        if running_users(profile):
            raise OnboardError('Profile became active before admission; refusing onboarding')
        docker('start', target)
        return target, nonce
    except BaseException:
        cleanup(profile, target, nonce)
        raise


def require_empty_auth(target, provider):
    destination = CODEX_AUTH if provider == 'codex' else GEMINI_AUTH
    script = ('import os,sys; p=sys.argv[1]; '
              'assert not os.path.lexists(p), "Existing destination auth must not be overwritten"; '
              'assert not any(os.path.islink(p) for p in '
              '["/home/node/.codex","/home/node/.gemini","/home/node/.gemini/antigravity-cli"])')
    docker('exec', '--user', 'node', target, 'python3', '-c', script, destination)


def fresh_auth(path):
    """Read only the auth file under our newly created private CODEX_HOME."""
    if path.is_symlink():
        raise OnboardError('Fresh auth file must not be a symlink')
    with path.open('rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024 * 1024:
            raise OnboardError('Invalid fresh auth file')
        payload = stream.read(1024 * 1024 + 1)
    value = json.loads(payload)
    if (value.get('auth_mode') != 'chatgpt' or not isinstance(value.get('tokens'), dict)
            or not value['tokens'].get('access_token') or not value['tokens'].get('refresh_token')
            or value.get('OPENAI_API_KEY')):
        raise OnboardError('A fresh normal-browser ChatGPT OAuth login is required; API/device credentials are unsupported')
    return payload


def codex_command(executable=None):
    executable = Path(executable) if executable else Path(shutil.which('codex') or '')
    if not executable.is_file():
        raise OnboardError('Install the host Codex CLI, or supply --codex PATH')
    if executable.suffix.lower() in ('.cmd', '.bat', '.ps1'):
        # npm's Windows shim is not a native CreateProcess executable. Invoke
        # its adjacent known package entry through Node, without a shell.
        entry = executable.parent / 'node_modules' / '@openai' / 'codex' / 'bin' / 'codex.js'
        node = shutil.which('node')
        if not entry.is_file() or not node:
            raise OnboardError('Cannot resolve npm Codex wrapper safely; use --codex with its native executable')
        return [node, str(entry)]
    if executable.suffix.lower() == '.js':
        node = shutil.which('node')
        if not node:
            raise OnboardError('Node is required for the selected Codex entry point')
        return [node, str(executable)]
    return [str(executable)]


def codex_login(target, data, helpers, executable=None):
    command = codex_command(executable)
    parent = helpers.private_directory(Path(data) / 'onboarding')
    session = helpers.private_directory(Path(tempfile.mkdtemp(prefix='fresh-codex-', dir=parent)))
    home = helpers.private_directory(session / 'codex-home')
    cwd = helpers.private_directory(session / 'cwd')
    auth = home / 'auth.json'
    # No desktop profile, token cache, or keychain is read or copied.
    env = {k: v for k, v in os.environ.items() if not k.startswith(('OTEL_', 'CODEX_', 'OPENAI_'))
           and k not in {'PYTHONPATH', 'PYTHONHOME', 'GEMINI_API_KEY', 'GOOGLE_API_KEY'}}
    env.update(CODEX_HOME=str(home), OTEL_SDK_DISABLED='true', DO_NOT_TRACK='1')
    print('Use the browser opened by Codex to sign in with this profile\'s fresh independent account.')
    print('This session uses a new private CODEX_HOME and does not use your desktop login.')
    try:
        result = subprocess.run([*command, *PRIVACY, 'login'], cwd=cwd, env=env, check=False)
        if result.returncode:
            raise OnboardError('Fresh Codex browser login did not complete')
        payload = fresh_auth(auth)
        # An exclusive, no-follow file creation refuses even a concurrent auth writer.
        script = ('import json,os,sys; p="/home/node/.codex"; '
                  'assert not os.path.islink(p); os.makedirs(p,mode=0o700,exist_ok=True); '
                  'data=sys.stdin.buffer.read(1048577); assert len(data)<=1048576; json.loads(data); '
                  'fd=os.open(p+"/auth.json",os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600); '
                  'os.fchmod(fd,0o600); '
                  'f=os.fdopen(fd,"wb"); f.write(data); f.flush(); os.fsync(f.fileno()); f.close()')
        docker('exec', '-i', '--user', 'node', target, 'python3', '-c', script, input=payload)
    finally:
        # Remove only the fresh file created under our own private session.
        auth.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('profile', choices=PROFILES)
    parser.add_argument('--service-home', type=Path)
    parser.add_argument('--codex', type=Path, help='Host Codex executable for normal browser login')
    parser.add_argument('--cleanup', action='store_true', help='Explicitly stop/remove only this profile\'s stale owned onboarding sandbox')
    parser.add_argument('--plan', action='store_true', help='Print isolated onboarding plan without Docker or login calls')
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent
    data = data_path()
    settings = plugin_settings(data)
    home = Path(args.service_home or os.environ.get('SWARMBRIDGE_HOME') or
                settings.get('service_home') or data / 'service').resolve()
    helpers = bundled_config(root)
    config = helpers.load_config(home)
    profile = next((p for p in config['profiles'] if p['id'] == args.profile), None)
    if not profile or not re.fullmatch(r'http://[a-z0-9-]+:3128', profile.get('proxy', '')):
        raise OnboardError('Profile or its restricted proxy is not configured')
    if args.plan:
        print(json.dumps(dict(profile=args.profile, service_home=str(home), container=profile_name(profile),
                              cleanup=args.cleanup, fresh_browser_login=profile['provider'] == 'codex',
                              profile_volume=profile['profile_volume'], network=profile['network']), indent=2))
        return 0
    if args.cleanup:
        cleanup(profile, profile_name(profile))
        print('Owned onboarding container stopped and removed; profile credentials were preserved.')
        return 0
    target, nonce = create_sandbox(profile)
    try:
        require_empty_auth(target, profile['provider'])
        if profile['provider'] == 'codex':
            codex_login(target, data, helpers, args.codex)
        else:
            print('Complete OAuth and Terms yourself in the native Gemini/agy interface. No consent is automated.')
            print('Before any model prompt: open /config, set Enable Telemetry to off, then exit the CLI.')
            print('The worker independently verifies telemetry is off before running and fails closed otherwise.')
            docker('exec', '-it', '--user', 'node', target, 'agy', interactive=True)
        print('Onboarding interaction finished. Model availability and privacy readiness are not verified by this helper.')
    finally:
        cleanup(profile, target, nonce)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OnboardError, OSError, ValueError) as exc:
        print('Onboarding stopped: ' + str(exc), file=__import__('sys').stderr)
        raise SystemExit(1)
