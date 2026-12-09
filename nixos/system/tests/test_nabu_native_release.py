"""Check the real Nix package in a disposable HOME, never the active HA."""
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


PACKAGE = os.environ.get("NABU_NATIVE_PACKAGE")


@unittest.skipUnless(PACKAGE, "native package check runs under nix flake check")
class NativeReleaseTests(unittest.TestCase):
    def setUp(self):
        self.package = Path(PACKAGE)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.env = dict(os.environ, HOME=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / ".config"),
                        XDG_STATE_HOME=str(self.home / ".local/state"))
        self.descriptor = self.package / "share/nabu/release.json"
        self.release = json.loads(self.descriptor.read_text())
        self.source = Path(self.release["source"])
        self.ha = self.home / ".local/share/heimgewebe/home-assistant"

    def run_tool(self, name, *args):
        return subprocess.run([str(self.package / "bin" / name), *args],
                              env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, timeout=30)

    def test_exact_immutable_identity(self):
        self.assertRegex(self.release["revision"], r"^[0-9a-f]{40}$")
        self.assertEqual(self.release["revision"], os.environ["NABU_NATIVE_REVISION"])
        self.assertEqual(self.source.parent, Path("/nix/store"))
        self.assertEqual(self.descriptor.resolve().parent, Path("/nix/store"))
        self.assertEqual((self.package / "share/nabu/source").resolve(), self.source)

    def test_existing_deploy_and_noop_apply(self):
        target = self.ha / "custom_components/nabu_web"
        target.mkdir(parents=True)
        deployment = runpy.run_path(str(self.source / "scripts/nabu_deploy.py"))
        for name in deployment["FILES"]:
            shutil.copyfile(self.source / "nixos/system/nabu" / name, target / name)
        checked = self.run_tool("nabu-deploy", "--check")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        result = json.loads(checked.stdout)
        self.assertEqual(result["revision"], self.release["revision"])
        self.assertEqual(result["status"], "current")
        applied = self.run_tool("nabu-deploy", "--apply", "--expect-drift",
                                result["drift_fingerprint"])
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(applied.stdout)["status"], "already_current")
        refused = self.run_tool("nabu-deploy", "--check", "--revision", "HEAD")
        self.assertEqual(refused.returncode, 2)
        self.assertIn("--check-all", self.run_tool("nabu-deploy", "--help").stdout)

    def test_sender_keeps_existing_private_identity(self):
        self.assertEqual(self.run_tool("nabu-install-sender", "--unknown").returncode, 2)
        self.assertFalse(self.ha.exists())
        first = self.run_tool("nabu-install-sender")
        self.assertEqual(first.returncode, 0, first.stderr)
        key = self.ha / ".nabu-chatgpt-autosend.key"
        before = key.read_bytes()
        self.assertRegex(before, rb"^[a-f0-9]{64}\n$")
        second = self.run_tool("nabu-install-sender")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(key.read_bytes(), before)
        self.assertEqual(key.stat().st_mode & 0o077, 0)

    def test_eval_is_from_same_source_and_offline(self):
        result = self.run_tool("nabu-eval", "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip())


if __name__ == "__main__":
    unittest.main()
