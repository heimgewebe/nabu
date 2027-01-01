"""Nabu web tools and native Assist capability checks."""
from dataclasses import replace
import logging

from homeassistant.config import ConfigType
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import intent
from homeassistant.helpers.start import async_at_started

_LOGGER = logging.getLogger(__name__)

# HA converts RGB to a supported colour space (including colour temperature),
# and can emulate temperature on colour-capable lights. Preserve that behaviour.
_COLOR_OR_TEMP_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww", "color_temp"})
_KNOWN_MODES = _COLOR_OR_TEMP_MODES | {"onoff", "brightness", "white"}


def unsupported_light_setting(slots, modes):
    """Reject only a known capability mismatch; retain unknown/future modes."""
    if not isinstance(modes, (list, tuple, set, frozenset)) or not modes:
        return False
    if any(not isinstance(mode, str) for mode in modes):
        return False
    modes = set(modes)
    if not modes <= _KNOWN_MODES:
        return False
    if ("color" in slots or "temperature" in slots) and not modes & _COLOR_OR_TEMP_MODES:
        return True
    # HA treats brightness zero as an explicit turn-off even on on/off lights.
    return ("brightness" in slots and modes == {"onoff"}
            and slots["brightness"]["value"] != 0)


class CapabilityAwareLightSet(intent.ServiceIntentHandler):
    """Keep HA matching and service handling; skip known incompatible targets."""

    async def async_handle_states(
        self, intent_obj, match_result, match_constraints, match_preferences=None
    ):
        supported, unsupported = [], []
        for state in match_result.states:
            targets = (unsupported if unsupported_light_setting(
                intent_obj.slots, state.attributes.get("supported_color_modes")
            ) else supported)
            targets.append(state)

        if not unsupported:
            return await super().async_handle_states(
                intent_obj, match_result, match_constraints, match_preferences
            )

        german = intent_obj.language.split("-")[0].lower() == "de"
        if not supported:
            response = intent_obj.create_response()
            response.async_set_error(
                intent.IntentResponseErrorCode.FAILED_TO_HANDLE,
                ("Das ausgewählte Licht unterstützt diese Einstellung nicht."
                 if len(unsupported) == 1 else
                 "Die ausgewählten Lichter unterstützen diese Einstellung nicht.")
                if german else "The selected lights do not support that setting.",
            )
            return response

        # Do not mutate the upstream match result or split a combined request
        # into incompatible partial operations on an individual light.
        response = await super().async_handle_states(
            intent_obj, replace(match_result, states=supported),
            match_constraints, match_preferences
        )
        response.async_set_results(response.success_results, response.failed_results + [
            intent.IntentResponseTarget(
                type=intent.IntentResponseTargetType.ENTITY,
                name=state.name, id=state.entity_id,
            )
            for state in unsupported
        ])
        response.async_set_speech(
            "Ich habe den Auftrag nur an passende Lichter gesendet. Die anderen unterstützen diese Einstellung nicht."
            if german else
            "I sent the request only to compatible lights. The others do not support that setting."
        )
        return response


def register_capability_aware_light_intent(hass: HomeAssistant) -> bool:
    """Replace only the known HA handler, retaining its original tool schema."""
    original = next(
        (handler for handler in intent.async_get(hass) if handler.intent_type == "HassLightSet"),
        None,
    )
    if isinstance(original, CapabilityAwareLightSet):
        return True
    if (type(original) is not intent.ServiceIntentHandler
            or original.domain != "light" or original.service != "turn_on"):
        return False
    try:
        replacement = CapabilityAwareLightSet(
            original.intent_type, original.domain, original.service,
            required_slots=original.required_slots, optional_slots=original.optional_slots,
            required_domains=original.required_domains, required_features=original.required_features,
            required_states=original.required_states, description=original.description,
            platforms=original.platforms, device_classes=original.device_classes,
        )
    except (AttributeError, TypeError):
        # A newer or customized HA handler may have its own capability logic.
        # Preserve it instead of preventing HA startup.
        return False
    intent.async_register(hass, replacement)
    return True


