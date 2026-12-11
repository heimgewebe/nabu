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

        if ha_version != "2026.11.2":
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
    return True
