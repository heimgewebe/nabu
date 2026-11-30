"""Run in the exact HA image with only read-only NABU source and synthetic data.

Example: podman run --rm --network none --read-only --tmpfs /tmp \
  -v "$PWD:/source:ro" --entrypoint python <HA-image-id> -B \
  /source/scripts/nabu_memory_ha_smoke.py
No real HA config, user accounts, conversations, audio or network are needed.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace

from homeassistant.components.assist_pipeline.models import PipelineEvent, PipelineEventType
from homeassistant.components.assist_pipeline.run import KEY_ASSIST_PIPELINE, PipelineRun
from homeassistant.components.conversation import ConversationResult
from homeassistant.components.assist_pipeline.default_pipeline import _DefaultPipelineProcessor
from homeassistant.components.conversation import chat_log
from homeassistant.helpers import chat_session
from homeassistant.const import __version__
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.intent import IntentResponse

PACKAGE = "_nabu_memory_smoke"
package = ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "nixos/system/nabu")]
sys.modules[PACKAGE] = package
memory = importlib.import_module(PACKAGE + ".assist_memory")


async def main():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".storage").mkdir()
        jobs, services, callbacks = [], {}, []
        debug = {}

        async def executor(fn, *args):
            return await asyncio.to_thread(fn, *args)

        def schedule(coro, _name):
            job = asyncio.create_task(coro)
            jobs.append(job)
            return job

        def register(domain, name, handler, **kwargs):
            assert domain == "nabu_web"
            assert kwargs["supports_response"].value == "only"
            services[name] = handler

        hass = SimpleNamespace(
            config=SimpleNamespace(path=lambda *parts: str(root.joinpath(*parts)), time_zone="Europe/Berlin"),
            services=SimpleNamespace(async_register=register),
            data={KEY_ASSIST_PIPELINE: SimpleNamespace(pipeline_debug={"test-pipeline": debug})},
            async_add_executor_job=executor, async_create_task=schedule,
        )
        original = PipelineRun.process_event
        original_recognize = _DefaultPipelineProcessor.recognize_intent
        assert await memory.async_setup_memory(hass, {
            "owners": ["synthetic-a", "synthetic-b"], "pipelines": ["test-pipeline"],
            "native_briefings": True, "briefing_tts_engines": ["tts.piper"]
        })
        try:
            now = datetime.now(timezone.utc)
            for index, owner in enumerate(("synthetic-a", "synthetic-b", None)):
                run_id, conversation_id = f"run-{index}", f"chat-{index}"
                debug[run_id] = SimpleNamespace(events=[])
                # Use the actual HA dataclass and event handler, but do not
                # start a live pipeline processor or touch any HA instance.
                run = object.__new__(PipelineRun)
                run.hass, run.id = hass, run_id
                run.context = Context(user_id=owner)
                run.pipeline = SimpleNamespace(id="test-pipeline")
                run.event_callback = callbacks.append
                run.process_event(PipelineEvent(PipelineEventType.INTENT_START, {
                    "conversation_id": conversation_id, "intent_input": f"Synthetic question {index}"
                }))
                response = IntentResponse(language="de")
                response.async_set_speech("Synthetische Antwort")
                result = ConversationResult(response=response, conversation_id=conversation_id)
                run.process_event(PipelineEvent(PipelineEventType.INTENT_END, {
                    "processed_locally": index == 0, "intent_output": result.as_dict()
                }))
                run.process_event(PipelineEvent(PipelineEventType.RUN_END))
                assert len(debug[run_id].events) == 3
            await asyncio.gather(*jobs)
            assert len(callbacks) == 9
            assert len(jobs) == 2

            async def query(owner, extra=None):
                payload = {"start": (now - timedelta(minutes=1)).isoformat(),
                           "end": (now + timedelta(minutes=1)).isoformat(), **(extra or {})}
                return await services["conversation_history"](
                    SimpleNamespace(context=Context(user_id=owner), data=payload))

            for index, owner in enumerate(("synthetic-a", "synthetic-b")):
                rows = (await query(owner))["turns"]
                assert len(rows) == 1 and rows[0]["turn_id"] == f"run-{index}"
                assert rows[0]["response_text"] == "Synthetische Antwort"
                assert rows[0]["status"] == "completed"
            for owner, extra in ((None, None), ("not-enabled", None),
                                 ("synthetic-a", {"owner": "synthetic-b"})):
                try:
                    await query(owner, extra)
                except HomeAssistantError:
                    pass
                else:
                    raise AssertionError("untrusted history access accepted")
            async def brief(owner, data):
                return await services["conversation_briefing"](
                    SimpleNamespace(context=Context(user_id=owner), data=data))

            brief_a = await brief("synthetic-a", {"days": 2})
            assert brief_a["total_turns"] == 1
            assert "Synthetic question 0" in brief_a["speech"]
            assert "Synthetic question 1" not in brief_a["speech"]

            phrase = "Briefe mich über die letzten beiden Tage"
            assert brief_a["private_recall_active"]
            assert getattr(_DefaultPipelineProcessor.recognize_intent, "_nabu_private_recall", False)
            assert not hass.data.get(chat_log.DATA_CHAT_LOGS)

            async def recall(owner, *, bound="synthetic-a", pipeline="test-pipeline",
                             satellite=None, end="intent", engine="tts.piper"):
                run = object.__new__(PipelineRun)
                run.hass, run.id = hass, "recall-run"
                run.context = Context(user_id=owner)
                run.pipeline = SimpleNamespace(id=pipeline, conversation_language="de", tts_engine=engine)
                run.event_callback = callbacks.append
                if pipeline not in hass.data[KEY_ASSIST_PIPELINE].pipeline_debug:
                    hass.data[KEY_ASSIST_PIPELINE].pipeline_debug[pipeline] = {}
                hass.data[KEY_ASSIST_PIPELINE].pipeline_debug[pipeline][run.id] = SimpleNamespace(events=[])
                processor = object.__new__(_DefaultPipelineProcessor)
                processor.host = SimpleNamespace(hass=hass, context=run.context, pipeline=run.pipeline,
                                                 satellite_id=satellite, device_id=None, end_stage=end,
                                                 process_event=run.process_event)
                session = chat_session.ChatSession("recall-session")
                session.user_id = bound
                token = chat_session.current_session.set(session)
                try:
                    result, area = await processor.recognize_intent(phrase, session.conversation_id, None)
                finally:
                    chat_session.current_session.reset(token)
                assert area is False
                assert not hass.data.get(chat_log.DATA_CHAT_LOGS)
                assert callbacks[-1].data["intent_output"]["response"]["speech"]["plain"]["speech"] == result
                return result

            assert "Synthetic question 0" in await recall("synthetic-a")
            assert "Synthetic question 0" in await recall("synthetic-a", end="tts")
            for changes in ({"bound": "synthetic-b"}, {"satellite": "shared"},
                            {"pipeline": "other"}, {"end": "tts", "engine": "tts.cloud"}):
                assert "Synthetic question" not in await recall("synthetic-a", **changes)
            assert "Synthetic question" not in await recall(None)
            assert "Synthetic question" not in await recall("synthetic-b")
            assert len(jobs) == 2  # Recall responses must not be re-captured.
            print(f"PASS HA {__version__}: real pipeline events, owner isolation, direct private recall outside shared chat logs")
        finally:
            PipelineRun.process_event = original
            _DefaultPipelineProcessor.recognize_intent = original_recognize


if __name__ == "__main__":
    asyncio.run(main())