def register_native_clock_continuation(hass: HomeAssistant) -> bool:
    """Let strictly matched, read-only clock queries interrupt an LLM follow-up.

    HA normally skips local matching while an agent requests a continuation.
    Keep that policy for every other intent. Ordinary turns use HA's unmodified
    fallback filter (True means exclude), grammar and response rendering.
    """
    try:
        from functools import wraps
        from hassil import RecognizeResult
        from homeassistant.const import __version__ as ha_version
        from homeassistant.components import conversation
        from homeassistant.components.assist_pipeline import default_pipeline
        from homeassistant.components.assist_pipeline.models import PipelineEvent, PipelineEventType
        from homeassistant.exceptions import Unauthorized
        from homeassistant.helpers.chat_session import async_get_chat_session

        if ha_version not in ("2026.11.2", "2026.12.2"):
            return False
        processor = default_pipeline._DefaultPipelineProcessor
        original = processor.recognize_intent
        if getattr(original, "_nabu_clock_continuation", False):
            return True
        if (original.__module__ != default_pipeline.__name__
                or original.__name__ != "recognize_intent"
                or original.__code__.co_argcount != 4
                or original.__code__.co_kwonlyargcount != 0
                or original.__code__.co_varnames[:4] != (
                    "self", "intent_input", "conversation_id",
                    "conversation_extra_system_prompt")):
            return False
    except (ImportError, AttributeError, TypeError, ValueError):
        return False

    clock_intents = (intent.INTENT_GET_CURRENT_TIME, intent.INTENT_GET_CURRENT_DATE)
    local_agent = "conversation.nabu_ki_lokal"

    @wraps(original)
    async def recognize_intent(self, intent_input, conversation_id, conversation_extra_system_prompt):
        host = self.host
        pipeline = host.pipeline
        # Do not broaden ordinary local action admission or other agents.
        if (host.hass is not hass or not self._intent_agent_only
                or not pipeline.prefer_local_intents
                or pipeline.conversation_engine != local_agent
                or self.intent_agent is None or self.intent_agent.id != local_agent):
            return await original(self, intent_input, conversation_id,
                                  conversation_extra_system_prompt)
        language = self._intent_input_language()
        if language != "de":
            return await original(self, intent_input, conversation_id,
                                  conversation_extra_system_prompt)
        user_input = conversation.ConversationInput(
            text=intent_input, context=host.context, conversation_id=conversation_id,
            device_id=host.device_id, satellite_id=host.satellite_id,
            language=language, agent_id=local_agent,
            extra_system_prompt=conversation_extra_system_prompt,
        )
        agent = conversation.async_get_agent(hass)
        if agent is None:
            return await original(self, intent_input, conversation_id,
                                  conversation_extra_system_prompt)
        # Match once with HA's strict recognizer. Never enable the general
        # fallback or run sentence triggers on a continued turn.
        try:
            if ha_version == "2026.12.2":
                matches = await agent.async_recognize_intents(user_input, strict_intents_only=True)
                # Only the highest-priority match may pass the clock allowlist.
                matched = matches[0] if matches else None
            else:
                matched = await agent.async_recognize_intent(user_input, strict_intents_only=True)
        except Exception:
            _LOGGER.warning("NABU: native clock continuation matching unavailable")
            return await original(self, intent_input, conversation_id,
                                  conversation_extra_system_prompt)
        if (not isinstance(matched, RecognizeResult)
                or matched.intent.name not in clock_intents
                or matched.entities or matched.unmatched_entities):
            return await original(self, intent_input, conversation_id,
                                  conversation_extra_system_prompt)

        host.process_event(PipelineEvent(PipelineEventType.INTENT_START, {
            "engine": local_agent, "language": language, "intent_input": intent_input,
            "conversation_id": conversation_id, "device_id": host.device_id,
            "satellite_id": host.satellite_id, "prefer_local_intents": True,
        }))
        try:
            # Use exactly HA's session ownership and busy checks. Process
            # the already matched result through the native intent consumer,
            # including its own clock handler and localized response template.
            with (
                async_get_chat_session(hass, conversation_id, context=host.context) as session,
                conversation.async_get_chat_log(hass, session, user_input) as chat_log,
            ):
                response = await agent._async_process_intent_result(
                    matched, user_input, chat_log,
                )
                speech = response.speech.get("plain", {}).get("speech", "")
                chat_log.async_add_assistant_content_without_tools(
                    conversation.AssistantContent(
                        agent_id=conversation.HOME_ASSISTANT_AGENT, content=speech,
                    )
                )
                result = conversation.ConversationResult(
                    response=response, conversation_id=session.conversation_id,
                )
        except conversation.ConversationBusyError as err:
            raise default_pipeline.IntentRecognitionError(
                code="intent-busy", message=str(err),
            ) from err
        except Unauthorized as err:
            raise default_pipeline.IntentRecognitionError(
                code="intent-unauthorized", message="Not allowed to continue this conversation",
            ) from err
        except Exception as err:
            # A matched clock failure must not start a second/model turn.
            _LOGGER.warning("NABU: native clock continuation unavailable")
            raise default_pipeline.IntentRecognitionError(
                code="intent-failed", message="Unexpected error during intent recognition",
            ) from err
        host.process_event(PipelineEvent(PipelineEventType.INTENT_END, {
            "processed_locally": True, "intent_output": result.as_dict(),
        }))
        return speech, False

    recognize_intent._nabu_clock_continuation = True
    processor.recognize_intent = recognize_intent
    return True


