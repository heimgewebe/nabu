"""Nabu package deployment tests: no real services, accounts, or devices."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

import yaml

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

    def test_pinned_release_additional_files_are_from_exact_store_source(self):
        store, source, descriptor = self.pinned_fixture()
        component = source / "nixos/system/nabu"
        (component / nabu.GRAMMAR).parent.mkdir()
        (component / nabu.GRAMMAR).write_bytes(b"versioned grammar")
        commit, result = nabu.load_pinned_release(
            descriptor, store_root=store, additional_files=nabu.SURFACE_FILES)
        self.assertEqual(commit, COMMIT)
        self.assertEqual(result[nabu.GRAMMAR], b"versioned grammar")
        self.assertIsNone(result[nabu.HANDLERS])
        self.assertEqual({name: result[name] for name in nabu.FILES}, self.release)

    def test_pinned_release_rejects_symlink_additional_directory(self):
        store, source, descriptor = self.pinned_fixture()
        component = source / "nixos/system/nabu"
        (component / "assist_profile").symlink_to(self.target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink in additional release path"):
            nabu.load_pinned_release(
                descriptor, store_root=store, additional_files=nabu.SURFACE_FILES)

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
        for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES + nabu.SERVICE_FILES:
            (component / name).unlink()
        _, release = nabu.load_pinned_release(descriptor, store_root=store)
        self.assertTrue(all(release[name] is None for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES + nabu.SERVICE_FILES))
        private = self.target.parent / "private-turns.sqlite3"
        private.write_bytes(b"synthetic data")
        self.release = release
        result = self.apply()
        self.assertEqual(result["status"], "applied")
        self.assertTrue(all(not (self.target / name).exists() for name in nabu.MEMORY_FILES + nabu.FAMILY_FILES + nabu.SERVICE_FILES))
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

    def test_service_descriptions_required_for_new_release_and_legacy_valid(self):
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.4.0"}\n'
        self.release["services.yaml"] = None
        with self.assertRaisesRegex(ValueError, "missing or empty service"):
            nabu.validate_release(self.release)
        self.release["manifest.json"] = b'{"domain":"nabu_web","version":"0.3.0"}\n'
        nabu.validate_release(self.release)

    def test_services_describe_existing_optional_actions(self):
        descriptions = yaml.safe_load(
            (MODULE.parent.parent / "nixos/system/nabu/services.yaml").read_text())
        self.assertEqual(set(descriptions), {
            "conversation_history", "conversation_briefing", "set_conversation_speaker",
            "delete_conversation_turn", "personal_memory_put", "personal_memory_search",
            "personal_memory_delete", "family_read", "family_assist",
        })
        self.assertEqual(set(descriptions["family_assist"]["fields"]),
                         {"kind", "action", "scope", "from", "days", "q", "status",
                          "responsibility", "item_id", "event_id", "revision", "operation_id",
                          "visibility", "occurrence_date", "done", "fields"})
        self.assertEqual(set(descriptions["conversation_history"]["fields"]),
                         {"start", "end", "text", "limit", "speaker_ref", "speaker_source"})
        self.assertTrue(descriptions["personal_memory_put"]["fields"]["expected_version"]["required"])
        self.assertTrue(descriptions["set_conversation_speaker"]["fields"]["speaker_ref"]["required"])
        self.assertTrue(all("description" in value for value in descriptions.values()))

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



class SurfaceCheckTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ha = self.root / "ha"
        self.ha.mkdir()
        self.grammar = self.ha / "custom_sentences/de/nabu_native_commands.yaml"
        self.grammar.parent.mkdir(parents=True)
        self.extension = self.root / "extension"
        self.extension.mkdir()
        self.native = self.root / "native.json"
        source = MODULE.parents[1] / "nixos/system/nabu"
        self.release = {name: (source / name).read_bytes()
                        for name in nabu.SURFACE_FILES}
        self.grammar.write_bytes(self.release[nabu.GRAMMAR])
        self.config = self.ha / "configuration.yaml"
        self.config.write_text("unrelated: !secret not_loaded\nintent_script:\n"
                               + "".join("  " + line + "\n" for line in
                                         self.release[nabu.HANDLERS].decode().splitlines()))
        for name, source_name in nabu.SENDER_FILES.items():
            (self.extension / name).write_bytes(self.release[source_name])
        (self.extension / "receipt_host.py").chmod(0o700)
        self.private_paths = [self.extension / "content.js",
                              self.ha / ".nabu-chatgpt-autosend.key",
                              self.ha / ".nabu-chatgpt-send-receipts.json"]
        for path in self.private_paths:
            path.write_text("synthetic private data that must not be read")
            path.chmod(0o600)
        eid = hashlib.sha256(str(self.extension.resolve()).encode()).hexdigest()[:32].translate(
            str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
        self.native.write_text(json.dumps({
            "name": "net.heimgewebe.nabu_receipt",
            "type": "stdio",
            "path": str(self.extension / "receipt_host.py"),
            "allowed_origins": ["chrome-extension://" + eid + "/"],
        }))

    def handlers(self, expected):
        import subprocess
        import sys
        if not expected:
            return {"source": "unavailable"}
        result = subprocess.run(
            [sys.executable, "-B", "-c", nabu.INTENT_PROBE, str(self.config)],
            input=expected, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            check=True, timeout=20)
        data = json.loads(result.stdout)
        self.assertNotIn("not_loaded", result.stdout.decode())
        self.assertEqual(result.stderr, b"")
        return data.get("handlers", {"intent_mapping": "unavailable"})

    def check(self):
        return nabu.check_surfaces(
            self.release, ha_root=self.ha, extension=self.extension,
            native_host=self.native, handler_probe=self.handlers)

    def test_current_surfaces_without_reading_private_artifacts(self):
        from unittest.mock import patch
        original = nabu.read_file
        before = {p: p.stat().st_mtime_ns for p in self.private_paths}
        def guard(path):
            if path in self.private_paths:
                self.fail("read-only check must not read private bytes")
            return original(path)
        with patch.object(nabu, "read_file", side_effect=guard):
            result = self.check()
        self.assertEqual(nabu.all_surface_status([], result), ("current", 0))
        self.assertEqual(set(result["native_handlers"]),
                         {"NabuStopMusic", "NabuProjectorDifferentColor",
                          "NabuPlayRadio", "NabuPlayRelaxedMusic"})
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.private_paths})

    def test_missing_handler_grammar_and_stale_sender_are_not_current(self):
        self.grammar.unlink()
        self.config.write_text("intent_script:\n  NabuPlayRadio:\n    action: incorrect\n")
        (self.extension / "background.js").write_bytes(b"old version")
        report = self.check()
        self.assertEqual(report["native_grammar"], "missing")
        self.assertEqual(report["native_handlers"]["NabuPlayRadio"], "drift")
        self.assertEqual(report["native_handlers"]["NabuPlayRelaxedMusic"], "missing")
        self.assertEqual(report["sender"]["background.js"], "drift")
        self.assertEqual(nabu.all_surface_status([], report), ("drift", 1))

    def test_unknown_mapping_and_symlink_are_unavailable_not_success(self):
        self.config.write_text("intent_script: !include private.yaml\n")
        (self.extension / "background.js").unlink()
        (self.extension / "background.js").symlink_to(self.private_paths[0])
        result = self.check()
        self.assertEqual(result["native_handlers"], {"intent_mapping": "unavailable"})
        self.assertEqual(result["sender"]["background.js"], "unavailable")
        self.assertEqual(nabu.all_surface_status([], result), ("unavailable", 2))

    def test_duplicate_handler_keys_are_not_silently_accepted(self):
        self.config.write_text("intent_script:\n  NabuPlayRadio: {}\n  NabuPlayRadio: {}\n")
        self.assertEqual(self.check()["native_handlers"], {"intent_mapping": "unavailable"})

    def test_missing_source_and_wrong_native_binding_reported(self):
        self.release[nabu.GRAMMAR] = None
        self.native.write_text('{"allowed_origins":["https://example.invalid/"]}')
        report = self.check()
        self.assertEqual(report["native_grammar"], "unavailable")
        self.assertEqual(report["sender"]["native_host_binding"], "drift")
        self.assertEqual(nabu.all_surface_status([], report), ("unavailable", 2))

    def test_private_permissions_are_checked_without_reading_content(self):
        self.private_paths[0].chmod(0o644)
        result = self.check()
        self.assertEqual(result["sender"]["generated_content_metadata"], "drift")
        self.assertEqual(nabu.all_surface_status([], result), ("drift", 1))

    def test_package_only_cli_is_unchanged(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        package = {name: b"current" for name in nabu.FILES}
        with patch.object(nabu, "load_release", return_value=(COMMIT, package)) as load, \
             patch.object(nabu, "snapshot", return_value=package), \
             patch.object(nabu, "check_surfaces", side_effect=AssertionError("not a package check")), \
             redirect_stdout(StringIO()) as out:
            self.assertEqual(nabu.main(["--check", "--revision", COMMIT]), 0)
        load.assert_called_once_with(nabu.REPO, COMMIT)
        self.assertEqual(json.loads(out.getvalue())["status"], "current")
        self.assertNotIn("surface_checks", json.loads(out.getvalue()))

    def test_all_surface_cli_reports_scope_and_drift_exit(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest.mock import patch
        package = {name: b"current" for name in nabu.FILES}
        report = self.check()
        report["sender"]["background.js"] = "drift"
        with patch.object(nabu, "load_release", return_value=(COMMIT, package)) as load, \
             patch.object(nabu, "snapshot", return_value=package), \
             patch.object(nabu, "check_surfaces", return_value=report), \
             redirect_stdout(StringIO()) as out:
            self.assertEqual(nabu.main(["--check-all", "--revision", COMMIT]), 1)
        load.assert_called_once_with(nabu.REPO, COMMIT, additional_files=nabu.SURFACE_FILES)
        result = json.loads(out.getvalue())
        self.assertEqual(result["component_status"], "current")
        self.assertEqual(result["status"], "drift")
        self.assertEqual(result["drift_fingerprint_scope"], "component only")
        self.assertIn("private key/content/receipt bytes", result["not_checked"])


if __name__ == "__main__":
    unittest.main()