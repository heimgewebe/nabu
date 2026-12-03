"""Nabu package deployment tests: no real services, accounts, or devices."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

MODULE = Path(__file__).resolve().parents[3] / "scripts/nabu_deploy.py"
spec = importlib.util.spec_from_file_location("nabu_deploy", MODULE)
nabu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nabu)
COMMIT = "a" * 40


class DeployTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.target = root / "nabu_web"
        self.target.mkdir()
        self.backups = root / "backups"
        self.release = {name: b"x = 1\n" for name in nabu.FILES}
        self.release["manifest.json"] = b'{"domain":"nabu_web"}\n'
        for name, content in self.release.items():
            (self.target / name).write_bytes(content)
        self.events = []

    def change(self, name="llm.py"):
        self.release[name] = b"x = 2\n"

    def fingerprint(self):
        return nabu.plan(self.target, COMMIT, self.release,
                         nabu.snapshot(self.target))["drift_fingerprint"]

    def apply(self, expected=None, smoke=None, health=None):
        return nabu.deploy(self.target, self.backups, COMMIT, self.release,
                           expected or self.fingerprint(),
                           check_active=lambda: self.events.append("active"),
                           import_smoke=smoke or (lambda: self.events.append("import")),
                           restart_service=lambda: self.events.append("restart"),
                           verify_health=health or (lambda: self.events.append("health")))

    def pinned_fixture(self):
        store = Path(self.tmp.name) / "store"
        store.mkdir()
        source = store / ("a" * 32 + "-source")
        component = source / "nixos/system/nabu"
        component.mkdir(parents=True)
        for name, value in self.release.items():
            (component / name).write_bytes(value)
        descriptor = store / ("b" * 32 + "-nabu-release.json")
        descriptor.write_text(json.dumps({"revision": COMMIT, "source": str(source)}))
        return store, source, descriptor

    def test_pinned_release_without_git_checkout(self):
        store, source, descriptor = self.pinned_fixture()
        commit, release = nabu.load_pinned_release(descriptor, store_root=store)
        self.assertEqual(commit, COMMIT)
        self.assertEqual(release, self.release)

    def test_pinned_release_rejects_nonstore_source(self):
        store, source, descriptor = self.pinned_fixture()
        descriptor.write_text(json.dumps({"revision": COMMIT, "source": str(self.target)}))
        with self.assertRaisesRegex(ValueError, "exact Nix store"):
            nabu.load_pinned_release(descriptor, store_root=store)

    def test_pinned_release_rejects_invalid_revision(self):
        store, source, descriptor = self.pinned_fixture()
        descriptor.write_text(json.dumps({"revision": "main", "source": str(source)}))
        with self.assertRaisesRegex(ValueError, "exact Git revision"):
            nabu.load_pinned_release(descriptor, store_root=store)

    def test_pinned_release_rejects_symlink_component(self):
        store, source, descriptor = self.pinned_fixture()
        component = source / "nixos/system/nabu"
        for path in component.iterdir():
            path.unlink()
        component.rmdir()
        component.symlink_to(self.target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "source directory"):
            nabu.load_pinned_release(descriptor, store_root=store)

    def test_pinned_release_rejects_missing_component_file(self):
        store, source, descriptor = self.pinned_fixture()
        (source / "nixos/system/nabu/radio.py").unlink()
        with self.assertRaisesRegex(ValueError, "missing or empty release"):
            nabu.load_pinned_release(descriptor, store_root=store)

    def test_legacy_pinned_release_and_rollback_preserve_private_data(self):
        store, source, descriptor = self.pinned_fixture()
        component = source / "nixos/system/nabu"
        (component / "manifest.json").write_bytes(b'{"domain":"nabu_web","version":"0.1.0"}\n')
        for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES:
            (component / name).unlink()
        _, release = nabu.load_pinned_release(descriptor, store_root=store)
        self.assertTrue(all(release[name] is None for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES))
        private = self.target.parent / "private-turns.sqlite3"
        private.write_bytes(b"synthetic data")
        self.release = release
        result = self.apply()
        self.assertEqual(result["status"], "applied")
        self.assertTrue(all(not (self.target / name).exists() for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES))
        self.assertEqual(private.read_bytes(), b"synthetic data")

    def test_memory_release_missing_pair_is_rejected(self):
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.2.0"}\n'
        self.release["family_read.py"] = None
        self.release["assist_memory.py"] = None
        with self.assertRaisesRegex(ValueError, "missing or partial"):
            nabu.validate_release(self.release)
        self.release["conversation_memory.py"] = None
        with self.assertRaisesRegex(ValueError, "missing or partial"):
            nabu.validate_release(self.release)

    def test_failed_legacy_rollback_restores_memory_modules(self):
        before = nabu.snapshot(self.target)
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.1.0"}\n'
        for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES:
            self.release[name] = None
        def fail():
            raise RuntimeError("synthetic smoke failure")
        with self.assertRaisesRegex(RuntimeError, "original package restored"):
            self.apply(smoke=fail)
        self.assertEqual(nabu.snapshot(self.target), before)

    def test_family_module_required_and_legacy_memory_release_valid(self):
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.3.0"}\n'
        self.release["family_read.py"] = None
        with self.assertRaisesRegex(ValueError, "missing or empty family"):
            nabu.validate_release(self.release)
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.2.0"}\n'
        nabu.validate_release(self.release)

    def test_pinned_release_does_not_accept_revision_override(self):
        with self.assertRaises(SystemExit) as caught:
            nabu.main(["--check", "--pinned-release", "/nix/store/fake",
                       "--revision", COMMIT])
        self.assertEqual(caught.exception.code, 2)

    def test_import_smoke_requires_weather_tool(self):
        from unittest import mock
        from types import SimpleNamespace
        import sys

        # Execute the actual probe with synthetic HA modules, not a live service.
        llm = SimpleNamespace(
            LLM_API_ASSIST="assist",
            async_get_tools=lambda *_: SimpleNamespace(tools=[
                SimpleNamespace(name=name) for name in names
            ]),
        )
        names = {"nabu_web__search", "nabu_web__read_page", "nabu_web__browser",
                 "nabu_web__play_music", "nabu_web__grabowski",
                 "nabu_web__grabowski_request", "nabu_web__chatgpt"}
        components = SimpleNamespace()
        package = SimpleNamespace(llm=llm)
        components.nabu_web = package
        modules = {"custom_components": components,
                   "custom_components.nabu_web": package,
                   "custom_components.nabu_web.llm": llm}
        def execute(*argv):
            self.assertEqual(argv[-2], "-c")
            old_path = sys.path[:]
            try:
                exec(argv[-1], {})
            finally:
                sys.path[:] = old_path
        with mock.patch.dict(sys.modules, modules), mock.patch.object(nabu, "run", execute):
            with self.assertRaises(AssertionError):
                nabu.smoke()
            names.add("nabu_web__weather")
            nabu.smoke()

    def test_no_change_no_restart_or_backup(self):
        result = self.apply()
        self.assertEqual(result["status"], "already_current")
        self.assertEqual(self.events, [])
        self.assertFalse(self.backups.exists())

    def test_only_changed_files_and_private_backup(self):
        self.change()
        untouched = self.target / "radio.py"
        before = untouched.stat().st_mtime_ns
        result = self.apply()
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.events, ["active", "import", "restart", "health"])
        self.assertEqual(nabu.snapshot(self.target), self.release)
        self.assertEqual(untouched.stat().st_mtime_ns, before)
        backup = Path(result["backup"])
        self.assertEqual((backup / "llm.py").read_bytes(), b"x = 1\n")
        self.assertEqual(backup.stat().st_mode & 0o077, 0)
        self.assertEqual(json.loads((backup / "plan.json").read_text())["changed"], ["llm.py"])

    def test_stale_drift_refused_before_write(self):
        self.change()
        expected = self.fingerprint()
        (self.target / "llm.py").write_bytes(b"x = 3\n")
        with self.assertRaisesRegex(RuntimeError, "drift changed"):
            self.apply(expected)
        self.assertEqual((self.target / "llm.py").read_bytes(), b"x = 3\n")
        self.assertEqual(self.events, [])

    def test_import_failure_restores_without_restart(self):
        self.change()
        old = nabu.snapshot(self.target)
        def fail():
            raise RuntimeError("bad import")
        with self.assertRaisesRegex(RuntimeError, "original package restored"):
            self.apply(smoke=fail)
        self.assertEqual(nabu.snapshot(self.target), old)
        self.assertEqual(self.events, ["active"])

    def test_health_failure_restores_and_restarts_old(self):
        self.change()
        old = nabu.snapshot(self.target)
        def health():
            self.events.append("health")
            if self.events.count("health") == 1:
                raise RuntimeError("not ready")
        with self.assertRaisesRegex(RuntimeError, "original package restored"):
            self.apply(health=health)
        self.assertEqual(nabu.snapshot(self.target), old)
        self.assertEqual(self.events, ["active", "import", "restart", "health", "restart", "health"])

    def test_missing_file_is_created_then_removed_on_failed_import(self):
        (self.target / "llm.py").unlink()
        def fail():
            raise RuntimeError("bad import")
        with self.assertRaisesRegex(RuntimeError, "original package restored"):
            self.apply(smoke=fail)
        self.assertFalse((self.target / "llm.py").exists())

    def test_symlink_target_rejected(self):
        (self.target / "llm.py").unlink()
        (self.target / "llm.py").symlink_to(self.target / "radio.py")
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            self.fingerprint()

    def test_invalid_source_rejected_without_writes(self):
        self.release["llm.py"] = b"def ("
        with self.assertRaises(SyntaxError):
            self.apply()
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