# The extended mode is an opt-in of the existing HA session, not a second
# conversation store. A quiet microphone still times out after the normal
# 15 seconds. Only a detected speech onset can extend the current turn.
DIALOGUE_SECONDS = 60.0
DIALOGUE_IDLE_SECONDS = 15.0
DIALOGUE_SILENCE_SECONDS = 1.25
DIALOGUE_LIFETIME_SECONDS = 300.0
DIALOGUE_TURNS = 8
DIALOGUE_AGENT = "conversation.nabu_ki_lokal"
DIALOGUE_POLICY = (
    "NABU-Sprachdialog: Beantworte zuerst die letzte Frage oder Korrektur. "
    "Antworte bei einfachen Fragen in ein bis drei kurzen Sätzen; keine lange "
    "Analyse oder Wiederholung. Bei Kritik prüfe die vorige Antwort am konkreten Beispiel. "
    "Nutze frühere persönliche Informationen nur, wenn sie für die aktuelle "
    "Frage relevant und tatsächlich belegt sind. Übernimm Themenwechsel und "
    "Korrekturen sofort. Erfinde keine gehörten Wörter, Produktnamen, Inhalte "
    "oder Systemzustände. Bei unklarer Transkription frage gezielt nach; bei "
    "einem vermuteten Aufnahmeabbruch benenne die Wissensgrenze und bitte "
    "gezielt um den fehlenden Teil, statt über das alte Thema weiterzureden. "
    "Stelle nur nötige Rückfragen, formuliere die Einladung zum Weiterreden "
    "als letzte echte Frage mit Fragezeichen. Keine Gesprächsfrage als "
    "Pflichtanhängsel. Bei komplexen Aufträgen, aktuellen Fakten und "
    "Werkzeugaktionen bleiben die vorhandenen Prüf- und Werkzeugregeln gültig."
)
_DIALOGUE_START = frozenset({
    "gesprächsmodus starten", "gesprächsmodus an", "lass uns reden",
    "lass uns unterhalten", "ich möchte mit dir reden",
})
_DIALOGUE_STOP = frozenset({
    "gesprächsmodus beenden", "gesprächsmodus aus", "gespräch beenden",
    "beende das gespräch", "hör auf zuzuhören",
})


def dialogue_command(text):
    """Match only complete, explicit mode controls, never a quoted substring."""
    normalized = " ".join(text.casefold().strip().rstrip(".!?").split())
    if normalized in _DIALOGUE_START:
        return "start"
    if normalized in _DIALOGUE_STOP:
        return "stop"
    return None


def dialogue_invites_reply(speech):
    """Cover explicit final invitations that HA's punctuation rule misses.

    Ordinary questions already use HA's rule. Keep this deliberately narrow:
    not a general classifier of conversation content or quoted instructions.
    """
    import re
    final = re.split(r"\n\s*\n", speech.strip())[-1].strip()
    return bool(re.match(
        r"(?i)^(?:erzähl(?:e)? mir (?:bitte )?(?:noch mal|noch einmal|weiter|mehr|davon)\b"
        r"|erzähl(?:e)? (?:bitte )?weiter\b|fahr(?:e)? (?:bitte )?fort\b"
        r"|sprich (?:bitte )?weiter\b|sag mir (?:bitte )?mehr\b)",
        final,
    ))


