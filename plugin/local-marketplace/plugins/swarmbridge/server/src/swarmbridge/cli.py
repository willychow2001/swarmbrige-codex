"""Local operator commands; output never includes the service bearer token."""
import argparse
import json
from pathlib import Path
import uuid

import httpx

from .config import atomic_json, home_path, phase0_config, private_directory
from .runtime import ensure_service, serve


def request(method, path, data=None, home=None):
    discovery = ensure_service(home)
    with httpx.Client(trust_env=False, timeout=130) as client:
        response = client.request(method, f"http://127.0.0.1:{discovery['port']}" + path,
            headers={'Authorization': 'Bearer ' + discovery['token'], 'Idempotency-Key': uuid.uuid4().hex}, json=data)
        response.raise_for_status()
        return response.json()


def main():
    parser = argparse.ArgumentParser(prog='swarmbridge')
    parser.add_argument('--home')
    sub = parser.add_subparsers(dest='command', required=True)
    configure = sub.add_parser('configure-phase0')
    configure.add_argument('--project', default=str(Path.cwd()))
    configure.add_argument('--image', default='swarmbridge-worker:local')
    sub.add_parser('serve')
    sub.add_parser('list')
    start = sub.add_parser('start')
    start.add_argument('repo')
    start.add_argument('objective')
    start.add_argument('--checks', required=True, help='JSON array of argv arrays')
    status = sub.add_parser('status')
    status.add_argument('run_id')
    events = sub.add_parser('events')
    events.add_argument('run_id')
    events.add_argument('--after', type=int, default=0)
    control = sub.add_parser('control')
    control.add_argument('run_id')
    control.add_argument('action', choices=['pause','resume','cancel','steer','retry'])
    control.add_argument('--text')
    args = parser.parse_args()
    home = home_path(args.home)
    if args.command == 'configure-phase0':
        private_directory(home)
        if (home / 'settings.json').exists():
            parser.error('Configuration exists; inspect and edit it deliberately')
        atomic_json(home / 'settings.json', phase0_config(home, args.project, args.image))
        result = {'configured': str(home), 'telemetry': 'off; Gemini verified at each job'}
    elif args.command == 'serve':
        serve(home)
        return
    elif args.command == 'start':
        result = request('POST', '/runs', {'repo':str(Path(args.repo).resolve()), 'objective':args.objective, 'checks':json.loads(args.checks)}, home)
    elif args.command == 'list':
        result = request('GET', '/runs', home=home)
    elif args.command == 'status':
        result = request('GET', '/runs/' + args.run_id, home=home)
    elif args.command == 'events':
        result = request('GET', f'/runs/{args.run_id}/history?after={args.after}', home=home)
    else:
        result = request('POST', f'/runs/{args.run_id}/{args.action}', {'text':args.text} if args.text else {}, home)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
