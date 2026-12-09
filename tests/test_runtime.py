import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

from swarmbridge import runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.discovery = dict(protocol=1, pid=os.getpid(), port=4567,
                              token="fixture-token-" * 4, instance="fixture-instance")

    def write_discovery(self, data):
        (self.home / "service.json").write_text(json.dumps(data), encoding="utf-8")

    def test_discovery_validation_derives_local_url(self):
        self.assertIsNone(runtime.read_discovery(self.home))
        for data in ({}, [], dict(self.discovery, protocol=2), dict(self.discovery, port=True),
                     dict(self.discovery, port=65536), dict(self.discovery, pid=0),
                     dict(self.discovery, token="short"), dict(self.discovery, instance=None)):
            self.write_discovery(data)
            self.assertIsNone(runtime.read_discovery(self.home))
        self.write_discovery(dict(self.discovery, url="https://evil.invalid", instance_id="wrong"))
        data = runtime.read_discovery(self.home)
        self.assertEqual(data["url"], "http://127.0.0.1:4567")
        self.assertEqual(data["instance_id"], self.discovery["instance"])
        (self.home / "service.json").write_text("{invalid", encoding="utf-8")
        self.assertIsNone(runtime.read_discovery(self.home))

    def test_probe_checks_authenticated_identity_and_ignores_proxy_environment(self):
        response = MagicMock()
        response.json.return_value = {k: self.discovery[k] for k in ("protocol", "pid", "instance")}
        with patch.object(runtime.httpx, "Client") as factory:
            factory.return_value.__enter__.return_value.get.return_value = response
            self.assertTrue(runtime.probe(self.discovery))
            factory.assert_called_once_with(trust_env=False, timeout=1.0)
            factory.return_value.__enter__.return_value.get.assert_called_once_with(
                "http://127.0.0.1:4567/health", headers={"Authorization": "Bearer " + self.discovery["token"]})
            for key, value in (("instance", "stale"), ("pid", -1), ("protocol", 2)):
                response.json.return_value = dict(self.discovery, **{key: value})
                self.assertFalse(runtime.probe(self.discovery))
            response.raise_for_status.side_effect = httpx.ConnectError("fixture offline")
            self.assertFalse(runtime.probe(self.discovery))
        self.assertFalse(runtime.probe(None))

    def test_os_lock_excludes_another_process_and_releases(self):
        code = ("import sys\nfrom swarmbridge.runtime import service_lock\n"
                "try:\n with service_lock(sys.argv[1]): pass\n"
                "except OSError: sys.exit(3)\n")
        with runtime.service_lock(self.home):
            result = subprocess.run([sys.executable, "-c", code, str(self.home)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 3, result.stderr.decode(errors="replace"))
        result = subprocess.run([sys.executable, "-c", code, str(self.home)],
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_ensure_reuses_only_verified_service_or_spawns_fixed_module(self):
        self.write_discovery(self.discovery)
        with patch.object(runtime, "private_directory", return_value=self.home), \
                patch.object(runtime, "probe", return_value=True), \
                patch.object(runtime.subprocess, "Popen") as spawn:
            result = runtime.ensure_service(self.home)
            self.assertEqual(result["instance_id"], "fixture-instance")
            spawn.assert_not_called()
        with patch.object(runtime, "private_directory", return_value=self.home), \
                patch.object(runtime, "probe", side_effect=[False, True]), \
                patch.object(runtime, "load_config") as load, \
                patch.object(runtime.subprocess, "Popen") as spawn:
            runtime.ensure_service(self.home)
            load.assert_called_once_with(self.home)
            args, kwargs = spawn.call_args
            self.assertEqual(args[0], [sys.executable, "-m", "swarmbridge.runtime", "serve", "--home", str(self.home)])
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            if os.name == "nt":
                self.assertTrue(kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)
        with patch.object(runtime, "private_directory", return_value=self.home), \
                patch.object(runtime, "probe", return_value=False), \
                patch.object(runtime, "load_config", side_effect=RuntimeError("invalid settings")), \
                patch.object(runtime.subprocess, "Popen") as spawn:
            with self.assertRaises(RuntimeError):
                runtime.ensure_service(self.home)
            spawn.assert_not_called()