_PRESET_LIGHTS = (
    "light.wohnzimmer_sonne", "light.wohnzimmer_kunterbunt",
    "light.wohnzimmer_sonnenschirm", "light.wohnzimmer_projektor_background",
)
_EXPLICIT_PERCENT = r"(?P<percent>[0-9]{1,3}) *(?:%|prozent)"


def _preset_refinement(text):
    """Recognize a complete, same-turn refinement of a living-room light command."""
    import re

    words = " ".join(text.casefold().split())
    light = r"(?:(?:das )?licht|(?:die )?beleuchtung|(?:(?:die|alle) )?(?:lichter|lampen))"
    command = re.fullmatch(
        rf"(?:mach|schalt)e? (?:bitte )?(?:im wohnzimmer {light}|{light} im wohnzimmer)"
        r" (?:an|ein)[,.]? und zwar[,:]?(?: (?:ähm|äh),?)?(?: (.*?))?[.!]?",
        words,
    )
    if command is None:
        return None

    detail = command[1] or ""
    preset = r"(?:nur )?(?:das )?farbwechsel ?bad"
    match = re.fullmatch(
        rf"{preset}(?:(?P<level>[,.:]? (?:mit )?helligkeit(?: auf)?| (?:mit|auf))"
        rf"(?: (?:{_EXPLICIT_PERCENT}|[0-9]{{1,3}}))?)?",
        detail,
    )
    if match:
        if match["level"] is None:
            return "start_preset", None
        return "preset", int(match["percent"]) if match["percent"] else None
    if detail in ("", "..", "…") or re.fullmatch(
        rf"{preset}(?: aus|, nein|,? oder(?: [\w ….-]+)?)", detail,
    ):
        return "clarify_preset", None
    return None


def _brightness_request(text, pending=None):
    """Only unambiguous full utterances. Never guess a missing number."""
    import re
    words = " ".join(text.lower().split()).rstrip(".!?")
    start = (r"(?:mach|schalt)e? (?:im wohnzimmer )?(?:das )?farbwechsel ?bad "
             r"(?:im wohnzimmer )?(?:an|ein)[.,]? (?:mit )?helligkeit(?: auf)?")
    adjust = (r"(?:stell|setz)e? (?:die )?helligkeit (?:aller |der )?"
              r"(?:lampen|lichter) im wohnzimmer auf")
    for action, prefix in (("preset", start), ("adjust", adjust)):
        match = re.fullmatch(prefix + r"(?: " + _EXPLICIT_PERCENT + r")?", words)
        if match:
            return action, int(match["percent"]) if match["percent"] else None
    if pending and (match := re.fullmatch(_EXPLICIT_PERCENT, words)):
        return pending, int(match["percent"])
    if re.fullmatch(r"(?:um |ähm,? )?stelle? (?:die )?helligkeit (?:aller |der )?"
                    r"(?:lappen|lampen|lichter) (?:beim|im) wohnzimmer auf", words):
        return "unclear", None
    return None


async def _apply_preset_lighting(hass, context, action, pct):
    """Use the installed preset and change brightness only with a percentage."""
    from homeassistant.exceptions import HomeAssistantError
    import asyncio

    preset = action in ("preset", "start_preset")
    automation = "automation.wohnzimmer_farbwechselbad"
    laser = "light.wohnzimmer_projektor_laser"
    targets = _PRESET_LIGHTS
    if not preset and not hass.states.is_state(automation, "on"):
        return "Das Farbwechselbad ist aus. Bitte nenne die einzelnen Lampen.", False
    if preset and not hass.services.has_service("script", "farbwechselbad_starten"):
        return "Das Farbwechselbad ist derzeit nicht verfügbar.", False
    if pct is not None:
        for entity in targets:
            state = hass.states.get(entity)
            if (not state or state.state in ("unknown", "unavailable")
                    or not set(state.attributes.get("supported_color_modes") or ()) &
                    (_COLOR_OR_TEMP_MODES | {"brightness", "white"})):
                return "Ich kann die Helligkeit nicht für alle Lampen einstellen.", False
    try:
        if preset:
            await hass.services.async_call("script", "farbwechselbad_starten", {},
                                           blocking=True, context=context)
        if pct is not None:
            await hass.services.async_call("light", "turn_on", {
                "entity_id": list(targets), "brightness_pct": pct,
            }, blocking=True, context=context)
    except HomeAssistantError:
        if pct is None:
            return "Ich konnte das Farbwechselbad nicht starten.", False
        return "Beim Einstellen ist ein Fehler aufgetreten. Bitte prüfe die Lampen.", False
    for attempt in range(16):
        if attempt:
            await asyncio.sleep(0.1)
        if not (hass.states.is_state(laser, "off")
                and hass.states.is_state(automation, "on")
                and hass.states.get(automation).attributes.get("current", 0)):
            continue
        if all((s := hass.states.get(entity)) and s.state == "on"
               and (pct is None or (
                   isinstance(value := s.attributes.get("brightness"), (float, int))
                   and abs(value - round(255 * pct / 100)) <= 2)) for entity in targets):
            if pct is None:
                return "Farbwechselbad gestartet.", True
            name = "Farbwechselbad" if preset else "Die vier Lampen des Farbwechselbads"
            return f"{name} auf {pct} Prozent.", True
    return "Ich konnte den gewünschten Zustand nicht vollständig bestätigen.", False


