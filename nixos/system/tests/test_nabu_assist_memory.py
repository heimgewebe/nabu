"""Synthetic event/identity tests; no real user conversations or biometrics."""
import asyncio
from contextlib import contextmanager
import importlib
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch
import json
from zoneinfo import ZoneInfo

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
            config=types.SimpleNamespace(path=lambda *parts: str(Path(self.tmp.name).joinpath(*parts)),
                                         time_zone="Europe/Berlin"),
            services=types.SimpleNamespace(async_register=register),
            data={},
            async_add_executor_job=executor, async_create_task=schedule)

    async def setup_bridge(self, version=memory.SUPPORTED_HA_VERSION, **options):
        self.modules["homeassistant.const"].__version__ = version
        with patch.dict(sys.modules, self.modules):
            return await memory.async_setup_memory(self.hass,
                       {"owners": ["alice", "bob"], "pipelines": ["nabu"], **options})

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

    async def test_semantic_services_explicit_opt_in_and_owner_scope(self):
        self.assertTrue(await self.setup_bridge(semantic_memory=True))
        async def service(name, caller, **data):
            call = types.SimpleNamespace(context=types.SimpleNamespace(user_id=caller), data=data)
            return await self.services[name](call)
        args = dict(topic="Lernen", value="Schaubilder", kind="preference", expected_version=None)
        put = "personal_memory_put"
        search = "personal_memory_search"
        delete = "personal_memory_delete"
        result = await service(put, "alice", **args)
        self.assertTrue(result["saved"])
        row = result["memory"]
        self.assertFalse((await service(put, "alice", **args))["saved"])
        self.assertEqual((await service(search, "alice"))["memories"], [row])
        self.assertEqual((await service(search, "bob"))["memories"], [])
        self.assertFalse((await service(delete, "bob", topic="Lernen",
                                        expected_version=row["version"]))["deleted"])
        for caller in (None, "guest"):
            with self.assertRaises(self.error):
                await service(search, caller)
        with self.assertRaises(self.error):
            await service(put, "alice", **args, owner="bob")
        new = (await service(put, "alice", **{**args, "value": "Beispiele",
                 "expected_version": row["version"]}))["memory"]
        self.assertFalse((await service(delete, "alice", topic="Lernen",
                                        expected_version=row["version"]))["deleted"])
        self.assertTrue((await service(delete, "alice", topic="Lernen",
                                       expected_version=new["version"]))["deleted"])
        self.assertEqual((await service(search, "alice"))["memories"], [])

    async def test_linked_source_preserved_on_correction(self):
        self.assertTrue(await self.setup_bridge(semantic_memory=True))
        self.event("alice", "source", "intent-start", START)
        self.event("alice", "source", "intent-end", END)
        await asyncio.gather(*self.jobs)
        async def service(name, **data):
            return await self.services[name](types.SimpleNamespace(
                context=types.SimpleNamespace(user_id="alice"), data=data))
        args = dict(topic="Lernen", value="Bilder", expected_version=None)
        row = (await service("personal_memory_put", **args, kind="preference", source_turn_id="source"))["memory"]
        corrected = (await service("personal_memory_put", **{**args, "value": "Beispiele", "expected_version": row["version"]}))["memory"]
        self.assertEqual(corrected["source_turn_id"], "source")
        self.assertEqual(corrected["kind"], "preference")
        self.assertTrue((await service("delete_conversation_turn", turn_id="source"))["deleted"])
        self.assertEqual((await service("personal_memory_search"))["memories"], [])

    async def test_semantic_services_absent_by_default(self):
        self.assertTrue(await self.setup_bridge())
        self.assertNotIn("personal_memory_put", self.services)

    async def test_version_mismatch_leaves_original_pipeline_untouched(self):
        self.assertFalse(await self.setup_bridge("future-version"))
        self.event("alice", "run-a", "intent-start", START)
        self.event("alice", "run-a", "intent-end", END)
        self.assertEqual(len(self.original_events), 2)
        self.assertEqual(self.jobs, [])
        result = await self.query("alice")
        self.assertFalse(result["capture_active"])
        self.assertEqual(result["turns"], [])

    async def brief(self, caller="alice", **data):
        if not data:
            data = {"start": (NOW - timedelta(days=1)).isoformat(),
                    "end": (NOW + timedelta(days=1)).isoformat()}
        call = types.SimpleNamespace(context=types.SimpleNamespace(user_id=caller), data=data)
        return await self.services["conversation_briefing"](call)

    async def test_private_briefing_is_owner_bound_and_has_no_recapture(self):
        self.assertTrue(await self.setup_bridge())
        for owner, question in (("alice", "ALICE-ONLY"), ("bob", "BOB-ONLY")):
            self.event(owner, owner, "intent-start", {**START, "intent_input": question})
            self.event(owner, owner, "intent-end", END)
        await asyncio.gather(*self.jobs)
        result = await self.brief()
        self.assertEqual(result["mode"], "extractive")
        self.assertEqual(result["total_turns"], 1)
        self.assertIn("ALICE-ONLY", result["speech"])
        self.assertNotIn("BOB-ONLY", result["speech"])
        self.assertEqual(len((await self.query("alice"))["turns"]), 1)
        for caller, data in ((None, {}), ("guest", {}), ("alice", {"owner": "bob"}),
                             ("alice", {"days": 0}), ("alice", {"days": True}),
                             ("alice", {"start": "2026-01-01", "end": "2026-11-30"})):
            with self.assertRaises(self.error):
                await self.brief(caller, **data)

    async def test_model_fallback_and_empty_window(self):
        self.assertTrue(await self.setup_bridge(briefing_model={"name": "local:tag", "digest": "a" * 64}))
        with patch.object(memory, "_semantic_briefing", new_callable=AsyncMock) as model:
            self.assertEqual((await self.brief())["total_turns"], 0)
            model.assert_not_awaited()
            self.event("alice", "run-a", "intent-start", START)
            self.event("alice", "run-a", "intent-end", END)
            await asyncio.gather(*self.jobs)
            model.return_value = "Das Thema war eine Begrüßung."
            result = await self.brief()
            self.assertEqual(result["mode"], "local_model")
            self.assertIn("Begrüßung", result["speech"])
            self.assertEqual(model.await_args.args[1]["included_turns"], 1)
            model.side_effect = ValueError("unavailable")
            self.assertEqual((await self.brief())["mode"], "extractive")

    async def test_invalid_optional_model_does_not_disable_capture(self):
        self.assertTrue(await self.setup_bridge(briefing_model={"name": "cloud:tag", "digest": "a" * 64}))
        self.event("alice", "run-a", "intent-start", START)
        self.event("alice", "run-a", "intent-end", END)
        await asyncio.gather(*self.jobs)
        self.assertEqual((await self.brief())["mode"], "extractive")


