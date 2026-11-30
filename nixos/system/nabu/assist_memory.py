"""Opt-in Assist transcript capture for the verified HA pipeline event contract.

Capture only trusted authenticated owner + explicitly permitted pipeline.
This is intent-result evidence, not proof of successful TTS playback or action.
Never persist system prompts, tool payloads, audio, or arbitrary error messages.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from functools import wraps
import inspect
import logging

from .conversation_memory import ConversationMemory, MAX_TEXT

_LOGGER = logging.getLogger(__name__)
SUPPORTED_HA_VERSION = "2026.11.2"
MAX_PENDING = 128
MAX_WRITES = 128
_RESPONSE_TYPES = frozenset({"action_done", "query_answer", "error"})


def _identity(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 256 and "\x00" not in value


def _text(value):
    return isinstance(value, str) and len(value) <= MAX_TEXT and "\x00" not in value


def _instant(value):
    if not isinstance(value, str):
        raise ValueError("timestamp must be ISO text")
    result = datetime.fromisoformat(value)
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("timestamp must be timezone aware")
    return result


@dataclass(frozen=True)
class CapturePolicy:
    owners: frozenset[str]
    pipelines: frozenset[str]

    @classmethod
    def from_config(cls, config):
        if not isinstance(config, dict) or set(config) != {"owners", "pipelines"}:
            raise ValueError("memory requires explicit owners and pipelines")
        values = []
        for field in ("owners", "pipelines"):
            items = config[field]
            if not isinstance(items, list) or not items or not all(_identity(x) for x in items):
                raise ValueError("invalid memory allowlist")
            values.append(frozenset(items))
        return cls(*values)

    def permits(self, owner, pipeline):
        return _identity(owner) and _identity(pipeline) and owner in self.owners and pipeline in self.pipelines


@dataclass(frozen=True)
class Pending:
    owner: str
    pipeline: str
    run_id: str
    conversation_id: str
    occurred_at: datetime
    input_text: str

    def terminal(self, status, response_text=None, processed_locally=None):
        return dict(owner=self.owner, turn_id=self.run_id,
                    conversation_id=self.conversation_id, occurred_at=self.occurred_at,
                    input_text=self.input_text, response_text=response_text, status=status,
                    pipeline_id=self.pipeline, processed_locally=processed_locally)


class AssistCapture:
    """Bounded single-loop event projection; no IO and no authorization inference."""

    def __init__(self, policy: CapturePolicy):
        self.policy = policy
        self.pending: dict[str, Pending] = {}
        self.dropped_starts = 0

    def observe(self, *, owner, pipeline, run_id, event_type, data, timestamp):
        if not _identity(run_id):
            return None
        if not self.policy.permits(owner, pipeline):
            # Never complete an earlier turn under a changed or untrusted identity.
            self.pending.pop(run_id, None)
            return None
        existing = self.pending.get(run_id)
        if existing and (existing.owner != owner or existing.pipeline != pipeline):
            self.pending.pop(run_id, None)
            return None
        if event_type == "intent-start":
            if not isinstance(data, dict):
                self.pending.pop(run_id, None)
                return None
            conversation_id, text = data.get("conversation_id"), data.get("intent_input")
            if not _identity(conversation_id) or not _text(text):
                self.pending.pop(run_id, None)
                return None
            try:
                instant = _instant(timestamp)
            except ValueError:
                self.pending.pop(run_id, None)
                return None
            pending = Pending(owner, pipeline, run_id, conversation_id, instant, text)
            if existing:
                if existing != pending:
                    self.pending.pop(run_id, None)
                return None
            if len(self.pending) >= MAX_PENDING:
                self.dropped_starts += 1
                return None
            self.pending[run_id] = pending
            return None
        if existing is None:
            return None
        if event_type == "intent-end":
            del self.pending[run_id]
            output = data.get("intent_output") if isinstance(data, dict) else None
            if not isinstance(output, dict) or output.get("conversation_id") != existing.conversation_id:
                return existing.terminal("incomplete")
            response = output.get("response")
            if (not isinstance(response, dict) or not isinstance(response.get("response_type"), str)
                    or response["response_type"] not in _RESPONSE_TYPES):
                return existing.terminal("incomplete")
            speech = response.get("speech")
            plain = speech.get("plain") if isinstance(speech, dict) else None
            answer = plain.get("speech") if isinstance(plain, dict) else None
            if not _text(answer):
                answer = None
            local = data.get("processed_locally")
            local = local if type(local) is bool else None
            if response["response_type"] == "error":
                return existing.terminal("failed", answer, local)
            return (existing.terminal("completed", answer, local) if answer is not None
                    else existing.terminal("incomplete", processed_locally=local))
        if event_type == "error":
            del self.pending[run_id]
            return existing.terminal("failed")
        if event_type == "run-end":
            del self.pending[run_id]
            # RUN_END alone does not establish whether the user cancelled,
            # the processor aborted, or a terminal intent event was absent.
            return existing.terminal("incomplete")
        return None


def install_capture(hass, store, policy):
    """Version-bound bridge for HA 2026.11.2, opt-in and fail closed.

    The upstream callback is always invoked first, unmodified. Persistence is
    offloaded to HA's executor; failures do not break Assist or log private text.
    """
    from homeassistant.const import __version__
    if __version__ != SUPPORTED_HA_VERSION:
        return False
    try:
        from homeassistant.core import callback
        from homeassistant.components.assist_pipeline.run import PipelineRun

        original = PipelineRun.process_event
        if (tuple(inspect.signature(original).parameters) != ("self", "event")
                or getattr(original, "_nabu_memory_capture", False)):
            return False
    except (ImportError, AttributeError, TypeError, ValueError):
        return False

    capture = AssistCapture(policy)
    writes = set()

    async def persist(record):
        try:
            await hass.async_add_executor_job(lambda: store.record(**record))
        except Exception:
            _LOGGER.warning("NABU memory: transcript persistence failed")

    @callback
    @wraps(original)
    def process_event(run, event):
        original(run, event)
        try:
            if run.hass is not hass:
                return
            dropped_before = capture.dropped_starts
            record = capture.observe(owner=run.context.user_id, pipeline=run.pipeline.id,
                                     run_id=run.id, event_type=event.type,
                                     data=event.data, timestamp=event.timestamp)
            dropped = capture.dropped_starts
            if dropped != dropped_before and (dropped & (dropped - 1)) == 0:
                _LOGGER.warning("NABU memory: intent capture capacity reached")
            if record is None:
                return
            if len(writes) >= MAX_WRITES:
                _LOGGER.warning("NABU memory: transcript write capacity reached")
                return
            task = hass.async_create_task(persist(record), "nabu-memory-write")
            writes.add(task)
            task.add_done_callback(writes.discard)
        except Exception:
            _LOGGER.warning("NABU memory: unsupported pipeline event ignored")

    process_event._nabu_memory_capture = True
    PipelineRun.process_event = process_event
    return True


def _open_store(hass):
    directory = Path(hass.config.path(".storage", "nabu_memory"))
    directory.mkdir(mode=0o700, exist_ok=True)
    return ConversationMemory(directory / "turns.sqlite3")


async def async_setup_memory(hass, config):
    """Register local owner-scoped response services and optional Assist capture."""
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import HomeAssistantError

    try:
        policy = CapturePolicy.from_config(config)
        store = await hass.async_add_executor_job(_open_store, hass)
    except Exception:
        _LOGGER.warning("NABU memory disabled: invalid configuration or private store unavailable")
        return False

    capture_active = False

    def owner_for(call):
        owner = call.context.user_id
        if not _identity(owner) or owner not in policy.owners:
            raise HomeAssistantError("NABU memory: authenticated, enabled owner required")
        return owner

    async def history(call):
        owner = owner_for(call)
        data = call.data
        if set(data) - {"start", "end", "text", "limit", "speaker_ref", "speaker_source"}:
            raise HomeAssistantError("NABU memory: unexpected query parameter")
        try:
            start, end = _instant(data.get("start")), _instant(data.get("end"))
            text, limit = data.get("text", ""), data.get("limit", 50)
            if type(limit) is not int or not 1 <= limit <= 100:
                raise ValueError("invalid result limit")
            turns = await hass.async_add_executor_job(
                lambda: store.search(owner=owner, start=start, end=end, text=text, limit=limit,
                                     speaker_ref=data.get("speaker_ref"),
                                     speaker_source=data.get("speaker_source"))
            )
        except (ValueError, TypeError):
            raise HomeAssistantError("NABU memory: invalid query") from None
        return {"turns": turns, "limit_reached": len(turns) == limit,
                "capture_active": capture_active}

    async def delete_turn(call):
        owner = owner_for(call)
        if set(call.data) != {"turn_id"} or not _identity(call.data.get("turn_id")):
            raise HomeAssistantError("NABU memory: invalid turn ID")
        deleted = await hass.async_add_executor_job(
            lambda: store.delete_turn(owner=owner, turn_id=call.data["turn_id"])
        )
        return {"deleted": deleted}

    async def set_speaker(call):
        owner = owner_for(call)
        data = call.data
        if set(data) != {"turn_id", "speaker_ref"} or not _identity(data.get("turn_id")):
            raise HomeAssistantError("NABU memory: invalid attribution parameters")
        speaker = data["speaker_ref"]
        if speaker is not None and not _identity(speaker):
            raise HomeAssistantError("NABU memory: invalid speaker reference")
        updated = await hass.async_add_executor_job(
            lambda: store.assign_speaker(owner=owner, turn_id=data["turn_id"],
                                         speaker_ref=speaker,
                                         source="unknown" if speaker is None else "corrected")
        )
        return {"updated": updated}

    hass.services.async_register("nabu_web", "set_conversation_speaker", set_speaker,
                                 supports_response=SupportsResponse.ONLY)
    hass.services.async_register("nabu_web", "conversation_history", history,
                                 supports_response=SupportsResponse.ONLY)
    hass.services.async_register("nabu_web", "delete_conversation_turn", delete_turn,
                                 supports_response=SupportsResponse.ONLY)
    capture_active = install_capture(hass, store, policy)
    if not capture_active:
        _LOGGER.warning("NABU memory: unsupported HA capture contract; history remains accessible")
        return False
    return True