def register_native_dialogue_mode(hass: HomeAssistant) -> bool:
    """Bounded local voice dialogue using HA's own session, VAD and result.

    No always-on capture, alternate agent, additional transcript store or
    changes to the ordinary local-intent filter. Unsupported HA versions
    retain their upstream pipeline. The cutoff guard runs before private recall;
    complete private commands still use their unchanged dedicated guard.
    """
    try:
        from contextvars import ContextVar
        from functools import wraps
        import inspect
        import time

        from homeassistant.const import __version__ as ha_version
        from homeassistant.components import conversation
        from homeassistant.components.assist_pipeline import default_pipeline
        from homeassistant.components.assist_pipeline.models import PipelineEvent, PipelineEventType
        from homeassistant.components.assist_pipeline.vad import VoiceCommandSegmenter
        from homeassistant.components.conversation.chat_log import current_chat_log
        from .assist_memory import publish_family_model_result
        from homeassistant.exceptions import Unauthorized
        from homeassistant.helpers.chat_session import async_get_chat_session

        if ha_version not in ("2026.11.2", "2026.12.2"):
            return False
        processor = default_pipeline._DefaultPipelineProcessor
        original_recognize = processor.recognize_intent
        original_stream = processor._speech_to_text_stream
        original_converse = conversation.async_converse
        originals = (original_recognize, original_stream, original_converse)
        if all(getattr(fn, "_nabu_dialogue_hass", None) is hass for fn in originals):
            return True
        if any(getattr(fn, "_nabu_dialogue_hass", None) is not None for fn in originals):
            return False
        # The clock wrapper is already installed. Inspect its actual upstream
        # function, without evaluating Python 3.14 lazy type annotations.
        recognize = inspect.unwrap(original_recognize)
        # Since 2026.12 HA can own endpoint detection in the running pipeline.
        stream_parameters = ("self", "audio_stream", "stt_vad")
        if ha_version == "2026.12.2":
            stream_parameters += ("run", "command_timeout_ms")
        stream_parameters += ("sample_rate", "sample_width")
        if (recognize.__module__ != default_pipeline.__name__
                or not inspect.iscoroutinefunction(recognize)
                or recognize.__code__.co_varnames[:4] != (
                    "self", "intent_input", "conversation_id",
                    "conversation_extra_system_prompt")
                or original_stream.__module__ != default_pipeline.__name__
                or not inspect.isasyncgenfunction(original_stream)
                or tuple(inspect.signature(original_stream, eval_str=False).parameters) != stream_parameters
                or not inspect.iscoroutinefunction(original_converse)
                or original_converse.__code__.co_varnames[:9] != (
                    "hass", "text", "conversation_id", "context", "language",
                    "agent_id", "device_id", "satellite_id", "extra_system_prompt")):
            return False
    except (ImportError, AttributeError, TypeError, ValueError):
        return False

    turn = ContextVar("nabu_native_dialogue_turn", default=None)

    def binding(self):
        host = self.host
        pipe = host.pipeline
        satellite = host.satellite_id
        if (host.hass is not hass or not isinstance(satellite, str)
                or not satellite.startswith("assist_satellite.")
                or host.end_stage != "tts"
                or pipe.conversation_engine != DIALOGUE_AGENT
                or pipe.conversation_language != "de"
                or pipe.stt_engine != "stt.faster_whisper"
                or pipe.tts_engine != "tts.piper"
                or not pipe.prefer_local_intents
                or self.intent_agent is None or self.intent_agent.id != DIALOGUE_AGENT
                or self._conversation_data is None):
            return None
        return (pipe.id, satellite, host.device_id, host.context.user_id)

    def active_mode(self):
        key = binding(self)
        if key is None:
            return None
        mode = getattr(self._conversation_data, "_nabu_dialogue", None)
        if not mode or mode["binding"] != key:
            return None
        if (not self._intent_agent_only or mode["remaining"] <= 0
                or time.monotonic() >= mode["expires"]):
            self._conversation_data._nabu_dialogue = None
            return None
        return mode

    @wraps(original_stream)
    async def stream(self, audio_stream, stt_vad, *args, **kwargs):
        scoped = binding(self) is not None
        self._nabu_endpoint_limited = False
        mode = active_mode(self) if scoped else None
        extend = (scoped and type(stt_vad) is VoiceCommandSegmenter
                  and stt_vad.timeout_seconds == DIALOGUE_IDLE_SECONDS)
        extended = False
        if extend:
            # Preserve the initial no-speech deadline and all native VAD
            # thresholds. Only explicit dialogue extends the pause length.
            if mode is not None:
                stt_vad.silence_seconds = max(stt_vad.silence_seconds, DIALOGUE_SILENCE_SECONDS)

            async def bounded_audio():
                nonlocal extended
                async for chunk in audio_stream:
                    if not extended and stt_vad.in_command:
                        # Keep elapsed time; extend this instance, never the
                        # global default or the idle deadline.
                        stt_vad._timeout_seconds_left += DIALOGUE_SECONDS - DIALOGUE_IDLE_SECONDS
                        stt_vad.timeout_seconds = DIALOGUE_SECONDS
                        extended = True
                    yield chunk
            source = bounded_audio()
        else:
            source = audio_stream
        try:
            async for chunk in original_stream(self, source, stt_vad, *args, **kwargs):
                yield chunk
        finally:
            if scoped and stt_vad is not None:
                self._nabu_endpoint_limited = bool(stt_vad.timed_out)
                _LOGGER.info("NABU voice endpoint: mode=%s extended=%s limit_s=%s timed_out=%s",
                             mode is not None, extended, stt_vad.timeout_seconds,
                             self._nabu_endpoint_limited)

    @wraps(original_converse)
    async def converse(hass, text, conversation_id, context, language=None,
                       agent_id=None, device_id=None, satellite_id=None,
                       extra_system_prompt=None):
        scope = turn.get()
        chat_log = current_chat_log.get()
        if (scope is None or scope["called"] or chat_log is None
                or chat_log.conversation_id != conversation_id
                or scope["conversation_id"] != conversation_id
                or scope["text"] != text
                or scope["host"].hass is not hass or scope["host"].context is not context
                or agent_id != DIALOGUE_AGENT or language != "de"
                or scope["host"].device_id != device_id
                or scope["host"].satellite_id != satellite_id):
            result = await original_converse(
                hass, text, conversation_id, context, language, agent_id,
                device_id, satellite_id, extra_system_prompt)
            # Personal family turns do not use the shared-satellite dialogue
            # scope, but share this existing result hook before INTENT_END.
            return publish_family_model_result(
                result, hass=hass, text=text, conversation_id=conversation_id,
                context=context, agent_id=agent_id, device_id=device_id,
                satellite_id=satellite_id)
        scope["called"] = True
        # Preserve the native extra prompt (including its prior-session
        # reuse semantics); append the policy once and keep it cache-stable.
        extra = extra_system_prompt or chat_log.extra_system_prompt or ""
        if DIALOGUE_POLICY not in extra:
            extra = (extra + "\n" + DIALOGUE_POLICY).strip()
        result = await original_converse(
            hass, text, conversation_id, context, language, agent_id,
            device_id, satellite_id, extra)
        speech = result.response.speech.get("plain", {}).get("speech", "")
        success = (result.response.response_type is not intent.IntentResponseType.ERROR
                   and isinstance(speech, str) and bool(speech.strip()))
        _LOGGER.info("NABU dialogue success=%s reply_chars=%d", success,
                     len(speech) if isinstance(speech, str) else 0)
        mode = scope["mode"]
        if (success and mode is not None and mode["remaining"] > 0
                and time.monotonic() < mode["expires"]):
            # If HA would not itself require an agent-only follow-up, the
            # next turn may use the ordinary native-intent path.
            mode["native_fallback_next"] = not result.continue_conversation
            result.continue_conversation = True
        elif success and not result.continue_conversation and dialogue_invites_reply(speech):
            # Correct the observed imperative-with-period case, using the
            # native result BEFORE the pipeline/satellite consume it.
            result.continue_conversation = True
        return result

    async def respond(self, intent_input, conversation_id, speech, command, mode, keep, *, lighting=None):
        host = self.host
        user_input = conversation.ConversationInput(
            text=intent_input, context=host.context, conversation_id=conversation_id,
            device_id=host.device_id, satellite_id=host.satellite_id,
            language="de", agent_id=DIALOGUE_AGENT, extra_system_prompt=None,
        )
        host.process_event(PipelineEvent(PipelineEventType.INTENT_START, {
            "engine": DIALOGUE_AGENT, "language": "de", "intent_input": intent_input,
            "conversation_id": conversation_id, "device_id": host.device_id,
            "satellite_id": host.satellite_id, "prefer_local_intents": True,
        }))
        try:
            with (
                async_get_chat_session(hass, conversation_id, context=host.context) as session,
                conversation.async_get_chat_log(hass, session, user_input) as chat_log,
            ):
                if lighting is not None:
                    started = time.monotonic()
                    speech, confirmed = await _apply_preset_lighting(hass, host.context, *lighting)
                    operation = "preset start" if lighting[0] == "start_preset" else "brightness"
                    _LOGGER.info("NABU %s confirmed=%s latency_ms=%d", operation, confirmed,
                                 (time.monotonic() - started) * 1000)
                if command == "start":
                    self._conversation_data._nabu_dialogue = {
                        "binding": binding(self),
                        "expires": time.monotonic() + DIALOGUE_LIFETIME_SECONDS,
                        "remaining": DIALOGUE_TURNS, "native_fallback_next": True,
                    }
                elif command == "stop" or not keep:
                    self._conversation_data._nabu_dialogue = None
                elif mode is not None:
                    mode["native_fallback_next"] = True
                response = intent.IntentResponse(language="de")
                response.async_set_speech(speech)
                chat_log.async_add_assistant_content_without_tools(
                    conversation.AssistantContent(agent_id=DIALOGUE_AGENT, content=speech))
                result = conversation.ConversationResult(
                    response=response, conversation_id=session.conversation_id,
                    continue_conversation=keep)
        except conversation.ConversationBusyError as err:
            raise default_pipeline.IntentRecognitionError(
                code="intent-busy", message=str(err)) from err
        except Unauthorized as err:
            raise default_pipeline.IntentRecognitionError(
                code="intent-unauthorized", message="Not allowed to continue this conversation") from err
        # This is the same continuation state used by the native processor.
        self._conversation_data.continue_conversation_agent = DIALOGUE_AGENT if keep else None
        host.process_event(PipelineEvent(PipelineEventType.INTENT_END, {
            "processed_locally": True, "intent_output": result.as_dict(),
        }))
        return speech, False

    @wraps(original_recognize)
    async def recognize_intent(self, intent_input, conversation_id, conversation_extra_system_prompt):
        if binding(self) is None:
            return await original_recognize(
                self, intent_input, conversation_id, conversation_extra_system_prompt)
        mode = active_mode(self)
        data = self._conversation_data
        agent_only = self._intent_agent_only
        pending = getattr(data, "_nabu_brightness", None)
        data._nabu_brightness = None
        pending_action = None
        if (pending and self._intent_agent_only and pending[0] == binding(self)
                and time.monotonic() < pending[1]):
            pending_action = pending[2]
            self._intent_agent_only = False
        # Never route a VAD-truncated command into the device or model path.
        # Do not put an incomplete or potentially private command in the
        # model context; retain only a content-free endpoint marker.
        if getattr(self, "_nabu_endpoint_limited", False):
            if mode is not None:
                mode["remaining"] -= 1
            keep = bool(mode and mode["remaining"] > 0 and time.monotonic() < mode["expires"])
            return await respond(self, "[Aufnahmegrenze erreicht]", conversation_id,
                ("Ich habe die Aufnahmegrenze erreicht und den Beitrag nicht vollständig gehört. "
                 "Bitte wiederhole ihn in kürzeren Abschnitten." if keep else
                 "Ich habe die Aufnahmegrenze erreicht und nicht alles gehört. "
                 "Bitte wiederhole den Auftrag kürzer."),
                None, mode, keep)
        command = dialogue_command(intent_input)
        if command == "start":
            return await respond(self, intent_input, conversation_id,
                "Gesprächsmodus an. Ich höre länger zu. Zum Beenden sage Gespräch beenden.",
                command, mode, True)
        if command == "stop":
            return await respond(self, intent_input, conversation_id,
                "Gespräch beendet.", command, mode, False)

        # A same-turn refinement never consumes a dialogue or brightness follow-up.
        request = None if agent_only else _preset_refinement(intent_input)
        request = request or _brightness_request(intent_input, pending_action)
        # Leave ordinary room commands outside the running preset to HA.
        if (request and request[0] == "adjust" and request[1] is not None
                and not pending_action
                and not hass.states.is_state("automation.wohnzimmer_farbwechselbad", "on")):
            request = None
        if request and (not self._intent_agent_only or pending_action
                        or (mode and mode["native_fallback_next"])):
            action, pct = request
            speech = None
            keep = False
            if action == "clarify_preset":
                speech = ("Was soll mit dem Licht im Wohnzimmer passieren? "
                          "Bitte wiederhole den ganzen Befehl.")
                keep = True
            elif action == "unclear":
                speech = "Welche Lampen und wie viel Prozent? Bitte wiederhole den ganzen Befehl."
                keep = True
            elif action != "start_preset" and (pct is None or not 1 <= pct <= 100):
                speech = ("Auf wie viel Prozent soll ich das Farbwechselbad stellen?"
                          if action == "preset" else
                          "Auf wie viel Prozent sollen die vier Lampen des Farbwechselbads?")
                keep = True
            result = await respond(self, intent_input, conversation_id, speech, None, mode, keep,
                                   lighting=None if keep else (action, pct))
            if keep:
                data._nabu_brightness = (binding(self), time.monotonic() + 30,
                                         action if action in ("preset", "adjust") else None)
            return result

        previous_agent_only = self._intent_agent_only
        if mode is not None:
            mode["remaining"] -= 1
            # Reuse the native command path for an opt-in follow-up which
            # was NOT requested by the model itself. Keep HA's agent-only
            # semantics for real clarification turns.
            if mode["native_fallback_next"]:
                self._intent_agent_only = False
        token = turn.set({"host": self.host, "conversation_id": conversation_id,
                          "text": intent_input, "mode": mode, "called": False})
        try:
            return await original_recognize(
                self, intent_input, conversation_id, conversation_extra_system_prompt)
        finally:
            turn.reset(token)
            self._intent_agent_only = previous_agent_only
            if (mode is not None and (mode["remaining"] <= 0
                    or time.monotonic() >= mode["expires"]
                    or self._conversation_data.continue_conversation_agent != DIALOGUE_AGENT)):
                self._conversation_data._nabu_dialogue = None

    for fn in (stream, converse, recognize_intent):
        fn._nabu_dialogue_hass = hass
    processor._speech_to_text_stream = stream
    converse._nabu_family_result_hass = hass
    conversation.async_converse = converse
    processor.recognize_intent = recognize_intent
    return True


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    @callback
    def register_after_start(started_hass):
        if not register_capability_aware_light_intent(started_hass):
            _LOGGER.warning("Nabu: compatible HassLightSet handler not found; capability guard not installed")

    async_at_started(hass, register_after_start)
    if not register_native_clock_continuation(hass):
        _LOGGER.warning("Nabu: compatible native clock continuation not found; original routing retained")
    options = config.get("nabu_web")
    if isinstance(options, dict) and "memory" in options:
        try:
            from .assist_memory import async_setup_memory

            await async_setup_memory(hass, options["memory"])
        except Exception:
            _LOGGER.warning("Nabu: optional conversation memory setup failed")
    if isinstance(options, dict) and "family" in options:
        try:
            from .family_read import async_setup_family

            await async_setup_family(hass, options["family"])
        except Exception:
            _LOGGER.warning("Nabu: optional family read setup failed")
    if not register_native_dialogue_mode(hass):
        _LOGGER.warning("NABU: compatible native dialogue mode not found; original routing retained")
    return True
