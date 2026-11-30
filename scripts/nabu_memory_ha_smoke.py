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
            config=SimpleNamespace(path=lambda *parts: str(root.joinpath(*parts))),
            services=SimpleNamespace(async_register=register),
            data={KEY_ASSIST_PIPELINE: SimpleNamespace(pipeline_debug={"test-pipeline": debug})},
            async_add_executor_job=executor, async_create_task=schedule,
        )
        original = PipelineRun.process_event
        assert await memory.async_setup_memory(hass, {
            "owners": ["synthetic-a", "synthetic-b"], "pipelines": ["test-pipeline"]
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
                    "conversation_id": conversation_id, "intent_input": "Synthetic question"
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
            print(f"PASS HA {__version__}: actual PipelineRun events, response serialization, two owner scopes, guest rejection")
        finally:
            PipelineRun.process_event = original


if __name__ == "__main__":
    asyncio.run(main())
