"""Offline tests for local, scoped transcript storage."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import sqlite3
from contextlib import closing
import unittest

spec = importlib.util.spec_from_file_location(
    "nabu_conversation_memory",
    Path(__file__).resolve().parents[1] / "nabu" / "conversation_memory.py",
)
memory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(memory)


class ConversationMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "dialog.sqlite3"
        self.store = memory.ConversationMemory(self.path)
        self.when = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)

    def put(self, **kw):
        values = dict(owner="owner-A", turn_id="turn-1", conversation_id="dialog-1",
                      occurred_at=self.when, input_text="Hallo NABU",
                      response_text="Guten Morgen", status="completed")
        values.update(kw)
        return self.store.record(**values)

    def read(self, owner="owner-A", **kw):
        values = dict(owner=owner, start=self.when - timedelta(days=1),
                      end=self.when + timedelta(days=1))
        values.update(kw)
        return self.store.search(**values)

    def test_roundtrip_reopen_and_idempotency(self):
        self.assertTrue(self.put())
        self.store = memory.ConversationMemory(self.path)
        self.assertFalse(self.put())
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.read()[0]["response_text"], "Guten Morgen")
        with self.assertRaises(ValueError):
            self.put(response_text="Changed")

    def test_owner_isolation_for_reads_writes_and_delete(self):
        self.put()
        self.assertEqual(self.read("owner-B"), [])
        self.assertFalse(self.store.assign_speaker(owner="owner-B", turn_id="turn-1",
                                                    speaker_ref="person", source="corrected"))
        self.assertFalse(self.store.delete_turn(owner="owner-B", turn_id="turn-1"))
        self.put(owner="owner-B", response_text="Other")
        self.assertEqual(self.read("owner-B")[0]["response_text"], "Other")
        self.assertEqual(self.read()[0]["speaker_source"], "unknown")
        self.assertTrue(self.store.delete_turn(owner="owner-A", turn_id="turn-1"))
        self.assertEqual(self.read(), [])
        self.assertEqual(len(self.read("owner-B")), 1)

    def test_time_window_and_literal_search(self):
        self.put()
        self.put(turn_id="turn-2", occurred_at=self.when + timedelta(hours=1),
                 input_text="100% _", response_text="yes")
        self.assertEqual(len(self.read(end=self.when + timedelta(hours=1))), 1)
        self.assertEqual(self.read(text="morgen")[0]["turn_id"], "turn-1")
        self.assertEqual(self.read(text="% _")[0]["turn_id"], "turn-2")
        self.assertEqual(self.read(text="' OR 1=1 --"), [])

    def test_failed_cancelled_are_not_completed(self):
        self.put(status="failed", response_text=None)
        self.put(turn_id="turn-2", status="cancelled", response_text=None)
        self.assertEqual({row["status"] for row in self.read()}, {"failed", "cancelled"})
        with self.assertRaises(ValueError):
            self.put(turn_id="turn-3", status="completed", response_text=None)

    def test_speaker_metadata_unknown_and_correction(self):
        self.put()
        self.assertIsNone(self.read()[0]["speaker_ref"])
        self.assertTrue(self.store.assign_speaker(owner="owner-A", turn_id="turn-1",
                                                   speaker_ref="voluntary-profile", source="corrected"))
        self.assertEqual(self.read()[0]["speaker_ref"], "voluntary-profile")
        self.assertTrue(self.store.assign_speaker(owner="owner-A", turn_id="turn-1",
                                                   speaker_ref=None, source="unknown"))
        self.assertIsNone(self.read()[0]["speaker_ref"])
        with self.assertRaises(ValueError):
            self.store.assign_speaker(owner="owner-A", turn_id="turn-1",
                                      speaker_ref="person", source="unknown")

    def test_invalid_identity_time_and_bounds(self):
        with self.assertRaises(ValueError):
            self.put(owner="")
        with self.assertRaises(ValueError):
            self.put(occurred_at=self.when.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            self.read(limit=0)
        with self.assertRaises(ValueError):
            self.read(limit=True)

    def test_legacy_schema_migration_preserves_rows_and_provenance(self):
        legacy = self.path.with_name("legacy.sqlite3")
        fd = legacy.open("xb")
        fd.close()
        legacy.chmod(0o600)
        with closing(sqlite3.connect(legacy)) as db, db:
            db.execute("""CREATE TABLE turns (
                owner TEXT NOT NULL, turn_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL, input_text TEXT NOT NULL, response_text TEXT,
                status TEXT NOT NULL, speaker_ref TEXT,
                speaker_source TEXT NOT NULL DEFAULT 'unknown', PRIMARY KEY(owner, turn_id))""")
            db.execute("INSERT INTO turns(owner,turn_id,conversation_id,occurred_at,input_text,response_text,status) VALUES(?,?,?,?,?,?,?)",
                       ("owner-A", "legacy", "dialog", self.when.isoformat(timespec="microseconds"),
                        "Alt", "Antwort", "completed"))
        self.store = memory.ConversationMemory(legacy)
        self.assertEqual(self.read()[0]["input_text"], "Alt")
        self.assertIsNone(self.read()[0]["pipeline_id"])
        self.put(pipeline_id="nabu", processed_locally=True)
        self.assertFalse(self.put(pipeline_id="nabu", processed_locally=True))
        self.assertIs(next(row for row in self.read() if row["turn_id"] == "turn-1")["processed_locally"], True)

    def save(self, **kw):
        args = dict(owner="owner-A", topic="Lernen", value="Schaubilder", kind="preference",
                    expected_version=None)
        args.update(kw)
        return self.store.save_memory(**args)

    def test_personal_memory_reopen_correction_and_stale_version(self):
        row = self.save()
        self.assertEqual(row["provenance"], "owner_assertion")
        self.store = memory.ConversationMemory(self.path)
        self.assertEqual(self.store.get_memory(owner="owner-A", topic="  LERNEN "), row)
        self.assertIsNone(self.save(value="unwanted overwrite"))
        new = self.save(value="Beispiele", expected_version=row["version"])
        self.assertNotEqual(new["version"], row["version"])
        self.assertIsNone(self.save(value="stale", expected_version=row["version"]))
        self.assertFalse(self.store.delete_memory(owner="owner-A", topic="Lernen",
                                                  expected_version=row["version"]))
        self.assertTrue(self.store.delete_memory(owner="owner-A", topic="Lernen",
                                                 expected_version=new["version"]))
        self.assertIsNone(self.store.get_memory(owner="owner-A", topic="Lernen"))
        self.assertNotEqual(self.save()["version"], new["version"])

    def test_personal_memory_owner_isolation_and_source_cascade(self):
        self.put()
        row = self.save(source_turn_id="turn-1")
        with self.assertRaises(ValueError):
            self.save(owner="owner-B", source_turn_id="turn-1")
        other = self.save(owner="owner-B", value="Andere Aussage")
        self.assertEqual(self.store.get_memory(owner="owner-B", topic="Lernen"), other)
        self.assertFalse(self.store.delete_memory(owner="owner-B", topic="Lernen",
                                                  expected_version=row["version"]))
        self.assertEqual(self.store.search_memories(owner="owner-B", text="Schaubilder"), [])
        self.assertTrue(self.store.delete_turn(owner="owner-A", turn_id="turn-1"))
        self.assertIsNone(self.store.get_memory(owner="owner-A", topic="Lernen"))
        self.assertEqual(self.store.get_memory(owner="owner-B", topic="Lernen"), other)
        self.put(turn_id="failed", status="failed", response_text=None)
        with self.assertRaises(ValueError):
            self.save(source_turn_id="failed")

    def test_source_deletion_after_software_rollback(self):
        self.put()
        self.save(source_turn_id="turn-1")
        # Previous release used SQLite without enabling foreign keys.
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 0)
            db.execute("DELETE FROM turns WHERE owner=? AND turn_id=?", ("owner-A", "turn-1"))
        self.assertIsNone(self.store.get_memory(owner="owner-A", topic="Lernen"))

    def test_personal_memory_unicode_literal_search_and_bounds(self):
        self.save(topic="  Café   Lernen  ", value="100% _ Straße")
        self.assertEqual(len(self.store.search_memories(owner="owner-A", text="CAFE\u0301")), 1)
        self.assertEqual(len(self.store.search_memories(owner="owner-A", text="STRASSE")), 1)
        self.assertEqual(len(self.store.search_memories(owner="owner-A", text="% _")), 1)
        self.assertEqual(self.store.search_memories(owner="owner-A", text="' OR 1=1 --"), [])
        for bad in (dict(topic=" "), dict(value=""), dict(value="x"*1601),
                    dict(kind=[]), dict(kind="fact"), dict(expected_version="stale")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.save(**bad)
        with self.assertRaises(ValueError):
            self.store.search_memories(owner="owner-A", limit=True)

    def test_named_forget_resolves_spoken_separators_without_touching_history(self):
        self.put()
        self.save(topic="nabu_testwort", value="Synthetic marker", source_turn_id="turn-1")
        other = self.save(owner="owner-B", topic="NABU-Testwort", value="Foreign")
        unrelated = self.save(topic="NABU", value="Keep")
        self.assertEqual(self.store.forget_named_memory(owner="owner-A", topic="NABU-Testwort"),
                         "deleted")
        self.assertIsNone(self.store.get_memory(owner="owner-A", topic="nabu_testwort"))
        self.assertEqual(self.store.get_memory(owner="owner-B", topic="NABU-Testwort"), other)
        self.assertEqual(self.store.get_memory(owner="owner-A", topic="NABU"), unrelated)
        self.assertEqual(len(self.read()), 1)
        self.assertEqual(self.store.forget_named_memory(owner="owner-A", topic="NABU Testwort"),
                         "missing")

    def test_named_forget_denies_collisions_even_for_exact_key(self):
        self.save(topic="NABU-Testwort", value="First")
        self.save(topic="nabu_testwort", value="Second")
        self.assertEqual(self.store.forget_named_memory(owner="owner-A", topic="NABU-Testwort"),
                         "ambiguous")
        self.assertEqual(len(self.store.search_memories(owner="owner-A")), 2)
        self.assertEqual(self.store.forget_named_memory(owner="owner-B", topic="NABU-Testwort"),
                         "missing")
        self.assertEqual(self.store.forget_named_memory(owner="owner-A", topic="Testwort"),
                         "missing")
        for topic in ("", "___", "x" * 161):
            with self.assertRaises(ValueError):
                self.store.forget_named_memory(owner="owner-A", topic=topic)

    def test_private_storage_and_symlink(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        symlink = self.path.with_name("link.sqlite3")
        symlink.symlink_to(self.path)
        with self.assertRaises(OSError):
            memory.ConversationMemory(symlink)
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            memory.ConversationMemory(self.path)


if __name__ == "__main__":
    unittest.main()
