"""Synthetic portable release fixtures; never reads an existing profile or builds Docker."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

SPEC = importlib.util.spec_from_file_location('packager', Path(__file__).with_name('package.py'))
PACKAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGE)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.project = Path(self.directory.name)
        self.plugin = self.project / 'plugin'
        for name in PACKAGE.ROOT_FILES:
            self.write('plugin/' + name, '{}' if name.endswith('.json') else '# fixture\n')
        self.write('plugin/plugin.json', json.dumps({'name': 'swarmbridge', 'version': '0.1.1'}))
        self.write('plugin/.codex-plugin/plugin.json', json.dumps({'name': 'swarmbridge', 'version': '0.1.1'}))
        self.write('src/swarmbridge/__init__.py', '__version__="0.1.1"\n')
        self.write('src/swarmbridge/worker.py', '# worker fixture\n')
        self.write('pyproject.toml', '[project]\nname="fixture"\nversion="0.1.1"\n')
        self.write('phase0/Dockerfile', 'FROM fixture\nCOPY vendor/agy-linux-amd64.json /opt/manifest.json\n'
                   'COPY profile_lease.py probe.py /opt/phase0/\nCOPY squid.conf /etc/squid.conf\n')
        self.write('phase0/vendor/agy-linux-amd64.json', '{"version":"fixture"}\n')
        self.write('phase0/profile_lease.py', '# helper\n')
        self.write('phase0/probe.py', '# probe\n')
        self.write('phase0/squid.conf', '# restricted proxy fixture\n')
        self.write('phase0/compose.yaml', 'name: swarm-phase0\nservices:\n  proxy:\n    build: .\n')
        self.write('phase1/Dockerfile', 'FROM swarm-phase0:local\n'
                   'COPY src/swarmbridge/worker.py /opt/swarmbridge/worker.py\n')

    def write(self, name, text):
        target = self.project / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        return target

    def build(self, name='output.zip', **kwargs):
        return PACKAGE.build_package(self.project, self.project / name, **kwargs)

    def test_extracted_zip_has_complete_runtime_without_repo_or_secrets(self):
        for name in ('.runtime/credential.json', '.venv/private', 'phase0/results/token.json',
                     'phase0/vendor/agy-install.sh', 'src/swarmbridge/__pycache__/secret.pyc',
                     'plugin/local-marketplace/plugins/swarmbridge/local-config.json'):
            self.write(name, 'SYNTHETIC-SECRET-MUST-NOT-BE-PACKAGED')
        result = self.build()
        self.assertIsNone(result['marketplace'])
        with zipfile.ZipFile(result['archive']) as archive:
            names = archive.namelist()
            for required in ('onboard.py', 'setup.py', 'launch.py', 'skills/swarmbridge/SKILL.md',
                             'server/src/swarmbridge/worker.py', 'server/pyproject.toml',
                             'runtime/base/Dockerfile', 'runtime/base/squid.conf',
                             'runtime/base/vendor/agy-linux-amd64.json', 'runtime/base/probe.py',
                             'runtime/base/profile_lease.py', 'runtime/compose.yaml',
                             'runtime/worker.Dockerfile', 'runtime/worker.Dockerfile.dockerignore'):
                self.assertIn(required, names)
            self.assertFalse(any('local-config' in name or '.runtime' in name or '__pycache__' in name for name in names))
            self.assertFalse(any(b'SYNTHETIC-SECRET' in archive.read(name) for name in names))
            extracted = self.project / 'extracted'
            archive.extractall(extracted)
        self.assertIn('build: ./base', (extracted / 'runtime/compose.yaml').read_text())
        base = extracted / 'runtime/base'
        for source in PACKAGE.copy_sources((base / 'Dockerfile').read_text()):
            self.assertTrue((base / source).is_file(), source)
        worker = (extracted / 'runtime/worker.Dockerfile').read_text()
        self.assertIn('COPY server/src/swarmbridge/worker.py ', worker)
        for source in PACKAGE.copy_sources(worker):
            self.assertTrue((extracted / source).is_file(), source)
        hashes = json.loads((extracted / 'SOURCE-SHA256.json').read_text())
        for name, digest in hashes.items():
            self.assertEqual(hashlib.sha256((extracted / name).read_bytes()).hexdigest(), digest)

    def test_repeat_build_is_byte_identical_and_writes_release_checksum(self):
        checksum = self.project / 'release.sha256'
        one = self.build('first.zip', sha256=checksum)
        two = self.build('second.zip')
        self.assertEqual(one['sha256'], two['sha256'])
        self.assertEqual((self.project / 'first.zip').read_bytes(), (self.project / 'second.zip').read_bytes())
        self.assertEqual(checksum.read_text(), one['sha256'] + '  first.zip\n')
        with zipfile.ZipFile(one['archive']) as archive:
            self.assertEqual(archive.namelist(), sorted(archive.namelist()))
            self.assertTrue(all(info.date_time == PACKAGE.ZIP_TIMESTAMP for info in archive.infolist()))

    def test_windows_crlf_and_linux_lf_inputs_produce_identical_release(self):
        linux = self.build('linux.zip')
        original_inputs = ([self.plugin / name for name in PACKAGE.ROOT_FILES]
            + list((self.project / 'src/swarmbridge').glob('*.py'))
            + [self.project / 'pyproject.toml', self.project / 'phase1/Dockerfile']
            + [path for path in (self.project / 'phase0').rglob('*') if path.is_file()])
        for path in original_inputs:
            path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
        windows = self.build('windows.zip')
        self.assertEqual(linux['sha256'], windows['sha256'])
        self.assertEqual((self.project / 'linux.zip').read_bytes(), (self.project / 'windows.zip').read_bytes())
        self.assertNotIn(b'\r\n', (self.plugin / 'runtime/base/Dockerfile').read_bytes())

    def test_root_machine_config_refused_and_existing_local_copy_untouched(self):
        local = self.write('plugin/local-marketplace/plugins/swarmbridge/local-config.json', 'existing-local')
        self.build()
        self.assertEqual(local.read_text(), 'existing-local')
        self.write('plugin/local-config.json', '{"service_home":"private machine path"}')
        with self.assertRaisesRegex(PACKAGE.PackageError, 'machine-local'):
            self.build()

    def test_local_variant_is_opt_in_and_machine_paths_stay_outside_zip(self):
        result = self.build(local_service_home=self.project / '.runtime/service')
        local = Path(result['marketplace']) / 'plugins/swarmbridge/local-config.json'
        self.assertEqual(json.loads(local.read_text())['service_home'], str((self.project / '.runtime/service').resolve()))
        with zipfile.ZipFile(result['archive']) as archive:
            self.assertNotIn('local-config.json', archive.namelist())

    def test_unknown_missing_and_broad_docker_inputs_fail_closed(self):
        original = (self.project / 'phase0/Dockerfile').read_text()
        for instruction in ('COPY . /opt/all\n', 'COPY ../secret /opt/secret\n',
                            'COPY *.py /opt/helpers\n', 'COPY unknown.py /opt/unknown\n'):
            self.write('phase0/Dockerfile', original + instruction)
            with self.assertRaises(PACKAGE.PackageError):
                self.build()
        self.write('phase0/Dockerfile', original)
        (self.project / 'phase0/probe.py').unlink()
        with self.assertRaisesRegex(PACKAGE.PackageError, 'Missing required'):
            self.build()

    def test_stale_owned_generated_file_removed(self):
        self.build()
        stale = self.write('plugin/server/src/swarmbridge/old.py', '# stale\n')
        manifest_path = self.plugin / 'SOURCE-SHA256.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['server/src/swarmbridge/old.py'] = hashlib.sha256(stale.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        self.build()
        self.assertFalse(stale.exists())

    def test_previous_manifest_cannot_delete_unrelated_plugin_file(self):
        self.write('plugin/SOURCE-SHA256.json', json.dumps({'runtime/../setup.py': 'malicious'}))
        setup = self.plugin / 'setup.py'
        original = setup.read_bytes()
        with self.assertRaisesRegex(PACKAGE.PackageError, 'Unsafe previous'):
            self.build()
        self.assertEqual(setup.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