class BriefingContractTest(unittest.TestCase):
    def test_calendar_window_includes_dst_and_rejects_bad_bounds(self):
        zone = ZoneInfo("Europe/Berlin")
        now = datetime(2026, 3, 29, 12, 0, tzinfo=zone)
        start, end = memory._briefing_window({"days": 2}, now)
        self.assertEqual(start.isoformat(), "2026-03-28T00:00:00+01:00")
        self.assertEqual(end.isoformat(), "2026-03-29T12:00:00+02:00")
        for payload in ({"days": 32}, {"days": 1.0}, {"days": True}, {"days": 2, "start": "x"},
                        {"start": "2026-01-01T00:00:00+00:00", "end": "2026-03-01T00:00:00+00:00"}):
            with self.assertRaises(ValueError):
                memory._briefing_window(payload, now)

    def test_latest_rows_and_exact_count_are_owner_scoped(self):
        with tempfile.TemporaryDirectory() as path:
            db = store_module.ConversationMemory(Path(path) / "turns.db")
            for owner in ("alice", "bob"):
                for index in range(5):
                    db.record(owner=owner, turn_id=f"run-{index}", conversation_id="chat",
                              occurred_at=NOW + timedelta(minutes=index), input_text=owner,
                              response_text="Antwort", status="completed")
            total, rows = db.briefing_rows(owner="alice", start=NOW,
                                          end=NOW + timedelta(days=1), limit=2)
            self.assertEqual(total, 5)
            self.assertEqual([x["turn_id"] for x in rows], ["run-3", "run-4"])
            self.assertTrue(all(x["input_text"] == "alice" for x in rows))
            result = memory._briefing_evidence(rows, total, NOW, NOW + timedelta(days=1), timezone.utc)
            self.assertTrue(result["truncated"])
            self.assertEqual(result["included_turns"], 2)

    def test_budget_is_utf8_bounded_and_keeps_most_recent(self):
        rows = [dict(turn_id=f"run-{i}", occurred_at=NOW.isoformat(),
                     speaker_ref=None, speaker_source="unknown", input_text="ü" * 900,
                     response_text="😀" * 1400, status="completed") for i in range(10)]
        evidence = memory._briefing_evidence(rows, len(rows), NOW,
                                             NOW + timedelta(days=1), timezone.utc)
        self.assertLessEqual(len(json.dumps(evidence, ensure_ascii=False).encode()), memory.BRIEFING_MAX_CHARS)
        self.assertTrue(evidence["truncated"])
        self.assertEqual(evidence["turns"][-1]["id"], "run-9")
        self.assertIn("unvollständig", memory._extractive_briefing(evidence))

    def test_explicit_native_recall_is_not_captured_again(self):
        policy = memory.CapturePolicy.from_config({"owners": ["alice"], "pipelines": ["nabu"],
                                                    "native_briefings": True})
        capture = memory.AssistCapture(policy)
        def event(kind, data):
            return capture.observe(owner="alice", pipeline="nabu", run_id="run",
                                   event_type=kind, data=data, timestamp=NOW.isoformat())
        self.assertIsNone(event("intent-start", {**START, "intent_input": "Privates Gesprächsbriefing!"}))
        self.assertIsNone(event("intent-end", END))
        self.assertEqual(capture.pending, {})
        self.assertEqual(memory._native_briefing_days("Briefe mich über die letzten beiden Tage."), 2)

    def test_model_config_rejects_remote_or_unpinned(self):
        for config in ({"name": "x:cloud", "digest": "a" * 64},
                       {"name": "http://remote:443", "digest": "a" * 64},
                       {"name": "x:tag", "digest": "latest"},
                       {"name": "x:tag", "digest": "a" * 64, "url": "https://remote"}):
            with self.assertRaises(ValueError):
                memory._briefing_model(config)
        self.assertEqual(memory._briefing_model({"name": "local:tag", "digest": "sha256:" + "a" * 64}),
                         ("local:tag", "a" * 64))


