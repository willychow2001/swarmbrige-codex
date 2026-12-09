"""Credential-free portable setup/onboarding tests. No Docker or native login."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


setup = module('_portable_setup', ROOT / 'setup.py')
with patch.dict(sys.modules, {'setup': setup}):
    onboard = module('_portable_onboard', ROOT / 'onboard.py')


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # Windows runners may expose TEMP using an 8.3 alias (RUNNER~1).
        # Production setup intentionally canonicalizes paths before saving them.
        self.base = Path(self.tmp.name).resolve()
        self.data = self.base / 'data'
        self.env = patch.dict(os.environ, {'SWARMBRIDGE_PLUGIN_DATA': str(self.data)}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.profile = dict(id='codex-worker', provider='codex', role='worker',
                            profile_volume='swarm-phase0_worker-home', network='swarm-phase0_restricted',
                            proxy='http://proxy:3128')
        self.helpers = setup.bundled_config(ROOT)
        self.helpers.private_directory = self.private
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)

    @staticmethod
    def private(path):
        path = Path(path)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_configure_requires_root_and_preserves_service_settings(self):
        with patch.object(setup, 'bundled_config', return_value=self.helpers), \
                patch.object(setup.subprocess, 'run') as run:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                setup.main(['--configure', '--configure-only'])
            setup.main(['--configure', '--configure-only', '--allowed-root', str(self.base)])
            service_file = self.data / 'service' / 'settings.json'
            original = service_file.read_bytes()
            config = json.loads(original)
            self.assertEqual(config['allowed_repo_roots'], [str(self.base.resolve())])
            self.assertEqual(config['image'], 'swarmbridge-worker:local')
            self.assertEqual(config['profiles'][0]['profile_volume'], 'swarm-phase0_coordinator-home')
            alternate = self.base / 'other'
            alternate.mkdir()
            setup.main(['--configure', '--configure-only', '--allowed-root', str(alternate)])
            self.assertEqual(service_file.read_bytes(), original)
            run.assert_not_called()
            plugin = json.loads((self.data / 'settings.json').read_text())
            self.assertEqual(plugin['service_home'], str(self.data / 'service'))

    def test_plan_has_no_writes_pip_or_docker(self):
        with patch.object(setup.subprocess, 'run') as run, patch.object(setup.venv, 'EnvBuilder') as builder:
            setup.main(['--configure', '--allowed-root', str(self.base), '--plan'])
            run.assert_not_called()
            builder.assert_not_called()
            self.assertFalse(self.data.exists())

    def test_install_isolated_venv_and_pip_only_explicit(self):
        with patch.object(setup, 'bundled_config', return_value=self.helpers), \
                patch.object(setup.venv, 'EnvBuilder') as builder, \
                patch.object(setup.subprocess, 'run') as run:
            setup.main(['--offline', '--wheelhouse', str(self.base)])
            builder.assert_called_once_with(with_pip=True, system_site_packages=False)
            command = run.call_args.args[0]
            self.assertIn('-I', command)
            self.assertIn('--isolated', command)
            self.assertIn('--no-index', command)
            self.assertIn('--find-links', command)
            self.assertEqual(command[0], str(self.data / 'venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')))

    def test_runtime_commands_start_proxies_only_and_preserve_bootstraps(self):
        commands = setup.runtime_commands(ROOT)
        self.assertEqual(commands[0][-1], str(ROOT / 'runtime' / 'base'))
        self.assertIn('swarmbridge-worker:local', commands[1])
        self.assertEqual(commands[2][-4:], ['proxy', 'gemini-proxy', 'coordinator-proxy', 'verifier-proxy'])
        self.assertIn('--no-deps', commands[2])
        self.assertEqual(commands[3][-3:], ['worker', 'gemini', 'coordinator'])
        self.assertIn('create', commands[3])
        self.assertIn('--no-recreate', commands[3])
        self.assertTrue(all('start' not in command for command in commands))

    def test_atomic_service_create_refuses_overwrite(self):
        path = self.base / 'settings.json'
        setup.write_json(path, {'original': True}, overwrite=False)
        with self.assertRaises(FileExistsError):
            setup.write_json(path, {'changed': True}, overwrite=False)
        self.assertEqual(json.loads(path.read_text()), {'original': True})
        self.assertEqual(list(self.base.glob('*.new')), [])

    def info(self, *, running=False, app='swarmbridge-onboard', nonce='session'):
        return {'Name': '/' + onboard.profile_name(self.profile),
                'Config': {'Labels': {'app': app, 'profile': self.profile['id'],
                                      'volume': self.profile['profile_volume'], 'onboard_session': nonce}},
                'Mounts': [{'Type': 'volume', 'Name': self.profile['profile_volume'], 'Destination': '/home/node'}],
                'State': {'Running': running, 'Pid': 55 if running else 0}}

    def test_active_profile_refuses_before_create(self):
        with patch.object(onboard, 'running_users', return_value=['active']), patch.object(onboard, 'docker') as docker:
            with self.assertRaises(onboard.OnboardError):
                onboard.create_sandbox(self.profile)
            docker.assert_not_called()

    def test_noninternal_network_and_atomic_name_conflict_fail_closed(self):
        with patch.object(onboard, 'running_users', return_value=[]), patch.object(onboard, 'docker') as docker:
            docker.return_value = SimpleNamespace(stdout=b'[{"Internal": false}]')
            with self.assertRaises(onboard.OnboardError):
                onboard.create_sandbox(self.profile)
            self.assertEqual(docker.call_count, 1)
        with patch.object(onboard, 'running_users', return_value=[]), \
                patch.object(onboard, 'cleanup') as cleanup, patch.object(onboard, 'docker') as docker:
            docker.side_effect = [SimpleNamespace(stdout=b'[{"Internal": true}]'),
                                  SimpleNamespace(stdout=b'[]'), onboard.OnboardError('name reserved')]
            with self.assertRaises(onboard.OnboardError):
                onboard.create_sandbox(self.profile)
            cleanup.assert_not_called()

    def test_destination_check_and_transfer_do_not_overwrite(self):
        with patch.object(onboard, 'docker') as docker:
            onboard.require_empty_auth('cid', 'codex')
            self.assertEqual(docker.call_args.args[-1], onboard.CODEX_AUTH)
            self.assertIn('not os.path.lexists', docker.call_args.args[-2])
            self.assertIn('islink', docker.call_args.args[-2])

    def test_atomic_name_sandbox_no_host_mounts_and_recheck(self):
        calls = []
        def docker(*args, **kwargs):
            calls.append(args)
            if args[:2] == ('network', 'inspect'):
                return SimpleNamespace(stdout=b'[{"Internal": true}]')
            return SimpleNamespace(stdout=b'cid')
        with patch.object(onboard, 'docker', side_effect=docker), \
                patch.object(onboard, 'running_users', return_value=[]), \
                patch.object(onboard, 'owned_container', return_value=self.info()):
            target, nonce = onboard.create_sandbox(self.profile)
        command = next(c for c in calls if c[0] == 'create')
        self.assertEqual(command[command.index('--name') + 1], onboard.profile_name(self.profile))
        self.assertIn('--read-only', command)
        self.assertIn('--cap-drop', command)
        self.assertIn('no-new-privileges:true', command)
        self.assertIn('type=volume,src=swarm-phase0_worker-home,dst=/home/node', command)
        self.assertFalse(any('type=bind' in part or 'docker.sock' in part for part in command))
        self.assertNotIn('--publish', command)
        self.assertIn(('start', 'cid'), calls)
        self.assertEqual(target, 'cid')

    def test_admission_race_cleans_owned_new_container_without_start(self):
        with patch.object(onboard, 'running_users', side_effect=[[], ['racing-worker']]), \
                patch.object(onboard, 'owned_container'), patch.object(onboard, 'cleanup') as cleanup, \
                patch.object(onboard, 'docker') as docker:
            docker.side_effect = [SimpleNamespace(stdout=b'[{"Internal": true}]'),
                                  SimpleNamespace(stdout=b'[]'), SimpleNamespace(stdout=b'cid')]
            with self.assertRaises(onboard.OnboardError):
                onboard.create_sandbox(self.profile)
            self.assertFalse(any(c.args[0] == 'start' for c in docker.call_args_list))
            cleanup.assert_called_once()

    def test_cleanup_never_touches_scheduler_or_unverified_running_container(self):
        with patch.object(onboard, 'inspect_container', return_value=self.info(app='swarmbridge')), \
                patch.object(onboard, 'docker') as docker:
            with self.assertRaises(onboard.OnboardError):
                onboard.cleanup(self.profile, 'cid')
            docker.assert_not_called()
        with patch.object(onboard, 'inspect_container', return_value=self.info(running=True)), \
                patch.object(onboard, 'docker') as docker:
            with self.assertRaises(onboard.OnboardError):
                onboard.cleanup(self.profile, 'cid')
            self.assertEqual(docker.call_count, 1)
            self.assertEqual(docker.call_args.args[:2], ('stop', '--time'))
        with patch.object(onboard, 'inspect_container', side_effect=[self.info(running=True), self.info()]), \
                patch.object(onboard, 'docker') as docker:
            onboard.cleanup(self.profile, 'cid', 'session')
            self.assertEqual(docker.call_args.args, ('rm', 'cid'))

    def test_destination_auth_refused_before_host_login(self):
        self.helpers.load_config = lambda home: {'profiles': [self.profile]}
        with patch.object(onboard, 'bundled_config', return_value=self.helpers), \
                patch.object(onboard, 'create_sandbox', return_value=('cid', 'session')), \
                patch.object(onboard, 'require_empty_auth', side_effect=onboard.OnboardError('exists')), \
                patch.object(onboard, 'codex_login') as login, patch.object(onboard, 'cleanup') as cleanup:
            with self.assertRaises(onboard.OnboardError):
                onboard.main(['codex-worker'])
            login.assert_not_called()
            cleanup.assert_called_once_with(self.profile, 'cid', 'session')

    def test_codex_reads_only_fresh_file_transfers_stdin_and_removes_it(self):
        desktop = self.base / 'desktop'
        desktop.mkdir()
        (desktop / 'auth.json').write_text('untouched-synthetic-desktop')
        visited = []
        source_paths = []
        actual_fresh = onboard.fresh_auth
        def read_fresh(path):
            source_paths.append(path)
            self.assertTrue(path.is_relative_to(self.data / 'onboarding'))
            return actual_fresh(path)
        def login(command, **kwargs):
            home = Path(kwargs['env']['CODEX_HOME'])
            visited.append(home)
            self.assertNotEqual(home, desktop)
            self.assertEqual(command[-1], 'login')
            self.assertNotIn('--device-auth', command)
            self.assertEqual(kwargs['env']['OTEL_SDK_DISABLED'], 'true')
            self.assertNotIn('OPENAI_API_KEY', kwargs['env'])
            self.assertEqual(Path(kwargs['cwd']).parent, home.parent)
            (home / 'auth.json').write_text(json.dumps({'auth_mode': 'chatgpt',
                                                       'tokens': {'access_token': 'synthetic', 'refresh_token': 'synthetic'}}))
            return SimpleNamespace(returncode=0)
        with patch.dict(os.environ, {'CODEX_HOME': str(desktop), 'OPENAI_API_KEY': 'synthetic'}), \
                patch.object(onboard, 'codex_command', return_value=['fixture-codex']), \
                patch.object(onboard, 'fresh_auth', side_effect=read_fresh), \
                patch.object(onboard.subprocess, 'run', side_effect=login), \
                patch.object(onboard, 'docker') as docker:
            onboard.codex_login('cid', self.data, self.helpers)
            onboard.codex_login('cid2', self.data, self.helpers)
            self.assertNotEqual(visited[0], visited[1])
            for call in docker.call_args_list:
                self.assertIn('-i', call.args)
                self.assertIn('node', call.args)
                self.assertIn(b'synthetic', call.kwargs['input'])
                self.assertIn('O_EXCL', call.args[-1])
                self.assertIn('0o600', call.args[-1])
        self.assertTrue(all(not path.exists() for path in source_paths))
        self.assertEqual((desktop / 'auth.json').read_text(), 'untouched-synthetic-desktop')

    def test_failed_codex_login_still_removes_only_fresh_auth(self):
        created = []
        def fail(command, **kwargs):
            auth = Path(kwargs['env']['CODEX_HOME']) / 'auth.json'
            auth.write_text('synthetic-failed-login')
            created.append(auth)
            return SimpleNamespace(returncode=1)
        with patch.object(onboard, 'codex_command', return_value=['fixture']), \
                patch.object(onboard.subprocess, 'run', side_effect=fail), patch.object(onboard, 'docker') as docker:
            with self.assertRaises(onboard.OnboardError):
                onboard.codex_login('cid', self.data, self.helpers)
            docker.assert_not_called()
        self.assertFalse(created[0].exists())

    def test_windows_npm_shim_uses_node_without_shell(self):
        shim = self.base / 'codex.cmd'
        shim.touch()
        entry = self.base / 'node_modules' / '@openai' / 'codex' / 'bin' / 'codex.js'
        entry.parent.mkdir(parents=True)
        entry.touch()
        with patch.object(onboard.shutil, 'which', return_value='fixture-node'):
            self.assertEqual(onboard.codex_command(shim), ['fixture-node', str(entry)])

    def test_gemini_is_interactive_no_automatic_consent_or_model_prompt(self):
        profile = dict(self.profile, id='gemini-worker', provider='gemini')
        self.helpers.load_config = lambda home: {'profiles': [profile]}
        with patch.object(onboard, 'bundled_config', return_value=self.helpers), \
                patch.object(onboard, 'create_sandbox', return_value=('cid', 'session')), \
                patch.object(onboard, 'require_empty_auth'), patch.object(onboard, 'cleanup') as cleanup, \
                patch.object(onboard, 'docker') as docker:
            onboard.main(['gemini-worker'])
            docker.assert_called_once_with('exec', '-it', '--user', 'node', 'cid', 'agy', interactive=True)
            cleanup.assert_called_once()


if __name__ == '__main__':
    unittest.main()
