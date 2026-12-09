"""Host-owned scheduling; model messages never grant Docker or integration authority."""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from pathlib import Path, PurePosixPath

from . import repos
from .sandbox import SandboxManager

TERMINAL = {'completed', 'failed', 'blocked', 'cancelled'}
ID = re.compile(r'[a-z][a-z0-9_-]{0,39}\Z')


def validate_plan(tasks, providers):
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 12:
        raise ValueError('Plan must contain 1 to 12 tasks')
    ids = set()
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {'id', 'objective', 'provider', 'depends_on', 'paths'}:
            raise ValueError('Invalid task fields')
        if not isinstance(task['id'], str) or not ID.fullmatch(task['id']) or task['id'] == 'coordinator' or task['id'] in ids:
            raise ValueError('Invalid or duplicate task ID')
        ids.add(task['id'])
        if task['provider'] not in providers or not isinstance(task['objective'], str) or not 1 <= len(task['objective']) <= 20000:
            raise ValueError('Unsupported provider or objective')
        if not isinstance(task['depends_on'], list) or not all(isinstance(x, str) for x in task['depends_on']):
            raise ValueError('Invalid dependencies')
        if not isinstance(task['paths'], list) or len(task['paths']) > 100:
            raise ValueError('Invalid paths')
        for path in task['paths']:
            if not isinstance(path, str) or not path or PurePosixPath(path).is_absolute() or any(p in ('..', '.git') for p in PurePosixPath(path).parts) or '\\' in path or ':' in path:
                raise ValueError('Unsafe task path')
    pending = {t['id']: set(t['depends_on']) for t in tasks}
    if any(not deps <= ids or name in deps for name, deps in pending.items()):
        raise ValueError('Unknown or self dependency')
    visited = set()
    while pending:
        ready = [name for name, deps in pending.items() if deps <= visited]
        if not ready:
            raise ValueError('Dependency cycle')
        for name in ready:
            visited.add(name)
            del pending[name]
    return tasks


