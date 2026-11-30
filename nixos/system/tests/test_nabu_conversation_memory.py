"""Offline tests for local, scoped transcript storage."""
import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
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
