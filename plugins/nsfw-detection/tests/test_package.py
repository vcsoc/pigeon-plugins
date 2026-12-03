"""Exercise the catalogue inventory as a clean installation, with no model or dependencies."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = "nsfw-detection"


class PackageTests(unittest.TestCase):
    def test_clean_catalogue_install(self):
        index = json.loads((ROOT / "index.json").read_text())
        entry, = (entry for entry in index["plugins"] if entry["id"] == PLUGIN)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            install = root / "plugins" / PLUGIN
            for file in entry["files"]:
                source = ROOT / entry["path"] / file["path"]
                payload = source.read_bytes()
                self.assertEqual(len(payload), file["bytes"], file["path"])
                self.assertEqual(hashlib.sha256(payload).hexdigest(), file["sha256"], file["path"])
                target = install / file["path"]
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                if file.get("executable"):
                    target.chmod(0o755)

            data = root / "empty-data"
            env = {"PATH": os.defpath, "PIGEON_PLUGIN_DATA": str(data)}

            def launch(command, messages=(), check=True):
                return subprocess.run([str(install / "run"), command], cwd=root, env=env,
                                      input="".join(json.dumps({"v": 2, **msg}) + "\n" for msg in messages),
                                      capture_output=True, text=True, timeout=10, check=check)

            launch("--setup")
            self.assertEqual(launch("--version").stdout.strip(), entry["version"])
            health = json.loads(launch("--health").stdout)
            self.assertTrue(health["ready"])
            self.assertFalse(health["modelVerified"])
            self.assertNotEqual(launch("--self-test", check=False).returncode, 0)
            messages = ({"t": "hello"}, {"t": "ping", "id": "probe"},
                        {"t": "command", "command": "analyze", "context": {"ids": ["asset"]}},
                        {"t": "shutdown"})
            ready, pong, consent = map(json.loads, launch("--plugin", messages).stdout.splitlines())
            self.assertEqual(ready, {"v": 2, "t": "ready", "plugin": {"id": PLUGIN,
                             "version": entry["version"]}, "protocol": 2})
            self.assertEqual(pong, {"v": 2, "t": "pong", "id": "probe"})
            self.assertEqual(consent["method"], "window.open_modal")
            self.assertEqual(consent["params"]["contribution"], "consent")
            self.assertRegex(consent["params"]["instance"], rf"^{PLUGIN}/consent#[0-9a-f]+$")
            launch("--uninstall")
            self.assertFalse(data.exists(), "an unconfirmed installation must not create model data")