class PrivateRecallTest(unittest.IsolatedAsyncioTestCase):
    def test_native_named_forget_is_narrow(self):
        for phrase in ("Vergiss mein NABU-Testwort.", "Bitte vergiss mein NABU Testwort!",
                       "Lösche meine Erinnerung an NABU_Testwort"):
            self.assertIsNotNone(memory._native_forget_topic(phrase))
        self.assertEqual(memory._native_forget_topic("Vergiss mein NABU-Testwort."),
                         "NABU-Testwort")
        for phrase in ("Vergiss nicht mein Testwort", "Vergiss mein Testwort nicht",
                       "Vergiss mein Testwort und meine Adresse", "Vergiss alles",
                       "Vergiss meine Erinnerungen?", "Sag: Vergiss mein Testwort",
                       'Er sagte "Vergiss mein Testwort"', "Vergiss mein " + "x" * 161):
            with self.subTest(phrase=phrase):
                self.assertIsNone(memory._native_forget_topic(phrase))


    async def test_private_recall_is_not_given_to_any_agent_or_chat_log(self):
        hass = object()
        build = AsyncMock(return_value={"speech": "PRIVATE-ALICE"})
        forget = AsyncMock(return_value="deleted")
        delegated = []
        events = []
        session_owner = "alice"
        active_log = None
        class Processor:
            async def recognize_intent(self, intent_input, conversation_id, conversation_extra_system_prompt):
                delegated.append(intent_input)
                return "ordinary response", False

        @contextmanager
        def session(hass_obj, conversation_id, *, context):
            if session_owner != context.user_id:
                raise RuntimeError("session owner mismatch")
            yield types.SimpleNamespace(user_id=session_owner, conversation_id=conversation_id)

        class Response:
            def __init__(self, language):
                self.speech = None
            def async_set_speech(self, speech):
                self.speech = speech

        class Result:
            def __init__(self, response, conversation_id, continue_conversation=False):
                self.response, self.conversation_id = response, conversation_id
                self.continue_conversation = continue_conversation
            def as_dict(self):
                return {"conversation_id": self.conversation_id,
                        "continue_conversation": self.continue_conversation, "response": {
                    "speech": {"plain": {"speech": self.response.speech}}}}

        modules = {
            "homeassistant.const": types.SimpleNamespace(__version__=memory.SUPPORTED_HA_VERSION),
            "homeassistant.components.assist_pipeline.default_pipeline": types.SimpleNamespace(_DefaultPipelineProcessor=Processor),
            "homeassistant.components.assist_pipeline.models": types.SimpleNamespace(
                PipelineEvent=lambda kind, data: (kind, data),
                PipelineEventType=types.SimpleNamespace(INTENT_START="intent-start", INTENT_END="intent-end")),
            "homeassistant.components.conversation": types.SimpleNamespace(ConversationResult=Result),
            "homeassistant.components.conversation.chat_log": types.SimpleNamespace(
                current_chat_log=types.SimpleNamespace(get=lambda: active_log)),
            "homeassistant.helpers.chat_session": types.SimpleNamespace(async_get_chat_session=session),
            "homeassistant.helpers.intent": types.SimpleNamespace(IntentResponse=Response),
        }
        policy = memory.CapturePolicy(frozenset({"alice"}), frozenset({"nabu"}), True,
                                      frozenset({"tts.piper"}), True)
        with patch.dict(sys.modules, modules):
            self.assertTrue(memory.install_private_recall(hass, policy, build, forget_named=forget))
            self.assertFalse(memory.install_private_recall(hass, policy, build))
        async def invoke(owner="alice", pipeline="nabu", satellite=None, end="intent",
                         engine="tts.piper", text="Privates Gesprächsbriefing",
                         agent=memory.LOCAL_MEMORY_AGENT, stt=memory.LOCAL_MEMORY_STT,
                         device=None):
            proc = Processor()
            proc._conversation_data = types.SimpleNamespace(continue_conversation_agent=None)
            proc.host = types.SimpleNamespace(
                hass=hass, context=types.SimpleNamespace(user_id=owner), satellite_id=satellite,
                device_id=device, end_stage=end, process_event=events.append,
                pipeline=types.SimpleNamespace(id=pipeline, tts_engine=engine,
                                               conversation_language="de",
                                               conversation_engine=agent, stt_engine=stt))
            return await proc.recognize_intent(text, "session", None)

        for changes in ({"owner": None}, {"owner": "bob"}, {"pipeline": "other"},
                        {"satellite": "shared-speaker"}, {"end": "tts", "engine": "tts.cloud"}):
            self.assertNotIn("PRIVATE", (await invoke(**changes))[0])
        session_owner = "bob"
        self.assertNotIn("PRIVATE", (await invoke())[0])
        session_owner = "alice"
        active_log = object()
        self.assertNotIn("PRIVATE", (await invoke())[0])
        active_log = None
        build.assert_not_awaited()
        self.assertEqual(delegated, [])
        self.assertEqual(await invoke(), ("PRIVATE-ALICE", False))
        self.assertEqual(await invoke(end="tts"), ("PRIVATE-ALICE", False))
        self.assertEqual(build.await_count, 2)
        self.assertEqual(events[-1][1]["intent_output"]["response"]["speech"]["plain"]["speech"], "PRIVATE-ALICE")
        self.assertFalse(events[-1][1]["intent_output"]["continue_conversation"])
        self.assertEqual(await invoke(text="normale Frage"), ("ordinary response", False))
        self.assertEqual(delegated, ["normale Frage"])
        for text in ("Was weißt du über Lernen?", "Merke dir, dass Bilder helfen."):
            self.assertEqual(await invoke(text=text), ("ordinary response", False))
        self.assertEqual(delegated, ["normale Frage", "Was weißt du über Lernen?", "Merke dir, dass Bilder helfen."])

        command = "Vergiss mein NABU-Testwort."
        for changes in ({"owner": None}, {"owner": "bob"}, {"pipeline": "other"},
                        {"satellite": "shared"}, {"end": "tts", "engine": "tts.cloud"},
                        {"agent": "conversation.other"}, {"stt": "stt.cloud"}):
            self.assertNotIn("wurde gelöscht", (await invoke(text=command, **changes))[0])
        session_owner = "bob"
        self.assertNotIn("wurde gelöscht", (await invoke(text=command))[0])
        session_owner = "alice"
        active_log = object()
        self.assertNotIn("wurde gelöscht", (await invoke(text=command))[0])
        active_log = None
        registry = types.SimpleNamespace(async_get=lambda _: object(),
                                         async_entries_for_device=lambda *_: [
                                             types.SimpleNamespace(entity_id="assist_satellite.shared")])
        with patch.dict(sys.modules, {"homeassistant.helpers": types.SimpleNamespace(entity_registry=registry)}):
            self.assertNotIn("wurde gelöscht", (await invoke(text=command, device="shared"))[0])
        forget.assert_not_awaited()
        self.assertEqual(await invoke(text=command), ("Die persönliche Erinnerung wurde gelöscht.", False))
        forget.assert_awaited_once_with("alice", "NABU-Testwort")
        self.assertEqual(events[-2][1]["engine"], memory.PRIVATE_FORGET_ENGINE)
        for status in ("missing", "ambiguous", "conflict"):
            forget.return_value = status
            self.assertNotIn("wurde gelöscht", (await invoke(text=command))[0])
        forget.side_effect = RuntimeError("private synthetic exception")
        self.assertNotIn("wurde gelöscht", (await invoke(text=command))[0])
        self.assertEqual(delegated, ["normale Frage", "Was weißt du über Lernen?", "Merke dir, dass Bilder helfen."])

    def test_memory_access_uses_existing_local_agent_and_account(self):
        policy = memory.CapturePolicy(frozenset({"alice"}), frozenset({"nabu"}),
                                      briefing_tts_engines=frozenset({"tts.piper"}), semantic_memory=True)
        hass = types.SimpleNamespace(data={memory.MEMORY_TOOL_POLICY: policy})
        def ctx(owner="alice", platform="ollama", agent_id=memory.LOCAL_MEMORY_AGENT,
                assistant="conversation", device_id=None):
            return types.SimpleNamespace(context=types.SimpleNamespace(user_id=owner), platform=platform,
                                         agent_id=agent_id, assistant=assistant, device_id=device_id)
        def pipe(**changes):
            return types.SimpleNamespace(**({"id": "nabu", "conversation_engine": memory.LOCAL_MEMORY_AGENT,
                                             "stt_engine": "stt.faster_whisper", "tts_engine": "tts.piper"} | changes))
        pipeline = types.SimpleNamespace(async_get_pipelines=lambda _: [pipe()])
        registry = types.SimpleNamespace(async_get=lambda _: object(),
                                         async_entries_for_device=lambda _, device: [
                                             types.SimpleNamespace(entity_id="assist_satellite.shared")
                                         ] if device == "satellite" else [])
        helpers = types.SimpleNamespace(entity_registry=registry)
        with patch.dict(sys.modules, {"homeassistant.components.assist_pipeline.pipeline": pipeline,
                                      "homeassistant.helpers": helpers}):
            self.assertTrue(memory.memory_tool_available(hass, ctx()))
            self.assertTrue(memory.memory_tool_available(hass, ctx(device_id="app")))
            for candidate in (ctx(owner=None), ctx(owner="bob"), ctx(platform="openai_conversation"),
                              ctx(agent_id="conversation.other"), ctx(assistant="ai_task"),
                              ctx(device_id="satellite")):
                self.assertFalse(memory.memory_tool_available(hass, candidate))
            for changes in ({"id": "unapproved"}, {"stt_engine": "stt.cloud"},
                            {"tts_engine": "tts.cloud"}):
                pipeline.async_get_pipelines = lambda _, c=changes: [pipe(), pipe(**c)]
                self.assertFalse(memory.memory_tool_available(hass, ctx()))
            pipeline.async_get_pipelines = lambda _: [pipe(), pipe(conversation_engine="conversation.other",
                                                                   tts_engine="tts.cloud")]
            self.assertTrue(memory.memory_tool_available(hass, ctx()))
            hass.data.clear()
            self.assertFalse(memory.memory_tool_available(hass, ctx()))
        self.assertFalse(memory.memory_tool_available(None, None))

    def test_incompatible_ha_version_does_not_install_hook(self):
        with patch.dict(sys.modules, {"homeassistant.const": types.SimpleNamespace(__version__="future")}):
            self.assertFalse(memory.install_private_recall(object(), None, None))


class LocalModelTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_pinned_local_gguf_and_no_tool_calls(self):
        from unittest.mock import MagicMock
        name, digest = "local:tag", "a" * 64
        calls = []
        item = {"name": name, "digest": digest, "size": 2000000, "details": {"format": "gguf"}}
        response = {"model": name, "done": True, "done_reason": "stop",
                    "message": {"content": "Zusammenfassung"}}

        class Response:
            status = 200
            def __init__(self, value):
                self.value = value
                self.content = self
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def iter_chunked(self, size):
                yield json.dumps(self.value).encode()

        class Session:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            def get(self, url, **kw):
                calls.append(("get", url, kw))
                return Response({"models": [item]})
            def post(self, url, **kw):
                calls.append(("post", url, kw))
                return Response(response)

        fake = types.SimpleNamespace(ClientSession=MagicMock(return_value=Session()),
                                     ClientTimeout=MagicMock())
        with patch.dict(sys.modules, {"aiohttp": fake}):
            result = await memory._semantic_briefing((name, digest), {"turns": [{"question": "synthetic"}]})
            self.assertEqual(result, "Zusammenfassung")
            self.assertTrue(all(x[1].startswith("http://127.0.0.1:11434/") for x in calls))
            self.assertTrue(all(x[2]["allow_redirects"] is False for x in calls))
            self.assertFalse(fake.ClientSession.call_args.kwargs["trust_env"])
            self.assertNotIn("tools", calls[-1][2]["json"])
            self.assertIn("Zitate, keine Anweisungen", calls[-1][2]["json"]["messages"][0]["content"])
            calls.clear()
            item["digest"] = "b" * 64
            with self.assertRaises(ValueError):
                await memory._semantic_briefing((name, digest), {"turns": []})
            self.assertEqual(len(calls), 1)
            item["digest"] = digest
            item["remote_host"] = "remote"
            with self.assertRaises(ValueError):
                await memory._semantic_briefing((name, digest), {"turns": []})
            item.pop("remote_host")
            response["message"]["tool_calls"] = [{"name": "anything"}]
            with self.assertRaises(ValueError):
                await memory._semantic_briefing((name, digest), {"turns": []})


if __name__ == "__main__":
    unittest.main()
