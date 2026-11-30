"""Synthetic event/identity tests; no real user conversations or biometrics."""
import asyncio
import importlib
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import patch

_PACKAGE = "_nabu_assist_memory_tests"
package = types.ModuleType(_PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "nabu")]
sys.modules[_PACKAGE] = package
memory = importlib.import_module(_PACKAGE + ".assist_memory")
store_module = importlib.import_module(_PACKAGE + ".conversation_memory")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
START = {"conversation_id": "chat-1", "intent_input": "Wie geht es dir?",
         "extra_system_prompt": "NEVER-STORE"}
END = {"intent_output": {"conversation_id": "chat-1", "response": {
    "response_type": "query_answer", "speech": {"plain": {"speech": "Gut, danke."}},
    "data": {"private_tool_data": "NEVER-STORE"}}}}


class CaptureTest(unittest.TestCase):
    def setUp(self):
        self.policy = memory.CapturePolicy.from_config(
            {"owners": ["alice", "bob"], "pipelines": ["nabu"]})
        self.capture = memory.AssistCapture(self.policy)

    def send(self, kind, data=None, **kw):
        options = dict(owner="alice", pipeline="nabu", run_id="run-1",
                       timestamp=NOW.isoformat(), event_type=kind, data=data)
        options.update(kw)
        return self.capture.observe(**options)

    def test_explicit_config_required(self):
        for bad in (None, {}, {"owners": ["alice"], "pipelines": []},
                    {"owners": ["alice"], "pipelines": ["nabu"], "all": True},
                    {"owners": "alice", "pipelines": ["nabu"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                memory.CapturePolicy.from_config(bad)

    def test_native_and_llm_terminal_response_not_intermediate(self):
        for run, local in (("native", True), ("llm", False)):
            self.assertIsNone(self.send("intent-start", START, run_id=run))
            self.assertIsNone(self.send("intent-progress",
                                        {"chat_log_delta": "NEVER-STORE"}, run_id=run))
            result = self.send("intent-end", {**END, "processed_locally": local}, run_id=run)
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["response_text"], "Gut, danke.")
            self.assertEqual(result["pipeline_id"], "nabu")
            self.assertIs(result["processed_locally"], local)
            self.assertNotIn("NEVER-STORE", repr(result))
            self.assertIsNone(self.send("intent-end", END, run_id=run))
            self.assertIsNone(self.send("run-end", run_id=run))

    def test_unknown_owner_pipeline_and_swapped_identity(self):
        for owner, pipeline in ((None, "nabu"), ("guest", "nabu"), ("alice", "other")):
            self.send("intent-start", START, owner=owner, pipeline=pipeline)
            self.assertIsNone(self.send("intent-end", END, owner=owner, pipeline=pipeline))
        self.send("intent-start", START)
        self.assertIsNone(self.send("intent-end", END, owner="bob"))
        self.assertIsNone(self.send("intent-end", END))

    def test_concurrent_runs_keep_identity(self):
        self.send("intent-start", START)
        self.send("intent-start", {**START, "intent_input": "Andere Frage"},
                  owner="bob", run_id="run-2")
        bob = self.send("intent-end", END, owner="bob", run_id="run-2")
        alice = self.send("intent-end", END)
        self.assertEqual((bob["owner"], bob["input_text"]), ("bob", "Andere Frage"))
        self.assertEqual((alice["owner"], alice["input_text"]), ("alice", START["intent_input"]))

    def test_failed_and_incomplete_never_invent_final_answer(self):
        self.send("intent-start", START)
        result = self.send("error", {"message": "NEVER-STORE"})
        self.assertEqual((result["status"], result["response_text"]), ("failed", None))
        self.assertNotIn("NEVER-STORE", repr(result))
        self.send("intent-start", START)
        result = self.send("run-end")
        self.assertEqual((result["status"], result["response_text"]), ("incomplete", None))
        self.send("intent-start", START)
        error = {"intent_output": {"conversation_id": "chat-1", "response": {
            "response_type": "error", "speech": {"plain": {"speech": "Nicht verstanden."}}}}}
        result = self.send("intent-end", error)
        self.assertEqual((result["status"], result["response_text"]), ("failed", "Nicht verstanden."))

    def test_malformed_result_and_conversation_mismatch(self):
        for data in ({}, {"intent_output": {"conversation_id": "wrong"}},
                     {"intent_output": {"conversation_id": "chat-1",
                                        "response": {"response_type": []}}}):
            self.send("intent-start", START)
            self.assertEqual(self.send("intent-end", data)["status"], "incomplete")

    def test_bad_start_and_duplicate_start(self):
        self.send("intent-start", START, timestamp="2026-11-30")
        self.assertIsNone(self.send("intent-end", END))
        self.send("intent-start", {**START, "intent_input": "x" * (memory.MAX_TEXT + 1)})
        self.assertIsNone(self.send("intent-end", END))
        self.send("intent-start", START)
        self.send("intent-start", START)
        self.assertEqual(self.send("intent-end", END)["status"], "completed")
        self.send("intent-start", START)
        self.send("intent-start", {**START, "intent_input": "conflict"})
        self.assertIsNone(self.send("intent-end", END))

    def test_bounded_pending(self):
        for index in range(memory.MAX_PENDING + 1):
            self.send("intent-start", START, run_id=str(index))
        self.assertEqual(len(self.capture.pending), memory.MAX_PENDING)
        self.assertEqual(self.capture.dropped_starts, 1)
        self.assertIsNone(self.send("intent-end", END, run_id=str(memory.MAX_PENDING)))

    def test_store_reopen_and_german_casefold(self):
        with tempfile.TemporaryDirectory() as path:
            db = store_module.ConversationMemory(Path(path) / "turns.db")
            self.send("intent-start", {**START, "intent_input": "Grüße aus Köln"})
            record = self.send("intent-end", END)
            self.assertTrue(db.record(**record))
            self.assertFalse(db.record(**record))
            db = store_module.ConversationMemory(Path(path) / "turns.db")
            query = dict(start=NOW - timedelta(days=1), end=NOW + timedelta(days=1),
                         text="GRÜSSE AUS KÖLN")
            self.assertEqual(len(db.search(owner="alice", **query)), 1)
            self.assertEqual(db.search(owner="bob", **query), [])


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        (Path(self.tmp.name) / ".storage").mkdir()
        self.original_events = []
        self.jobs = []
        self.services = {}

        class FakeError(Exception):
            pass
        self.error = FakeError

        class PipelineRun:
            def process_event(self, event):
                self.original_events.append(event.type)
        self.run_class = PipelineRun
        modules = {}
        for name in ("homeassistant", "homeassistant.const", "homeassistant.core",
                     "homeassistant.exceptions", "homeassistant.components",
                     "homeassistant.components.assist_pipeline",
                     "homeassistant.components.assist_pipeline.run"):
            modules[name] = types.ModuleType(name)
        modules["homeassistant.const"].__version__ = memory.SUPPORTED_HA_VERSION
        modules["homeassistant.core"].callback = lambda f: f
        modules["homeassistant.core"].SupportsResponse = types.SimpleNamespace(ONLY="only")
        modules["homeassistant.exceptions"].HomeAssistantError = FakeError
        modules["homeassistant.components.assist_pipeline.run"].PipelineRun = PipelineRun
        self.modules = modules

        async def executor(fn, *args):
            return await asyncio.to_thread(fn, *args)

        def schedule(coro, _name):
            task = asyncio.create_task(coro)
            self.jobs.append(task)
            return task

        def register(domain, name, handler, **kwargs):
            self.assertEqual(domain, "nabu_web")
            self.assertEqual(kwargs["supports_response"], "only")
            self.services[name] = handler

        self.hass = types.SimpleNamespace(
            config=types.SimpleNamespace(path=lambda *parts: str(Path(self.tmp.name).joinpath(*parts))),
            services=types.SimpleNamespace(async_register=register),
            async_add_executor_job=executor, async_create_task=schedule)

    async def setup_bridge(self, version=memory.SUPPORTED_HA_VERSION):
        self.modules["homeassistant.const"].__version__ = version
        with patch.dict(sys.modules, self.modules):
            return await memory.async_setup_memory(self.hass,
                       {"owners": ["alice", "bob"], "pipelines": ["nabu"]})

    def event(self, owner, run_id, kind, data):
        run = self.run_class()
        run.hass, run.id, run.original_events = self.hass, run_id, self.original_events
        run.context = types.SimpleNamespace(user_id=owner)
        run.pipeline = types.SimpleNamespace(id="nabu")
        run.process_event(types.SimpleNamespace(type=kind, data=data, timestamp=NOW.isoformat()))

    async def query(self, caller, **extra):
        data = {"start": (NOW - timedelta(days=1)).isoformat(),
                "end": (NOW + timedelta(days=1)).isoformat(), **extra}
        call = types.SimpleNamespace(context=types.SimpleNamespace(user_id=caller), data=data)
        return await self.services["conversation_history"](call)

    async def test_real_bridge_shape_with_fake_ha_owner_and_services(self):
        self.assertTrue(await self.setup_bridge())
        for owner, run_id in (("alice", "run-a"), ("bob", "run-b"), (None, "run-none")):
            self.event(owner, run_id, "intent-start", START)
            self.event(owner, run_id, "intent-end", END)
        await asyncio.gather(*self.jobs)
        self.assertEqual(len(self.original_events), 6)
        alice = await self.query("alice")
        bob = await self.query("bob")
        self.assertTrue(alice["capture_active"])
        self.assertEqual([x["turn_id"] for x in alice["turns"]], ["run-a"])
        self.assertEqual([x["turn_id"] for x in bob["turns"]], ["run-b"])
        for owner in (None, "guest"):
            with self.assertRaises(self.error):
                await self.query(owner)
        with self.assertRaises(self.error):
            await self.query("alice", owner="bob")
        label = self.services["set_conversation_speaker"]
        for turn_id, expected in (("run-b", False), ("run-a", True)):
            call = types.SimpleNamespace(context=types.SimpleNamespace(user_id="alice"),
                                         data={"turn_id": turn_id, "speaker_ref": "self"})
            self.assertEqual((await label(call))["updated"], expected)
        marked = await self.query("alice", speaker_ref="self", speaker_source="corrected")
        self.assertEqual([x["turn_id"] for x in marked["turns"]], ["run-a"])
        self.assertEqual((await self.query("bob", speaker_ref="self"))["turns"], [])
        call = types.SimpleNamespace(context=types.SimpleNamespace(user_id="alice"),
                                     data={"turn_id": "run-a", "speaker_ref": "self",
                                           "source": "verified_profile"})
        with self.assertRaises(self.error):
            await label(call)
        delete = self.services["delete_conversation_turn"]
        for turn_id, expected in (("run-b", False), ("run-a", True)):
            call = types.SimpleNamespace(context=types.SimpleNamespace(user_id="alice"),
                                         data={"turn_id": turn_id})
            self.assertEqual((await delete(call))["deleted"], expected)
        self.assertEqual((await self.query("alice"))["turns"], [])
        self.assertEqual(len((await self.query("bob"))["turns"]), 1)

    async def test_version_mismatch_leaves_original_pipeline_untouched(self):
        self.assertFalse(await self.setup_bridge("future-version"))
        self.event("alice", "run-a", "intent-start", START)
        self.event("alice", "run-a", "intent-end", END)
        self.assertEqual(len(self.original_events), 2)
        self.assertEqual(self.jobs, [])
        result = await self.query("alice")
        self.assertFalse(result["capture_active"])
        self.assertEqual(result["turns"], [])


if __name__ == "__main__":
    unittest.main()
