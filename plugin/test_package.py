"""Synthetic packaging fixtures only; no existing home/configuration is read."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


class PackageTests(unittest.TestCase):
    def test_archive_and_marketplace_exclude_runtime(self):
        script = Path(__file__).resolve().with_name('package.py')
        spec = importlib.util.spec_from_file_location('packager',script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin = root/'plugin'
            plugin.mkdir()
            for name in module.ROOT_FILES:
                target = plugin/name
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_text('{}' if name.endswith('.json') else '# fixture\n')
            shutil.copyfile(script,plugin/'package.py')
            source = root/'src'/'swarmbridge'
            source.mkdir(parents=True)
            (source/'__init__.py').write_text('')
            (source/'worker.py').write_text('# worker fixture\n')
            (root/'pyproject.toml').write_text('[project]\nname="fixture"\nversion="0.1.0"\n')
            for name in ('.runtime/credential.json','.venv/private','src/swarmbridge/__pycache__/secret.pyc'):
                target = root/name
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_text('SYNTHETIC-SECRET-MUST-NOT-BE-PACKAGED')
            output = root/'output.zip'
            result = subprocess.run([sys.executable,str(plugin/'package.py'),'--output',str(output)],
                                    capture_output=True,text=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr)
            with zipfile.ZipFile(output) as archive:
                names = archive.namelist()
                self.assertIn('server/src/swarmbridge/worker.py',names)
                self.assertIn('SOURCE-SHA256.json',names)
                self.assertFalse(any('runtime' in name or '__pycache__' in name or '.venv' in name for name in names))
                self.assertFalse(any(b'SYNTHETIC-SECRET' in archive.read(name) for name in names))
            catalog = json.loads((plugin/'local-marketplace/.agents/plugins/marketplace.json').read_text())
            self.assertEqual(catalog['plugins'][0]['source']['path'],'./plugins/swarmbridge')


if __name__=='__main__':
    unittest.main()