class Engine:
    def __init__(self, config, home, store):
        self.config, self.home, self.store = config, Path(home).resolve(), store
        self.manager = SandboxManager(self.home, config['image'])
        self.jobs = {}
        self.active = {}
        self.integrations = {}
        self.locks = {}
        self.messages = {}
        self.stopping = set()
        self.start_lock = asyncio.Lock()
        for profile in config['profiles']:
            existing = self.store.profile(profile['id'])
            values = dict(provider=profile['provider'], role=profile['role'], volume=profile['profile_volume'], model=profile['model'], metadata={})
            if existing is None:
                self.store.register_profile(profile['id'], values)
            elif any(existing.get(k) != v for k, v in values.items() if k != 'metadata'):
                raise ValueError('Persisted profile configuration changed; use a separate service home')

    def event(self, run, kind, payload, task=None, actor='service'):
        return self.store.event(run, kind, payload, task_id=task, actor=actor)

    async def recover(self):
        # Reconciliation precedes admission. No unproven profile is made available.
        for info in await asyncio.to_thread(self.manager.list_owned):
            labels = info['Config']['Labels']
            if self.store.get_run(labels['run']) is None:
                continue
            stopped = await asyncio.to_thread(self.manager.stop_owned, info['Id'])
            profile = self.store.profile(labels['profile'])
            if profile and profile['status'] == 'RESERVED':
                matches = (profile['run_id'] == labels['run'] and profile['task_id'] == labels['job']
                           and profile.get('container_id') in (None, info['Id']))
                if stopped and matches:
                    self.store.release_profile(profile['id'], profile['run_id'], profile['task_id'], cleanup_verified=True)
                else:
                    self.store.quarantine_profile(profile['id'], 'restart_cleanup_unverified')
            if stopped:
                await asyncio.to_thread(self.manager.remove, self.manager._handles[info['Id']])
        for profile in self.store.profiles():
            if profile['status'] == 'RESERVED':
                # Includes crashes between create and persisted container association.
                self.store.quarantine_profile(profile['id'], 'reservation_without_verified_container')
        for run in self.store.list_runs():
            if run['id'].startswith('__') or run['status'] in TERMINAL:
                continue
            self.store.update_run(run['id'], status='blocked', error='Service restarted; interrupted work requires inspection and a new run')
            for task in self.store.tasks(run['id']):
                if task['status'] == 'running':
                    self.store.update_task(run['id'], task['id'], status='blocked', error='service_restart')
            self.event(run['id'], 'restart_reconciled', {'status': 'blocked'})

    async def start(self, repo, objective, checks):
        async with self.start_lock:
            return await self._start(repo, objective, checks)

    async def _start(self, repo, objective, checks):
        if any(r['status'] not in TERMINAL and not r['id'].startswith('__') for r in self.store.list_runs()):
            raise ValueError('One active run is supported per service')
        path = Path(repo).resolve(strict=True)
        if not any(path.is_relative_to(Path(root).resolve()) for root in self.config['allowed_repo_roots']):
            raise ValueError('Repository is outside configured allowed roots')
        if not isinstance(objective, str) or not 1 <= len(objective) <= 20000:
            raise ValueError('Objective must contain 1 to 20000 characters')
        if not isinstance(checks, list) or not checks or len(checks) > 10 or any(not isinstance(c, list) or not c or any(not isinstance(a, str) or '\0' in a for a in c) for c in checks):
            raise ValueError('At least one explicit check argv is required')
        run_id = uuid.uuid4().hex[:16]
        folder = self.home / 'runs' / run_id
        snapshot = await asyncio.to_thread(repos.snapshot_repo, path, folder)
        run = self.store.create_run(run_id, dict(repo=str(path), objective=objective, checks=checks,
            base_commit=snapshot['base_commit'], status='planning', branch='codex/swarm-' + run_id,
            metadata={'input_bundle': snapshot['bundle_path']}))
        self.store.create_task(run_id, dict(id='coordinator', kind='coordinator', objective=objective))
        self.messages[run_id] = []
        self.locks[run_id] = asyncio.Lock()
        self.event(run_id, 'run_created', {'base_commit': snapshot['base_commit']})
        self.jobs[run_id] = asyncio.create_task(self._run(run_id))
        return run

    async def _workspace(self, run_id, task_id, bundle, base, verification=False):
        volume = await asyncio.to_thread(self.manager.create_volume, run_id, task_id)
        helper = None
        try:
            helper = await asyncio.to_thread(self.manager.start_helper, volume, run_id, task_id + '-prepare',
                self.config.get('verification_network', 'none') if verification else 'none',
                self.config.get('verification_proxy') if verification else None)
            await asyncio.to_thread(repos.prepare_workspace, self.manager, helper, Path(bundle), base)
            return volume, helper
        except BaseException:
            if helper:
                await self._dispose(helper)
            raise

    async def _dispose(self, handle):
        stopped = await asyncio.to_thread(self.manager.stop, handle)
        if stopped:
            await asyncio.to_thread(self.manager.remove, handle)
        return stopped

    async def _native(self, run_id, task, profile, bundle, base, objective=None):
        task_id = task['id']
        if not self.store.reserve_profile(profile['id'], run_id, task_id):
            raise RuntimeError('Profile is unavailable')
        handle = helper = None
        start_attempted = False
        volume = None
        try:
            volume, helper = await self._workspace(run_id, task_id, bundle, base)
            conflict = task.get('metadata', {}).get('conflict')
            if conflict:
                await asyncio.to_thread(repos.import_candidate, self.manager, helper,
                    Path(conflict['artifact']), conflict['base_commit'], conflict['commit'])
                picked = await asyncio.to_thread(repos.cherry_pick, self.manager, helper, conflict['commit'])
                self.event(run_id, 'repair_workspace_prepared', {'conflicts': picked['conflicts']}, task_id)
            if not await self._dispose(helper):
                raise RuntimeError('Preparation cleanup failed')
            helper = None
            start_attempted = True
            handle = await asyncio.to_thread(self.manager.start, profile, volume, task_id, run_id, task['kind'] in ('coordinator', 'review'))
            self.active[(run_id, task_id)] = handle
            self.store.record_container(profile['id'], run_id, task_id, handle.container_id)
            self.store.update_task(run_id, task_id, status='running', provider=profile['provider'], model=profile['model'], base_commit=base)
            run = self.store.get_run(run_id)
            timeout = self.config.get('coordinator_timeout',600) if task['kind']=='coordinator' else self.config.get('job_timeout',300)
            request = dict(provider=profile['provider'], model=profile['model'], role=task['kind'],
                objective=objective or task['objective'], run_id=run_id, task_id=task_id, base_commit=base,
                paths=task.get('paths', []), checks=run['checks'], metadata={'timeout_seconds': timeout})
            handle.send({'op': 'start', 'request': request})
            self.event(run_id, 'worker_started', {'provider': profile['provider'], 'model': profile['model'], 'container': handle.container_id}, task_id)
            deadline = time.monotonic() + timeout + 10
            while time.monotonic() < deadline:
                if run_id in self.stopping or self.store.get_run(run_id)['status'] == 'cancelling':
                    raise asyncio.CancelledError()
                frame = await asyncio.to_thread(handle.next_event, .3)
                if not frame:
                    if handle.poll() is not None:
                        raise RuntimeError('Worker exited without result')
                    continue
                kind = frame.get('type')
                if kind == 'event':
                    self.event(run_id, frame.get('event_type', 'progress'), frame.get('payload', {}), task_id, profile['provider'])
                elif kind == 'tool_call' and task['kind'] == 'coordinator':
                    self.event(run_id, 'coordinator_call', {'name': frame['name'], 'arguments': frame['arguments']}, task_id, 'coordinator')
                    try:
                        result = await self._tool(run_id, frame['name'], frame['arguments'])
                    except (ValueError, KeyError) as exc:
                        result = {'error': str(exc)}
                    self.event(run_id, 'coordinator_response', {'name': frame['name'], 'result': result}, task_id)
                    handle.send({'op': 'tool_result', 'id': frame['id'], 'result': result})
                elif kind == 'result':
                    if not frame.get('ok'):
                        raise RuntimeError(frame.get('error', 'provider_failed'))
                    if task['kind'] in ('implement', 'repair'):
                        if frame.get('artifact') != 'candidate.bundle' or not repos.OID.fullmatch(frame.get('commit', '')):
                            raise RuntimeError('Invalid candidate result')
                        destination = self.home / 'runs' / run_id / (task_id + '-' + uuid.uuid4().hex[:8] + '.bundle')
                        await asyncio.to_thread(self.manager.copy_from, handle.container_id, '/workspace/candidate.bundle', destination)
                        frame['artifact'] = str(destination)
                    return frame
                else:
                    raise RuntimeError('Unexpected worker frame')
            raise RuntimeError('Worker supervisor deadline exceeded')
        finally:
            stopped = await self._dispose(handle) if handle else not start_attempted
            if helper:
                stopped = await self._dispose(helper) and stopped
            self.active.pop((run_id, task_id), None)
            if stopped:
                self.store.release_profile(profile['id'], run_id, task_id, cleanup_verified=True)
                if volume:
                    await asyncio.to_thread(self.manager.destroy_volume, volume)
            else:
                self.store.quarantine_profile(profile['id'], 'terminal_cleanup_unverified')
            self.event(run_id, 'cleanup_verified', {'verified': stopped}, task_id)

    def _profile(self, provider=None, role='worker'):
        return next((p for p in self.config['profiles'] if p['role'] == role and (provider is None or p['provider'] == provider)
            and self.store.profile(p['id'])['status'] == 'IDLE'), None)

    async def _tool(self, run_id, name, args):
        if name == 'swarm_submit_plan':
            if len(self.store.tasks(run_id)) != 1:
                return {'error': 'Plan already submitted; use swarm_state'}
            providers = {p['provider'] for p in self.config['profiles'] if p['role'] == 'worker'}
            if len(providers) < 2:
                raise ValueError('Two providers are required for independent review')
            tasks = validate_plan(args['tasks'], providers)
            for task in tasks:
                profile = next(p for p in self.config['profiles'] if p['role'] == 'worker' and p['provider'] == task['provider'])
                self.store.create_task(run_id, dict(task, kind='implement', model=profile['model']))
            self.store.update_run(run_id, status='running')
            return {'accepted': True, 'tasks': tasks}
        if name == 'swarm_state':
            return {'run': self.store.get_run(run_id), 'tasks': self.store.tasks(run_id), 'messages': self.messages.get(run_id, [])}
        if name == 'swarm_message':
            task_id = args['task_id']
            task = self.store.get_task(run_id, task_id)
            if not task or task['kind'] == 'coordinator':
                raise ValueError('Unknown worker task')
            if task['status'] != 'queued':
                return {'delivered': False, 'reason': 'Active native steering is unsupported; message recorded only'}
            self.store.update_task(run_id, task_id, objective=task['objective'] + '\nCoordinator instruction: ' + args['text'])
            return {'delivered': True}
        if name == 'swarm_wait':
            cursor = max(0, int(args['after']))
            visible = {'worker_started', 'privacy_checked', 'model_verified', 'task_failed', 'cleanup_verified',
                       'integrated', 'check_result', 'operator_message', 'integration_conflict', 'repair_workspace_prepared'}
            for _ in range(20):
                batch = self.store.events(run_id, after=cursor, limit=200)
                if batch:
                    cursor = batch[-1]['seq']
                # Never reflect prior tool responses into new tool responses:
                # doing so recursively expands context and the durable event log.
                events = [e for e in batch if e['type'] in visible]
                if events:
                    return {'events': events, 'after': cursor, 'tasks': self.store.tasks(run_id), 'messages': self.messages.get(run_id, [])}
                await asyncio.sleep(.25)
            return {'events': [], 'after': cursor, 'tasks': self.store.tasks(run_id), 'messages': self.messages.get(run_id, [])}
        if name == 'swarm_finish':
            work = [t for t in self.store.tasks(run_id) if t['kind'] == 'implement']
            if not work or any(t['status'] != 'integrated' for t in work):
                return {'ready': False, 'tasks': self.store.tasks(run_id)}
            run = self.store.get_run(run_id)
            self.store.update_run(run_id, metadata=dict(run['metadata'], coordinator_finished=True, summary=args['summary']))
            return {'ready': True}
        raise ValueError('Undeclared coordinator tool')

    async def _execute(self, run_id, task, profile):
        run = self.store.get_run(run_id)
        try:
            if task['kind'] == 'review':
                original = self.store.get_task(run_id, task['review_of'])
                bundle, base = original['artifact'], original['commit']
                objective = ('Independently review the candidate change from ' + original['base_commit'] + ' to ' + base + '. '
                    'Inspect git diff of these commits and repository tests. Objective: ' + original['objective'])
            else:
                async with self.locks[run_id]:
                    exported = await asyncio.to_thread(repos.export_review_bundle, self.manager, self.integrations[run_id],
                        self.home / 'runs' / run_id / ('base-' + uuid.uuid4().hex + '.bundle'))
                bundle, base, objective = exported['bundle_path'], exported['head'], task['objective']
                if task['kind'] == 'repair' and not task.get('metadata', {}).get('conflict'):
                    original = self.store.get_task(run_id, task['review_of'])
                    bundle, base = original['artifact'], original['commit']
            result = await self._native(run_id, task, profile, bundle, base, objective)
            self.store.update_task(run_id, task['id'], status='completed', summary=result.get('summary'), commit=result.get('commit'),
                artifact=result.get('artifact'), metadata=dict(task.get('metadata', {}), review=result.get('review')))
            if task['kind'] in ('implement', 'repair'):
                if task['kind'] == 'repair':
                    original = self.store.get_task(run_id, task['review_of'])
                    # Candidate repair is based on the prior candidate. Integration must apply cumulative change.
                    self.store.update_task(run_id, original['id'], commit=result['commit'], artifact=result['artifact'], status='completed',
                        base_commit=base if task.get('metadata', {}).get('conflict') else original['base_commit'], attempt=original['attempt'] + 1)
                    target = self.store.get_task(run_id, original['id'])
                else:
                    target = self.store.get_task(run_id, task['id'])
                opposite = next(p for p in self.config['profiles'] if p['role'] == 'worker' and p['provider'] != target['provider'])
                review_id = 'review-' + target['id'] + '-' + str(target['attempt'])
                self.store.create_task(run_id, dict(id=review_id, kind='review', review_of=target['id'], provider=opposite['provider'],
                    model=opposite['model'], objective=target['objective'], paths=target['paths']))
            else:
                review = result.get('review', {})
                if review.get('verdict') == 'accept':
                    await self._integrate(run_id, original)
                elif review.get('verdict') == 'reject' and original['attempt'] < 1:
                    self.store.create_task(run_id, dict(id='repair-' + original['id'], kind='repair', provider=original['provider'],
                        model=original['model'], review_of=original['id'], paths=original['paths'],
                        objective=original['objective'] + '\nResolve independent review findings: ' + json.dumps(review)))
                else:
                    self.store.update_task(run_id, original['id'], status='blocked', error='independent_review_rejected')
        except asyncio.CancelledError:
            self.store.update_task(run_id, task['id'], status='cancelled', error='cancelled_by_supervisor')
        except Exception as exc:
            retries = task.get('metadata', {}).get('failure_retries', 0)
            transient = str(exc) in {'Worker exited without result', 'provider_error', 'native_turn_failed'}
            retry = transient and retries < 1 and self.store.get_run(run_id)['status'] not in TERMINAL
            self.store.update_task(run_id, task['id'], status='queued' if retry else 'failed', error=str(exc)[:500],
                metadata=dict(task.get('metadata', {}), failure_retries=retries + int(retry)))
            self.event(run_id, 'task_failed', {'error': str(exc)[:500]}, task['id'])
        finally:
            # The scheduler reserves before dispatch. A failure while exporting
            # a base can precede _native and therefore has no container to stop.
            reserved = self.store.profile(profile['id'])
            if reserved['status'] == 'RESERVED' and reserved['run_id'] == run_id and reserved['task_id'] == task['id'] and not reserved.get('container_id'):
                self.store.release_profile(profile['id'], run_id, task['id'], cleanup_verified=True)

    async def _integrate(self, run_id, candidate):
        async with self.locks[run_id]:
            handle = self.integrations[run_id]
            before = await asyncio.to_thread(self.manager.command, handle, repos._cg('rev-parse', 'HEAD'))
            before = before.stdout.decode().strip()
            await asyncio.to_thread(repos.import_candidate, self.manager, handle, Path(candidate['artifact']), candidate['base_commit'], candidate['commit'])
            # Repairs contain multiple candidate commits; squash the full reviewed delta before cherry-picking.
            if candidate['attempt']:
                await asyncio.to_thread(self.manager.command, handle, repos._cg('checkout', '--detach', candidate['commit']))
                await asyncio.to_thread(self.manager.command, handle, repos._cg('reset', '--soft', candidate['base_commit']))
                made = await asyncio.to_thread(self.manager.command, handle, repos._cg('commit', '-m', 'Reviewed repaired candidate'))
                if made.returncode:
                    raise RuntimeError('Repair squash failed')
                new = await asyncio.to_thread(self.manager.command, handle, repos._cg('rev-parse', 'HEAD'))
                commit = new.stdout.decode().strip()
                await asyncio.to_thread(self.manager.command, handle, repos._cg('checkout', '--detach', before))
            else:
                commit = candidate['commit']
            picked = await asyncio.to_thread(repos.cherry_pick, self.manager, handle, commit)
            if not picked['ok']:
                await asyncio.to_thread(self.manager.command, handle, repos._cg('cherry-pick', '--abort'))
                await asyncio.to_thread(self.manager.command, handle, repos._cg('reset', '--hard', before))
                self.event(run_id, 'integration_conflict', {'paths': picked['conflicts']}, candidate['id'])
                if candidate['attempt'] < 1:
                    self.store.create_task(run_id, dict(id='repair-' + candidate['id'], kind='repair', provider=candidate['provider'],
                        model=candidate['model'], review_of=candidate['id'], paths=candidate['paths'],
                        objective=candidate['objective'] + '\nResolve the reproduced cherry-pick conflicts against the latest integrated base. Preserve already integrated work.',
                        metadata={'conflict': {'artifact': candidate['artifact'], 'commit': candidate['commit'], 'base_commit': candidate['base_commit']}}))
                else:
                    self.store.update_task(run_id, candidate['id'], status='blocked', error='integration_conflict_after_repair')
                return
            try:
                await self._checks(run_id, handle, candidate['id'])
            except Exception:
                await asyncio.to_thread(self.manager.command, handle, repos._cg('reset', '--hard', before))
                self.store.update_task(run_id, candidate['id'], status='blocked', error='integration_checks_failed')
                raise
            self.store.update_task(run_id, candidate['id'], status='integrated')
            self.event(run_id, 'integrated', {'commit': picked['head']}, candidate['id'])

    async def _checks(self, run_id, handle, task_id=None):
        for argv in self.store.get_run(run_id)['checks']:
            wrapper = 'import os,subprocess,sys; os.chdir("/workspace/repo"); sys.exit(subprocess.call(sys.argv[1:]))'
            result = await asyncio.to_thread(self.manager.command, handle, ['python3', '-c', wrapper, *argv], 120)
            self.event(run_id, 'check_result', {'argv': argv, 'exit_code': result.returncode,
                'output': (result.stdout + result.stderr).decode('utf-8', 'replace')[-8000:]}, task_id)
            if result.returncode:
                raise RuntimeError('Required integration check failed')

    async def _run(self, run_id):
        running = {}
        coordinator = None
        helper = None
        integration_volume = None
        try:
            run = self.store.get_run(run_id)
            integration_volume, helper = await self._workspace(run_id, 'integration', run['metadata']['input_bundle'], run['base_commit'], True)
            self.integrations[run_id] = helper
            coordinator_profile = self._profile(role='coordinator')
            if not coordinator_profile:
                raise RuntimeError('Coordinator profile unavailable')
            task = self.store.get_task(run_id, 'coordinator')
            instructions = (run['objective'] + '\nSubmit a bounded DAG using swarm_submit_plan with provider codex or gemini. '
                'Use independent tasks on distinct files in parallel where possible. Host independently reviews every candidate using the other provider, runs mandatory checks, and serializes integration. '
                'Poll swarm_state or swarm_wait until all implement tasks are integrated, then call swarm_finish. '
                'On failed or blocked tasks, report the blocker and end. Do not use built-in tools. Only declared swarm tools are allowed.')
            coordinator = asyncio.create_task(self._native(run_id, task, coordinator_profile, run['metadata']['input_bundle'], run['base_commit'], instructions))
            deadline = time.monotonic() + self.config.get('run_timeout', 1800)
            while time.monotonic() < deadline:
                run = self.store.get_run(run_id)
                if run['status'] == 'cancelling':
                    raise asyncio.CancelledError()
                for task_id, future in list(running.items()):
                    if future.done():
                        await future
                        del running[task_id]
                tasks = self.store.tasks(run_id)
                work = [t for t in tasks if t['kind'] == 'implement']
                if any(t['status'] in ('failed', 'blocked') for t in tasks if t['kind'] != 'coordinator') and not running:
                    self.store.update_run(run_id, status='blocked', error='A task failed or requires operator inspection')
                    return
                if work and all(t['status'] == 'integrated' for t in work) and not running:
                    if coordinator.done():
                        result = await coordinator
                        self.store.update_task(run_id, 'coordinator', status='completed', summary=result.get('summary'))
                        if not self.store.get_run(run_id)['metadata'].get('coordinator_finished'):
                            raise RuntimeError('Coordinator ended without finish acknowledgement')
                        await self._checks(run_id, helper)
                        exported = await asyncio.to_thread(repos.export_review_bundle, self.manager, helper,
                            self.home / 'runs' / run_id / 'review.bundle', run['branch'])
                        if not await self._dispose(helper):
                            raise RuntimeError('Integration cleanup could not be verified')
                        helper = None
                        await asyncio.to_thread(self.manager.destroy_volume, integration_volume)
                        integration_volume = None
                        run = self.store.get_run(run_id)
                        self.store.update_run(run_id, status='completed', metadata=dict(run['metadata'], **exported))
                        self.event(run_id, 'run_completed', {'bundle': exported['bundle_path'], 'head': exported['head'], 'branch': run['branch']})
                        return
                if coordinator.done() and not work:
                    await coordinator
                    raise RuntimeError('Coordinator ended without a plan')
                if coordinator.done() and coordinator.exception():
                    raise coordinator.exception()
                if run['status'] != 'paused':
                    for task in tasks:
                        if len(running) >= self.config['max_workers']:
                            break
                        if task['kind'] == 'coordinator' or task['status'] != 'queued' or task['id'] in running:
                            continue
                        if not all(self.store.get_task(run_id, dep)['status'] == 'integrated' for dep in task['depends_on']):
                            continue
                        profile = self._profile(task['provider'])
                        # Reserve synchronously before creating coroutine to prevent same-loop duplicate admissions.
                        if profile and self.store.reserve_profile(profile['id'], run_id, task['id']):
                            running[task['id']] = asyncio.create_task(self._execute(run_id, task, profile))
                await asyncio.sleep(.2)
            raise RuntimeError('Run supervisor deadline exceeded')
        except asyncio.CancelledError:
            self.store.update_run(run_id, status='cancelling')
        except Exception as exc:
            self.store.update_run(run_id, status='failed', error=str(exc)[:500])
            self.event(run_id, 'run_failed', {'error': str(exc)[:500]})
        finally:
            # Do not cancel to_thread(Docker create/start): its thread could
            # finish after cancellation and escape cleanup. Let native loops
            # observe stop intent after each bounded creation/prepare operation.
            self.stopping.add(run_id)
            await asyncio.gather(*running.values(), *([coordinator] if coordinator else []), return_exceptions=True)
            coordinator_task = self.store.get_task(run_id, 'coordinator')
            if coordinator_task and coordinator_task['status'] == 'running':
                self.store.update_task(run_id, 'coordinator', status='cancelled', error='run_terminated_by_supervisor')
            if helper:
                if await self._dispose(helper):
                    if integration_volume:
                        await asyncio.to_thread(self.manager.destroy_volume, integration_volume)
                else:
                    self.store.update_run(run_id, status='blocked', error='integration_cleanup_unverified')
            self.integrations.pop(run_id, None)
            unresolved = [p for p in self.store.profiles() if p.get('run_id') == run_id and p['status'] != 'IDLE']
            if unresolved:
                self.store.update_run(run_id, status='blocked', error='profile_cleanup_unverified')
            elif self.store.get_run(run_id)['status'] == 'cancelling':
                self.store.update_run(run_id, status='cancelled')
                self.event(run_id, 'run_cancelled', {'outcome': 'cancelled_by_supervisor', 'provider_acknowledged': False})

    async def control(self, run_id, action, payload):
        run = self.store.get_run(run_id)
        if not run or run_id.startswith('__'):
            raise KeyError('Unknown run')
        if action == 'steer':
            text = payload.get('text')
            if not isinstance(text, str) or not 1 <= len(text) <= 20000:
                raise ValueError('text is required')
            self.messages.setdefault(run_id, []).append(text)
            self.event(run_id, 'operator_message', {'text': text}, actor='operator')
            return {'recorded': True, 'delivery': 'coordinator_next_state'}
        if action == 'retry':
            raise ValueError('Inspect the preserved bundle and start a new run; interrupted-run retry is not available in v1')
        if run['status'] in TERMINAL:
            raise ValueError('Run is terminal')
        if action == 'pause':
            self.store.update_run(run_id, status='paused')
        elif action == 'resume' and run['status'] == 'paused':
            self.store.update_run(run_id, status='running')
        elif action == 'cancel':
            self.store.update_run(run_id, status='cancelling')
        else:
            raise ValueError('Invalid control transition')
        self.event(run_id, 'control', {'action': action}, actor='operator')
        return self.store.get_run(run_id)

    async def shutdown(self):
        for run_id, job in self.jobs.items():
            if not job.done():
                self.store.update_run(run_id, status='cancelling')
        await asyncio.gather(*self.jobs.values(), return_exceptions=True)
