"""Synthetic config-only installation tests. No real Codex profile is accessed."""
import hashlib
import json
from pathlib import Path
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from install_local import install


class InstallTests(unittest.TestCase):
    def test_preserves_config_and_never_reads_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            home,marketplace = root/'codex',root/'marketplace'
            home.mkdir()
            original = b'model = "preserved-model"\r\n[plugins."other@catalog"]\r\nenabled = false\r\n'
            (home/'config.toml').write_bytes(original)
            auth = home/'auth.json'
            auth.write_text('SYNTHETIC AUTH MUST NOT BE READ')
            source = marketplace/'plugins'/'swarmbridge'
            source.mkdir(parents=True)
            manifest = source/'plugin.json'
            manifest.write_text(json.dumps({'name':'swarmbridge','version':'0.1.0'}))
            (source/'SOURCE-SHA256.json').write_text(json.dumps({
                'plugin.json':hashlib.sha256(manifest.read_bytes()).hexdigest()}))
            original_read_bytes,original_read_text = Path.read_bytes,Path.read_text
            def guarded_bytes(path,*args,**kwargs):
                if path.name=='auth.json':
                    raise AssertionError('Credential read attempted')
                return original_read_bytes(path,*args,**kwargs)
            def guarded_text(path,*args,**kwargs):
                if path.name=='auth.json':
                    raise AssertionError('Credential read attempted')
                return original_read_text(path,*args,**kwargs)
            with patch.object(Path,'read_bytes',guarded_bytes),patch.object(Path,'read_text',guarded_text):
                result = install(home,marketplace)
            self.assertTrue(result['installed'])
            self.assertTrue((home/'config.toml').read_bytes().startswith(original))
            config = tomllib.loads((home/'config.toml').read_text())
            self.assertFalse(config['plugins']['other@catalog']['enabled'])
            self.assertTrue(config['plugins']['swarmbridge@swarmbridge-local']['enabled'])
            self.assertEqual(auth.read_text(),'SYNTHETIC AUTH MUST NOT BE READ')
            with self.assertRaises(RuntimeError):
                install(home,marketplace)


if __name__=='__main__':
    unittest.main()
