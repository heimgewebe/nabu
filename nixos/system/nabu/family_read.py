"""Account-bound Familiengewebe routes, using the existing scoped HTTP API.

Shared reads stay read-only. Full assistance is a separate explicit device mapping.
The local model proposes through the existing authenticated family API; no arbitrary URL, credential issuance or local family data store.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import asyncio
import json
import logging
import re
import time
from types import MappingProxyType
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from uuid import UUID, uuid4

import aiohttp

_LOGGER = logging.getLogger(__name__)
FAMILY_READ = "nabu_web.family_read"
FAMILY_ENGINE = "nabu_family_read"
FAMILY_ASSIST = "nabu_web.family_assist"
# Set only during the approved, authenticated local Assist pipeline.
FAMILY_MODEL_CONTEXT = ContextVar("nabu_family_model_context", default=None)
FAMILY_FULL_ENGINE = "nabu_family_assist"
ZONE = ZoneInfo("Europe/Berlin")
MAX_BYTES = 512 * 1024
GROUPS = ("events", "tasks", "shopping")
PHRASES = {
    "familienübersicht": ("all", 7),
    "gib mir eine familienübersicht": ("all", 7),
    "was steht heute bei uns an": ("all", 1),
    "was steht heute in der familie an": ("all", 1),
    "familienkalender morgen": ("tomorrow", 1),
    "was steht morgen im familienkalender": ("tomorrow", 1),
    "welche familienaufgaben sind überfällig": ("overdue", 1),
    "was müssen wir noch einkaufen": ("shopping", 7),
    "familienkalender heute": ("events", 1),
    "was steht heute im familienkalender": ("events", 1),
    "familienkalender nächste sieben tage": ("events", 7),
    "welche termine haben wir in den nächsten sieben tagen": ("events", 7),
    "welche familienaufgaben sind offen": ("tasks", 7),
    "familienaufgaben": ("tasks", 7),
    "was steht auf der familieneinkaufsliste": ("shopping", 7),
    "familieneinkaufsliste": ("shopping", 7),
    "was steht auf unserer einkaufsliste": ("shopping", 7),
}


class FamilyUnavailable(Exception):
    """No raw upstream errors or credential-bearing exception strings."""


def native_family_query(text):
    if not isinstance(text, str):
        return None
    return PHRASES.get(" ".join(text.casefold().split()).rstrip("?!.") )


def identity(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", value) is not None


@dataclass(frozen=True)
class Device:
    login: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True)
class FamilyPolicy:
    origin: str
    members: MappingProxyType = field(repr=False)
    pipelines: frozenset
    tts_engines: frozenset
    full_members: MappingProxyType = field(default_factory=lambda: MappingProxyType({}), repr=False)

    @classmethod
    def from_config(cls, config):
        if (not isinstance(config, dict) or not {"origin", "members"} <= set(config)
                or set(config) - {"origin", "members", "full_members", "pipelines", "tts_engines"}):
            raise ValueError("invalid family configuration")
        raw = config["origin"]
        if not isinstance(raw, str) or not raw or len(raw) > 300 or re.search(r"[\s\\]", raw):
            raise ValueError("invalid family origin")
        url = urlsplit(raw)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.path not in ("", "/")
                or url.query or url.fragment or not url.netloc.isascii()
                or url.port is not None and not 1 <= url.port <= 65535
                or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", url.netloc)):
            raise ValueError("explicit HTTPS hostname required")
        logins = set()

        def devices_for(members):
            if not isinstance(members, dict) or len(members) > 64:
                raise ValueError("explicit family account mapping required")
            devices = {}
            for owner, row in members.items():
                if (not identity(owner) or not isinstance(row, dict)
                        or set(row) != {"login", "password"}
                        or not isinstance(row["login"], str)
                        or not re.fullmatch(r"device-[0-9a-f]{32}", row["login"])
                        or not isinstance(row["password"], str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{43}", row["password"])
                        or row["login"] in logins):
                    raise ValueError("invalid or duplicate family account mapping")
                devices[owner] = Device(row["login"], row["password"])
                logins.add(row["login"])
            return MappingProxyType(devices)

        devices = devices_for(config["members"])
        full_devices = devices_for(config.get("full_members", {}))
        if not devices and not full_devices:
            raise ValueError("explicit family account mapping required")
        pipelines = config.get("pipelines", [])
        engines = config.get("tts_engines", [])
        if (not isinstance(pipelines, list) or not all(identity(v) for v in pipelines)
                or not isinstance(engines, list) or any(v != "tts.piper" for v in engines)):
            raise ValueError("invalid family Assist route")
        return cls("https://" + url.netloc, devices,
                   frozenset(pipelines), frozenset(engines), full_devices)

    def permits(self, owner, pipeline):
        return identity(owner) and identity(pipeline) and owner in self.members and pipeline in self.pipelines

    def permits_full(self, owner, pipeline):
        return identity(owner) and identity(pipeline) and owner in self.full_members and pipeline in self.pipelines


def query(data):
    if not isinstance(data, dict) or set(data) - {"group", "days"}:
        raise ValueError("invalid family query")
    group, days = data.get("group", "all"), data.get("days", 7)
    if group not in ("all", *GROUPS) or type(days) is not int or days not in (1, 7, 31):
        raise ValueError("invalid family query")
    return group, days


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("invalid date")
    return date.fromisoformat(value)


def _text(value, limit=200):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("invalid text")
    return value


def _time(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError("invalid timestamp")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp requires timezone")
    return parsed.astimezone(ZONE).isoformat()


def project(raw, start, days, group):
    if (not isinstance(raw, dict) or type(raw.get("schema_version")) is not int
            or raw["schema_version"] != 1 or raw.get("display_zone") != "Europe/Berlin"
            or _date(raw.get("from")) != start
            or _date(raw.get("to_exclusive")) != start + timedelta(days=days)):
        raise ValueError("invalid family snapshot")
    result = {"from": start.isoformat(), "to_exclusive": (start + timedelta(days=days)).isoformat(),
              "display_zone": "Europe/Berlin"}
    for kind in GROUPS if group == "all" else (group,):
        source = raw.get(kind)
        if (not isinstance(source, dict) or not isinstance(source.get("items"), list)
                or len(source["items"]) > 50 or type(source.get("truncated")) is not bool):
            raise ValueError("invalid snapshot group")
        items = []
        invalid = source.get("invalid_count", 0) if kind == "events" else 0
        if type(invalid) is not int or invalid < 0:
            raise ValueError("invalid snapshot completeness")
        for row in source["items"]:
            if not isinstance(row, dict) or row.get("visibility", "shared") != "shared":
                raise ValueError("invalid snapshot entry")
            entry = {"title": _text(row.get("title"))}
            if kind == "events":
                if type(row.get("all_day")) is not bool:
                    raise ValueError("invalid calendar entry")
                begin, end = _date(row.get("start")), _date(row.get("end"))
                if not begin < end:
                    raise ValueError("invalid calendar interval")
                entry.update(start=begin.isoformat(), end=end.isoformat(), all_day=row["all_day"])
                if not row["all_day"]:
                    entry.update(start_at=_time(row.get("start_at")), end_at=_time(row.get("end_at")))
            elif kind == "tasks":
                due = row.get("due")
                entry["due"] = _date(due).isoformat() if due is not None else None
            else:
                entry["quantity"] = _text(row.get("quantity"), 100)
            items.append(entry)
        result[kind] = {"items": items, "truncated": source["truncated"] or invalid > 0}
    return result


async def fetch_snapshot(policy, device, start, days, group):
    # No redirect, ambient proxy, cookies, user-supplied target or plaintext HTTP.
    # No errors, response body or credentials enter logs.
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8),
                trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.get(policy.origin + "/api/v1/widget/snapshot/",
                    params={"from": start.isoformat(), "days": str(days), "scope": "shared"},
                    auth=aiohttp.BasicAuth(device.login, device.password),
                    headers={"Accept": "application/json"}, allow_redirects=False) as response:
                if (response.status != 200 or response.content_type != "application/json"
                        or response.content_length is not None and response.content_length > MAX_BYTES):
                    raise FamilyUnavailable()
                body = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise FamilyUnavailable()
        return project(json.loads(body), start, days, group)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeError, OverflowError):
        raise FamilyUnavailable() from None


def speech(result):
    segments = []
    if "events" in result:
        start = date.fromisoformat(result["from"])
        last = date.fromisoformat(result["to_exclusive"]) - timedelta(days=1)
        if start == last:
            segments.append("Gemeinsamer Kalender am " + start.strftime("%d.%m."))
        else:
            segments.append("Gemeinsamer Kalender vom " + start.strftime("%d.%m.") + " bis " + last.strftime("%d.%m."))
    remaining = 8
    incomplete = False
    for kind, label in (("events", "Termine"), ("tasks", "Offene Aufgaben"), ("shopping", "Einkauf")):
        if kind not in result:
            continue
        if kind == "tasks" and result.get("overdue"):
            label = "Überfällige Familienaufgaben"
        data = result[kind]
        rows = data["items"]
        incomplete = incomplete or data["truncated"] or len(rows) > remaining
        values = []
        for row in rows[:remaining]:
            label_text = row["title"]
            if kind == "events":
                if row["all_day"]:
                    begin = date.fromisoformat(row["start"])
                    label_text = begin.strftime("%d.%m.") + " ganztägig: " + label_text
                else:
                    begin = datetime.fromisoformat(row["start_at"])
                    label_text = begin.strftime("%d.%m. %H:%M Uhr") + ": " + label_text
            elif kind == "tasks" and row["due"]:
                label_text += ", fällig " + date.fromisoformat(row["due"]).strftime("%d.%m.")
            elif kind == "shopping" and row["quantity"]:
                label_text += ", " + row["quantity"]
            values.append(label_text)
        remaining -= len(values)
        if not rows:
            segments.append(label + ": keine Einträge" + (" im vorliegenden Ausschnitt" if data["truncated"] else "") + ".")
        elif values:
            segments.append(label + ": " + "; ".join(values) + ".")
    answer = " ".join(segments)
    if len(answer) > 1600:
        answer = answer[:1600].rsplit(" ", 1)[0] + " …"
        incomplete = True
    if incomplete:
        answer += " Die Übersicht ist unvollständig; weitere Einträge findest du in Familiengewebe."
    return answer



# The server owns all business rules, permissions, transactions and receipts.
# The adapter only translates the HA operation contract and binds the result.
_FULL_PATH = "/api/v1/calendar-assistant/"
_KINDS = ("event", "task", "shopping")
_READ_ACTIONS = frozenset({"search", "get", "day_plan", "operation"})
_WRITE_ACTIONS = {
    "event": frozenset({"create", "update", "remove", "cancel", "restore",
                        "edit_occurrence", "reset_occurrence"}),
    "task": frozenset({"create", "update", "remove", "completion", "claim", "release", "prepare"}),
    "shopping": frozenset({"create", "update", "remove", "completion"}),
}
_OCCURRENCE = frozenset({"cancel", "restore", "edit_occurrence", "reset_occurrence"})


def _uuid_text(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("invalid identity")
    return value


def _revision(value):
    if type(value) is not int or not 1 <= value < 2147483647:
        raise ValueError("invalid revision")
    return value


def _exact_keys(data, required, optional=()):
    if not isinstance(data, dict) or not set(required) <= set(data) or set(data) - set(required) - set(optional):
        raise ValueError("invalid operation fields")


def full_request(data):
    """Return canonical method and payload. No arbitrary path or identity input."""
    if not isinstance(data, dict):
        raise ValueError("invalid family operation")
    kind, action = data.get("kind"), data.get("action")
    if kind not in _KINDS or not isinstance(action, str):
        raise ValueError("invalid family operation")
    base = {"kind", "action"}
    if action in _READ_ACTIONS:
        if action == "operation":
            _exact_keys(data, base | {"operation_id"})
            return "GET", {"kind": kind, "operation_id": _uuid_text(data["operation_id"])}
        scope = data.get("scope", "visible")
        if scope not in ("visible", "shared"):
            raise ValueError("invalid scope")
        params = {"scope": scope}
        if action == "get":
            _exact_keys(data, base | {"item_id"}, {"scope"})
            params["item_id"] = _uuid_text(data["item_id"])
        elif action == "day_plan":
            if kind != "event":
                raise ValueError("invalid day plan")
            _exact_keys(data, base, {"from", "scope"})
            params.update(plan="day", days="1")
        elif kind == "event":
            _exact_keys(data, base, {"from", "days", "scope", "q"})
            days = data.get("days", 7)
            if type(days) is not int or days not in (1, 7, 31):
                raise ValueError("invalid days")
            params["days"] = str(days)
        else:
            optional = {"scope", "q", "status", "responsibility"}
            if kind == "task":
                optional |= {"from", "days"}
            _exact_keys(data, base, optional)
            if "from" in data or "days" in data:
                days = data.get("days")
                if "from" not in data or type(days) is not int or not 1 <= days <= 31:
                    raise ValueError("invalid task date window")
                params["days"] = str(days)
            state = data.get("status", "all")
            if state not in ("all", "open", "done"):
                raise ValueError("invalid status")
            params["status"] = state
            if "responsibility" in data:
                if kind != "task" or data["responsibility"] not in ("mine", "unassigned"):
                    raise ValueError("invalid responsibility")
                params["responsibility"] = data["responsibility"]
        # Shared date normalization: events and dated tasks both forward from.
        if "from" in data:
            params["from"] = _date(data["from"]).isoformat()
        if "q" in data:
            params["q"] = _text(data["q"])
        if kind != "event":
            params["kind"] = kind
        return "GET", params

    if action not in _WRITE_ACTIONS[kind]:
        raise ValueError("invalid mutation")
    base |= {"operation_id"}
    if action == "create":
        _exact_keys(data, base | {"fields", "visibility"})
    elif action == "prepare":
        _exact_keys(data, base | {"event_id", "revision", "fields", "visibility"})
        _uuid_text(data["event_id"])
        _revision(data["revision"])
        _exact_keys(data["fields"], {"title", "lead_days"})
    else:
        required = base | {"item_id", "revision"}
        if action in ("update", "edit_occurrence"):
            required.add("fields")
        if action in _OCCURRENCE:
            required.add("occurrence_date")
        if action == "completion":
            required.add("done")
        _exact_keys(data, required)
        _uuid_text(data["item_id"])
        _revision(data["revision"])
    _uuid_text(data["operation_id"])
    if "visibility" in data and data["visibility"] not in ("shared", "private"):
        raise ValueError("invalid visibility")
    if "occurrence_date" in data:
        _date(data["occurrence_date"])
    if "done" in data and type(data["done"]) is not bool:
        raise ValueError("invalid completion")
    if "fields" in data:
        # Domain fields are validated by the authoritative server. Limit
        # transport to a bounded JSON object; do not infer missing values.
        if (not isinstance(data["fields"], dict) or not data["fields"]
                or len(json.dumps(data["fields"], allow_nan=False, ensure_ascii=False)) > 4096):
            raise ValueError("invalid fields")
    return "POST", dict(data)


class FullRejected(FamilyUnavailable):
    """Definitive rejection, as opposed to unknown write outcome."""


async def full_http(policy, device, method, data):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8),
                trust_env=False, cookie_jar=aiohttp.DummyCookieJar()) as session:
            kwargs = {"params": data} if method == "GET" else {"json": data}
            async with session.request(method, policy.origin + _FULL_PATH,
                    auth=aiohttp.BasicAuth(device.login, device.password),
                    headers={"Accept": "application/json", "X-Familiengewebe-Appearance": "1"},
                    allow_redirects=False, **kwargs) as response:
                if response.status in (400, 401, 403, 404, 409):
                    raise FullRejected()
                if (response.status != 200 or response.content_type != "application/json"
                        or response.content_length is not None and response.content_length > MAX_BYTES):
                    raise FamilyUnavailable()
                body = bytearray()
                async for chunk in response.content.iter_chunked(16384):
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise FamilyUnavailable()
        result = json.loads(body)
        if not isinstance(result, dict) or type(result.get("schema_version")) is not int or result["schema_version"] != 1:
            raise FamilyUnavailable()
        return result
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeError, OverflowError):
        raise FamilyUnavailable() from None


def _receipt(result, kind, operation, *, target=None):
    if (result.get("kind") != kind or result.get("operation_id") != operation
            or result.get("status") not in ("committed", "not_observed")):
        raise ValueError("invalid receipt")
    if result["status"] == "committed":
        item = _uuid_text(result.get("item_id"))
        if target is not None and item != target:
            raise ValueError("wrong receipt target")
    elif "item_id" in result:
        raise ValueError("invalid receipt")
    return result


def _write_readback(result, data):
    kind, action = data["kind"], data["action"]
    if result.get("operation_id") != data["operation_id"]:
        raise ValueError("wrong operation")
    target = data.get("item_id")
    if kind != "event" and result.get("kind") != kind:
        raise ValueError("wrong kind")
    if action == "remove" and kind != "event":
        if result.get("removed") is not True or result.get("item_id") != target:
            raise ValueError("wrong removal")
        return
    row = result["event" if kind == "event" else "item"]
    item = _uuid_text(row["id"])
    revision = _revision(row["revision"])
    if (target is not None and target != item or type(row["owned"]) is not bool
            or row["visibility"] not in ("shared", "private")
            or row["visibility"] == "private" and not row["owned"]
            or (kind == "event" or action in ("create", "update", "prepare")) and not row["owned"]):
        raise ValueError("wrong write target")
    if result.get("replayed") is True:
        # Replay acknowledges the original operation, not today's item state.
        return
    fields = data.get("fields", {})
    expected_visibility = data.get("visibility", fields.get("visibility"))
    if expected_visibility is not None and expected_visibility != row["visibility"]:
        raise ValueError("wrong visibility")
    # Compare configured values, not the inherited display color or resolved
    # default warning interval. An incomplete response is an uncertain write.
    style_keys = {"color": "configured_color", "warning_minutes": "configured_warning_minutes",
                  "important": "important"}
    for key, response_key in style_keys.items():
        if key not in fields:
            continue
        appearance = row.get("appearance")
        if not isinstance(appearance, dict) or response_key not in appearance:
            raise ValueError("missing appearance readback")
        expected = fields[key].upper() if key == "color" else fields[key]
        observed = appearance[response_key]
        if type(observed) is not type(expected) or observed != expected:
            raise ValueError("wrong appearance readback")
    if target is not None and revision != data["revision"] + 1:
        raise ValueError("wrong revision")
    if action == "remove" and row.get("removed") is not True:
        raise ValueError("wrong removal")
    if action == "completion" and row.get("done") is not data["done"]:
        raise ValueError("wrong completion")
    if action == "prepare" and row.get("preparation") is not True:
        raise ValueError("wrong preparation")
    if action in ("claim", "release") and row.get("responsibility") != ("mine" if action == "claim" else "unassigned"):
        raise ValueError("wrong responsibility")



def _read_row(row, scope, *, event_occurrence=False):
    if not isinstance(row, dict):
        raise ValueError("invalid row")
    _text(row["title"])
    _revision(row["revision"])
    _uuid_text(row["event_id"] if event_occurrence else row["id"])
    visibility = row.get("visibility", "shared" if event_occurrence and scope == "shared" else None)
    if visibility not in ("private", "shared") or scope == "shared" and visibility != "shared":
        raise ValueError("invalid projection")
    if not event_occurrence:
        if type(row.get("owned")) is not bool or visibility == "private" and not row["owned"]:
            raise ValueError("invalid ownership")


def _read_group(group, scope, *, event_occurrence=False):
    if (not isinstance(group, dict) or type(group.get("truncated")) is not bool
            or not isinstance(group.get("items"), list) or len(group["items"]) > 50):
        raise ValueError("invalid group")
    for row in group["items"]:
        _read_row(row, scope, event_occurrence=event_occurrence)


def _check_reply_deadlines(plan, scope):
    # Older servers omit this additive section. These are event references,
    # not editable task rows and not occurrences with a revision.
    if "reply_deadlines" not in plan:
        return
    group = plan["reply_deadlines"]
    if (not isinstance(group, dict) or type(group.get("truncated")) is not bool
            or not isinstance(group.get("items"), list) or len(group["items"]) > 50):
        raise ValueError("invalid reply deadlines")
    day = _date(plan["from"])
    for row in group["items"]:
        if not isinstance(row, dict) or row.get("visibility") not in ("private", "shared"):
            raise ValueError("invalid reply deadline")
        if scope == "shared" and row["visibility"] != "shared":
            raise ValueError("invalid reply visibility")
        _uuid_text(row["event_id"])
        _text(row["title"])
        due = _date(row["due"])
        if due > day or row.get("due_state") != ("before_day" if due < day else "on_day"):
            raise ValueError("invalid reply date")


def _readback(result, data):
    kind, action, scope = data["kind"], data["action"], data.get("scope", "visible")
    if action == "get":
        if kind != "event" and result.get("kind") != kind:
            raise ValueError("wrong kind")
        row = result["event" if kind == "event" else "item"]
        _read_row(row, scope)
        if row["id"] != data["item_id"]:
            raise ValueError("wrong target")
    elif kind == "event":
        _read_group(result["events"], scope, event_occurrence=True)
        if action == "day_plan":
            for key in ("tasks", "shopping"):
                _read_group(result[key], scope)
            _check_reply_deadlines(result, scope)
        elif "task_deadlines" in result:
            _read_group(result["task_deadlines"], scope)
    else:
        if result.get("kind") != kind:
            raise ValueError("wrong kind")
        _read_group(result, scope)
        if kind == "task" and "from" in data:
            start = _date(data["from"])
            for row in result["items"]:
                if not 0 <= (_date(row["due"]) - start).days < data["days"]:
                    raise ValueError("task outside requested date window")
    return result


async def full_operation(policy, device, data):
    if isinstance(data, dict) and data.get("action") == "proposal":
        _exact_keys(data, {"action", "schema_version", "reference_day", "proposal"})
        if (type(data["schema_version"]) is not int or data["schema_version"] != 1
                or not isinstance(data["proposal"], dict)
                or len(json.dumps(data["proposal"], ensure_ascii=False, allow_nan=False).encode()) > 4096):
            raise ValueError("invalid proposal")
        _date(data["reference_day"])
        # Explicitly read-only proposal branch; never enter write receipt logic.
        result = await full_http(policy, device, "POST", data)
        if result.get("write_authorized") is not False or not isinstance(result.get("proposal"), dict):
            raise FamilyUnavailable()
        return result
    method, payload = full_request(data)
    if method == "GET":
        result = await full_http(policy, device, method, payload)
        try:
            if data["action"] == "operation":
                return _receipt(result, data["kind"], data["operation_id"])
            return _readback(result, data)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise FamilyUnavailable() from None
    # Never resend an uncertain POST. The existing member-scoped receipt API
    # is the only recovery observation; a receipt is not a current item state.
    try:
        result = await full_http(policy, device, method, payload)
        _write_readback(result, payload)
        return result
    except FullRejected:
        raise
    except (FamilyUnavailable, ValueError, TypeError, KeyError, AttributeError):
        try:
            receipt = await full_http(policy, device, "GET", {
                "kind": payload["kind"], "operation_id": payload["operation_id"]})
            return _receipt(receipt, payload["kind"], payload["operation_id"],
                            target=payload.get("item_id"))
        except (FamilyUnavailable, ValueError, TypeError, KeyError, AttributeError):
            return {"schema_version": 1, "kind": payload["kind"],
                    "operation_id": payload["operation_id"], "status": "unknown"}


class AmbiguousFamilyCommand(ValueError):
    """Spoken rejection for negated, multi-action, or ambiguous family mutations."""


@dataclass
class PendingFamilyConfirmation:
    owner: str
    pipeline: str
    conversation_id: str
    draft: dict
    expires_at: float


class FamilyConfirmationStore:
    """One short-lived owner/pipeline/conversation-bound exact operation."""

    TTL_SECONDS = 60.0
    MAX_ITEMS = 64

    def __init__(self):
        self._items: dict[tuple[str, str, str], PendingFamilyConfirmation] = {}

    def _prune(self, now_mono: float):
        expired = [k for k, v in self._items.items() if v.expires_at <= now_mono]
        for k in expired:
            self._items.pop(k, None)

    def bind_operation(self, *, owner, pipeline, conversation_id, payload, summary, now_mono=None):
        """Keep exactly one validated, immutable proposed operation for this session."""
        if not (identity(owner) and identity(pipeline) and identity(conversation_id)):
            raise ValueError("unbound family confirmation")
        method, canonical = full_request(payload)
        if method != "POST" or not isinstance(summary, str) or not summary:
            raise ValueError("invalid family confirmation")
        now = time.monotonic() if now_mono is None else now_mono
        self._prune(now)
        if len(self._items) >= self.MAX_ITEMS:
            oldest = min(self._items, key=lambda k: self._items[k].expires_at)
            self._items.pop(oldest, None)
        self._items[(owner, pipeline, conversation_id)] = PendingFamilyConfirmation(
            owner=owner, pipeline=pipeline, conversation_id=conversation_id,
            draft={"payload": json.loads(json.dumps(canonical)), "summary": summary},
            expires_at=now + self.TTL_SECONDS,
        )

    def confirm_operation(self, *, owner, pipeline, conversation_id, text, now_mono=None):
        """An explicit separate user turn, never a model-generated confirmation."""
        now = time.monotonic() if now_mono is None else now_mono
        self._prune(now)
        key = (owner, pipeline, conversation_id)
        # Only the immediate next utterance of this authenticated session is
        # eligible. In particular a new question must disarm the old proposal.
        entry = self._items.pop(key, None)
        if entry is None or not isinstance(text, str):
            return None
        command = " ".join(text.casefold().split()).rstrip(".!")
        if command in ("nein", "abbrechen"):
            return ("cancelled",)
        if command != "bestätigen":
            return None
        return ("confirmed_operation", entry.draft["payload"])

    def clear(self, *, owner: str, pipeline: str, conversation_id: str):
        self._items.pop((owner, pipeline, conversation_id), None)

def native_full_query(text):
    """Explicit labelled advanced command format only.

    Free language belongs to the local model tool. Even these legacy,
    explicit commands produce a proposal and require confirmation.
    """
    if not isinstance(text, str):
        return None
    raw_phrase = " ".join(text.split())
    phrase = raw_phrase.rstrip("?!.")
    phrase = re.sub(r"^familiengewebe\s*[:,]\s*", "Familiengewebe ", phrase, flags=re.IGNORECASE)
    lower = phrase.casefold()
    if len(phrase) > 400:
        return ("unsupported",) if lower.startswith("familiengewebe ") else None
    if not lower.startswith("familiengewebe "):
        return None
    if "?" in raw_phrase:
        return ("unsupported",)
    command = phrase[len("familiengewebe "):]
    reads = {"tagesplan": ("day_plan", "event"), "termine": ("search", "event"),
             "aufgaben": ("search", "task"), "einkaufsliste": ("search", "shopping")}
    if command.casefold() in reads:
        return reads[command.casefold()]
    dated = re.fullmatch(r"(tagesplan|termine) (heute|morgen|\d{4}-\d{2}-\d{2})", command, re.IGNORECASE)
    if dated:
        return (*reads[dated[1].casefold()], dated[2].casefold())
    event = re.fullmatch(
        r"(privaten|gemeinsamen) termin anlegen (.+?) am (heute|morgen|\d{4}-\d{2}-\d{2})"
        r"(?: von (\d{2}:\d{2}) bis (\d{2}:\d{2}))?", command, re.IGNORECASE)
    if event:
        if event[4] and event[5] and event[4] >= event[5]:
            return ("unsupported",)
        return ("create_event", "event", event[2], "private" if event[1].casefold() == "privaten" else "shared",
                event[3].casefold(), event[4], event[5])
    add = re.fullmatch(r"(private|gemeinsame) (aufgabe|einkauf) anlegen (.+)", command, re.IGNORECASE)
    if add:
        return ("create", "task" if add[2].casefold() == "aufgabe" else "shopping",
                add[3], "private" if add[1].casefold() == "private" else "shared")
    # Explicit, single-field edits and explicit series/occurrence distinction.
    # A date anchors lookup; the server remains the calendar authority.
    preparation = re.fullmatch(
        r"termin (.+?) am (heute|morgen|\d{4}-\d{2}-\d{2}) vorbereiten (\d{1,3}) tage vorher (.+)",
        command, re.IGNORECASE)
    if preparation:
        return ("prepare", "event", preparation[1], preparation[2].casefold(),
                int(preparation[3]), preparation[4])
    occurrence = re.fullmatch(
        r"termin (.+?) am (heute|morgen|\d{4}-\d{2}-\d{2}) (absagen|wiederherstellen|zurücksetzen|anzeigen)",
        command, re.IGNORECASE)
    if occurrence:
        return ({"absagen": "cancel", "wiederherstellen": "restore",
                 "zurücksetzen": "reset_occurrence", "anzeigen": "get"}[occurrence[3].casefold()],
                "event", occurrence[1], occurrence[2].casefold())
    event_remove = re.fullmatch(r"ganze terminserie (.+?) suchdatum (heute|morgen|\d{4}-\d{2}-\d{2}) löschen",
                                command, re.IGNORECASE)
    if event_remove:
        return ("remove", "event", event_remove[1], event_remove[2].casefold())
    event_edit = re.fullmatch(
        r"(ganze terminserie|terminvorkommen) (.+?) (suchdatum|am) (heute|morgen|\d{4}-\d{2}-\d{2}) ändern (\S+) (.+)",
        command, re.IGNORECASE)
    if event_edit and ((event_edit[1].casefold() == "ganze terminserie") == (event_edit[3].casefold() == "suchdatum")):
        return ("update" if event_edit[1].casefold() == "ganze terminserie" else "edit_occurrence",
                "event", event_edit[2], event_edit[4].casefold(), event_edit[5].casefold(), event_edit[6])
    list_edit = re.fullmatch(r"(aufgabe|einkauf) (.+?) ändern (\S+) (.+)", command, re.IGNORECASE)
    if list_edit:
        return ("update", "task" if list_edit[1].casefold() == "aufgabe" else "shopping",
                list_edit[2], list_edit[3].casefold(), list_edit[4])
    target = re.fullmatch(r"(aufgabe|einkauf) (.+?) (erledigen|öffnen|löschen|übernehmen|freigeben|anzeigen)", command, re.IGNORECASE)
    if target:
        kind = "task" if target[1].casefold() == "aufgabe" else "shopping"
        action = {"erledigen": "completion", "öffnen": "reopen", "löschen": "remove",
                  "übernehmen": "claim", "freigeben": "release", "anzeigen": "get"}[target[3].casefold()]
        return (action, kind, target[2])
    return ("unsupported",)


def _voice_title(title):
    title = _text(title).strip()
    if not title:
        raise AmbiguousFamilyCommand("Bitte nenne einen eindeutigen Eintrag.")
    return title


def _voice_day(value):
    today = datetime.now(ZONE).date()
    if value == "heute":
        return today.isoformat()
    if value == "morgen":
        return (today + timedelta(days=1)).isoformat()
    if value == "übermorgen":
        return (today + timedelta(days=2)).isoformat()
    weekdays = ("montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag")
    if value in weekdays:
        delta = (weekdays.index(value) - today.weekday()) % 7
        return (today + timedelta(days=delta or 7)).isoformat()
    return _date(value).isoformat()


def _voice_fields(kind, field, value):
    """Translate only explicit speech labels; backend validates the values."""
    value = value.strip()
    if field == "titel":
        return {"title": _voice_title(value)}
    if field in ("beginn", "ende", "fälligkeit"):
        key = {"beginn": "start", "ende": "end", "fälligkeit": "due"}[field]
        if (key == "due") != (kind == "task") or kind == "shopping":
            raise ValueError("invalid date field")
        return {key: _voice_day(value.casefold())}
    if field == "zeit" and kind == "event":
        match = re.fullmatch(r"(\d{2}:\d{2}) bis (\d{2}:\d{2})", value, re.IGNORECASE)
        if not match:
            raise ValueError("explicit start and end required")
        return {"start_time": match[1], "end_time": match[2], "zone": "Europe/Berlin"}
    if field == "menge" and kind == "shopping":
        return {"quantity": _text(_voice_title(value), 100)}
    if field == "sichtbarkeit" and value.casefold() in ("privat", "gemeinsam"):
        return {"visibility": "private" if value.casefold() == "privat" else "shared"}
    if field == "wichtigkeit" and value.casefold() in ("ja", "nein"):
        return {"important": value.casefold() == "ja"}
    if field == "farbe":
        return {"color": "" if value.casefold() == "standard" else _text(value, 30)}
    if field == "vorwarnzeit" and kind != "shopping":
        return {"warning_minutes": None if value.casefold() == "keine" else int(value)}
    if field == "wiederholung" and kind != "shopping":
        # Series count and frequency may need to change atomically.
        match = re.fullmatch(r"(.+?)(?: anzahl (\d{1,3}))?", value.casefold())
        frequency = {"keine": "none", "täglich": "daily", "wöchentlich": "weekly",
                     "monatlich": "monthly", "jährlich": "yearly", "alle zwei wochen": "fort14",
                     "montag bis freitag": "weekday", "erster sonntag im monat": "firstsu",
                     "sieben tage nach erledigung": "after7"}.get(match[1]) if match else None
        if not frequency or (kind == "event" and frequency not in ("none", "daily", "weekly", "monthly", "yearly")):
            raise ValueError("invalid repetition")
        fields = {"frequency": frequency}
        if kind == "event":
            if frequency == "none":
                fields["repeat_count"] = 1
            elif not match[2]:
                raise ValueError("explicit repeat count required")
            else:
                fields["repeat_count"] = int(match[2])
        elif match[2]:
            raise ValueError("task repetition has no count")
        return fields
    raise ValueError("unsupported field")


async def _voice_event_target(execute, title, day, *, series, scope="visible", days=None):
    # For series actions, a 31-day window can contain several occurrences of
    # one definition. Never choose between different definitions.
    result = await execute({"kind": "event", "action": "search", "q": title,
                            "from": day, "days": days if days is not None else (31 if series else 1),
                            "scope": "shared" if scope == "shared" else "visible"})
    section = result["events"]
    if section.get("truncated") is not False:
        return None
    candidates = {}
    for row in section["items"]:
        if row["title"].casefold() != title.casefold() or (scope == "private" and row.get("visibility") != "private"):
            continue
        key = _uuid_text(row["event_id"])
        revision = _revision(row["revision"])
        if key in candidates and candidates[key]["revision"] != revision:
            return None
        candidates[key] = row
    if len(candidates) != 1:
        return None
    if not series and sum(row["title"].casefold() == title.casefold()
                          for row in section["items"]) != 1:
        return None
    target = next(iter(candidates.values()))
    item_id = target["event_id"]
    result = await execute({"kind": "event", "action": "get", "item_id": item_id})
    definition = result["event"]
    if definition["revision"] != target["revision"] or definition["title"].casefold() != title.casefold():
        return None
    return definition, target


def _format_voice_read(result, kind, action, *, private_only=False):
    if action == "day_plan":
        groups = [(k, result[k]) for k in ("events", "tasks", "shopping")]
        replies = result.get("reply_deadlines")
        if replies and (replies["items"] or replies["truncated"]):
            # State the outstanding deadlines before long lists consume the speech budget.
            groups.insert(0, ("reply_deadlines", replies))
    elif kind == "event":
        groups = [("events", result["events"])]
    else:
        groups = [(kind, result)]
    segments = []
    for label, group in groups:
        rows = group["items"]
        if private_only:
            rows = [row for row in rows if row.get("visibility") == "private"]
        names = []
        for row in rows[:8]:
            name = _text(row["title"])
            if label == "events":
                name = (_time(row["start_at"])[:16].replace("T", " ") + " Uhr: " + name
                        if row.get("start_at") else str(row.get("start", "")) + " ganztägig: " + name)
            elif label == "reply_deadlines":
                name += ", Antwort bis " + _date(row["due"]).strftime("%d.%m.%Y")
            elif row.get("due"):
                name += ", fällig " + _date(row["due"]).strftime("%d.%m.")
            elif row.get("quantity"):
                name += ", " + _text(row["quantity"], 100)
            names.append(name)
        suffix = " (Ausschnitt)" if group.get("truncated") or len(rows) > 8 else ""
        label = {"events": "Termine", "tasks": "Aufgaben", "task": "Aufgaben",
                 "shopping": "Einkauf", "reply_deadlines": "Offene Rückmeldungen"}[label]
        empty = "im Ausschnitt keine passenden Einträge; weitere möglich" if group.get("truncated") else "keine Einträge"
        segments.append(label + ": " + ("; ".join(names) if names else empty) + (suffix if names else ""))
    return ". ".join(segments)[:1600]


async def full_voice(execute, command):
    """Explicit labelled command: reads or a typed preview, never a write."""
    action = command[0]
    if action == "unsupported":
        return "Diesen Familiengewebe-Befehl kann ich noch nicht eindeutig ausführen."
    if action == "clarify":
        return command[1]
    kind = command[1]
    if action in ("search", "day_plan"):
        query = {"kind": kind, "action": action}
        if kind != "event":
            query["status"] = "open"
        elif len(command) > 2:
            query["from"] = _voice_day(command[2])
            if action == "search":
                query["days"] = 1
        result = await execute(query)
        return _format_voice_read(result, kind, action)
    title = _voice_title(command[2])
    op = str(uuid4())
    if action in ("create", "create_event"):
        fields = {"title": title}
        if action == "create_event":
            fields["start"] = _voice_day(command[4])
            if command[5] is not None:
                fields.update(start_time=command[5], zone="Europe/Berlin")
                if command[6] is not None:
                    fields["end_time"] = command[6]
                else:
                    fields["open_end"] = True
        data = {"action": "create", "kind": kind, "operation_id": op,
                "fields": fields, "visibility": command[3]}
    elif kind == "event":
        day = _voice_day(command[3])
        selected = await _voice_event_target(execute, title, day,
                                             series=action in ("remove", "update", "restore", "reset_occurrence"))
        if selected is None:
            return "Kein eindeutiger Termin. Nichts geändert."
        definition, occurrence = selected
        if action == "get":
            when = (_time(occurrence["start_at"])[:16].replace("T", " ") + " Uhr"
                    if occurrence.get("start_at") else _date(occurrence["start"]).isoformat() + " ganztägig")
            return "Termin: " + _text(occurrence["title"]) + ", " + when
        if not definition["owned"]:
            return "Dieser Termin gehört nicht zu deinem persönlichen Änderungsbereich."
        data = {"kind": "event", "action": action, "operation_id": op,
                "item_id": definition["id"], "revision": definition["revision"]}
        if action in _OCCURRENCE:
            # For restore/reset the named original date may be absent from
            # the projection. The series definition is still the target.
            data["occurrence_date"] = (_date(occurrence["occurrence_date"]).isoformat()
                                       if action in ("cancel", "edit_occurrence") else day)
        if action in ("update", "edit_occurrence"):
            data["fields"] = _voice_fields(kind, command[4], command[5])
        elif action == "prepare":
            data = {"kind": "task", "action": "prepare", "operation_id": op,
                    "event_id": definition["id"], "revision": definition["revision"],
                    "visibility": definition["visibility"],
                    "fields": {"lead_days": command[4], "title": _voice_title(command[5])}}
    else:
        if action in ("claim", "release") and kind != "task":
            return "Nur gemeinsame Aufgaben haben eine Zuständigkeit."
        query = {"kind": kind, "action": "search", "q": title}
        if action in ("claim", "release"):
            query.update(scope="shared", status="open")
        elif action in ("completion", "reopen"):
            query["status"] = "open" if action == "completion" else "done"
        result = await execute(query)
        rows = result["items"]
        if result.get("truncated") is not False or len(rows) != 1 or rows[0]["title"].casefold() != title.casefold():
            return "Kein eindeutiger Eintrag. Nichts geändert."
        row = rows[0]
        if action in ("completion", "reopen") and row["done"] is not (action == "reopen"):
            return "Kein eindeutiger Eintrag. Nichts geändert."
        if action == "get":
            return _text(row["title"]) + (", erledigt." if row["done"] else ", offen.")
        data = {"kind": kind, "action": "completion" if action == "reopen" else action,
                "item_id": _uuid_text(row["id"]), "revision": _revision(row["revision"]),
                "operation_id": op}
        if action in ("completion", "reopen"):
            data["done"] = action == "completion"
        elif action == "update":
            data["fields"] = _voice_fields(kind, command[3], command[4])
    method, canonical = full_request(data)
    if method != "POST":
        raise FamilyUnavailable()
    description = {"create": "Anlegen", "create_event": "Anlegen", "remove": "Löschen",
                   "completion": "Erledigen", "reopen": "Wieder öffnen", "update": "Ändern",
                   "cancel": "Vorkommen absagen", "restore": "Vorkommen wiederherstellen",
                   "edit_occurrence": "Vorkommen ändern", "reset_occurrence": "Vorkommen zurücksetzen",
                   "prepare": "Vorbereitungsaufgabe anlegen", "claim": "Übernehmen",
                   "release": "Freigeben"}.get(action, action)
    summary = f"{description}: {title}"
    if kind == "event" and action in ("remove", "update"):
        summary = "Gesamte Terminserie: " + summary
    if data.get("visibility"):
        summary += " (privat)" if data["visibility"] == "private" else " (gemeinsam)"
    if data.get("occurrence_date"):
        summary += ", Vorkommen " + data["occurrence_date"]
    if canonical.get("fields"):
        # Creation already names its new title; updates and preparation must
        # display the replacement/new title as well as the existing target.
        details = ", ".join(
            f"{'Titel' if key == 'title' else key}: {value}"
            for key, value in canonical["fields"].items()
            if key != "title" or action not in ("create", "create_event")
        )
        if details:
            summary += ", " + details
    return {"payload": canonical, "summary": summary,
            "speech": "Vorschlag: " + summary + ". Sag bestätigen, um ihn auszuführen, oder abbrechen."}


def _model_write_summary(payload, target=None):
    """Describe exactly the canonical operation, never a parallel summary."""
    kind, action = payload["kind"], payload["action"]
    label = {"event": "Termin", "task": "Aufgabe", "shopping": "Einkauf"}[kind]
    if action == "create":
        fields = payload["fields"]
        title = _voice_title(fields["title"])
        visibility = payload["visibility"]
        labels = {"start": "Datum", "start_time": "Beginn", "end_time": "Ende",
                  "zone": "Zeitzone", "due": "fällig", "quantity": "Menge"}
        allowed = {"event": {"title", "start", "start_time", "end_time", "zone", "open_end"},
                   "task": {"title", "due"}, "shopping": {"title", "quantity"}}[kind]
        if set(fields) - allowed:
            raise FamilyUnavailable()
        details = []
        for field in labels:
            if field in fields:
                details.append(labels[field] + ": " + _text(fields[field]))
        if "open_end" in fields:
            if fields["open_end"] is not True:
                raise FamilyUnavailable()
            details.append("Ende offen")
        if kind == "event" and "start_time" not in fields:
            details.append("ganztägig")
        verb = "anlegen"
    else:
        if not isinstance(target, dict):
            raise FamilyUnavailable()
        title = _voice_title(target["title"])
        visibility = target["visibility"]
        details = []
        if kind == "event":
            if target.get("frequency") != "none":
                raise FamilyUnavailable()
            details.append("Datum: " + _date(target["start"]).isoformat())
            if target.get("start_at"):
                details.append("Beginn: " + _time(target["start_at"]))
        elif kind == "task" and target.get("due"):
            details.append("Fällig: " + _date(target["due"]).isoformat())
        verb = "löschen" if action == "remove" else "als erledigt markieren"
    if visibility not in ("private", "shared"):
        raise FamilyUnavailable()
    summary = f"{label} „{title}“ ({'privat' if visibility == 'private' else 'gemeinsam'})"
    if details:
        summary += ", " + ", ".join(details)
    return summary + " " + verb


def normalize_voice_proposal(candidate):
    """Default voice reads to the narrower authorized projection.

    The local model can explicitly request either private or all visible
    entries. Omitted scope may never silently expose own private information.
    A specified event or task date without a range means one day, not the next week.
    This is structured contract normalization, not natural-language parsing.
    """
    if not isinstance(candidate, dict):
        raise FamilyUnavailable()
    result = dict(candidate)
    intent = result.get("intent")
    if intent in ("search", "day_plan"):
        scope = result.get("visibility", "unspecified")
        if scope in ("unspecified", "shared"):
            result["visibility"] = "shared"
        elif scope == "visible":
            result["visibility"] = "unspecified"  # existing server visible contract
        elif scope != "private":
            raise FamilyUnavailable()
    elif result.get("visibility") == "visible":
        raise FamilyUnavailable()
    if (intent in ("search", "remove", "completion") and result.get("kind") in ("event", "task")
            and result.get("day") and "days" not in result):
        result["days"] = 1
    return result


async def prepare_model_family_proposal(execute, candidate, *, today=None):
    """Ask the authoritative Familienweber to validate the local model proposal.

    No raw user utterance is parsed here. Reads use permitted projections;
    writes are only prepared and returned to the native confirmation owner.
    """
    day = today or datetime.now(ZONE).date()
    candidate = normalize_voice_proposal(candidate)
    result = await execute({"action": "proposal", "schema_version": 1,
                            "reference_day": day.isoformat(), "proposal": candidate})
    if result.get("write_authorized") is not False or not isinstance(result.get("proposal"), dict):
        raise FamilyUnavailable()
    intent = result["proposal"]
    mode = intent.get("mode")
    if mode == "none":
        return {"speech": _text(intent.get("reply") or "Keine Aktion vorgeschlagen.", 1600)}
    if mode == "clarify":
        return {"speech": _text(intent.get("clarification") or "Bitte genauer angeben.", 1600)}
    if mode != "action":
        raise FamilyUnavailable()
    kind, action = intent.get("kind"), intent.get("action")
    if (not isinstance(kind, str) or kind not in _KINDS
            or action not in ("search", "day_plan", "create", "completion", "remove")
            or action == "day_plan" and kind != "event"
            or action == "completion" and kind == "event"):
        raise FamilyUnavailable()
    scope = intent.get("read_scope", "visible")
    if scope not in ("visible", "shared", "private"):
        raise FamilyUnavailable()
    read_scope = "shared" if scope == "shared" else "visible"
    # Bind the authoritative event projection to the structured request before
    # looking up any title. A missing/wider/shifted window is not a fallback.
    if kind == "event" and action in ("search", "day_plan", "remove"):
        if candidate.get("intent") != action or candidate.get("kind") != kind:
            raise FamilyUnavailable()
        expected_day = (candidate.get("day") or day.isoformat()).strip()
        expected_days = 1 if action == "day_plan" else candidate.get("days", 7)
        if (intent.get("day") != expected_day or type(expected_days) is not int
                or type(intent.get("days")) is not int or intent["days"] != expected_days):
            raise FamilyUnavailable()
        if expected_days not in (1, 7, 31):
            return {"speech": "Bitte wähle einen, sieben oder 31 Tage."}
        if action == "remove":
            expected_scope = {"shared": "shared", "private": "private",
                              "unspecified": "visible"}.get(candidate.get("visibility", "unspecified"))
            if expected_scope != scope:
                raise FamilyUnavailable()
    if kind in ("task", "shopping") and action in ("search", "completion", "remove"):
        if candidate.get("intent") != action or candidate.get("kind") != kind:
            raise FamilyUnavailable()
        expected_scope = {"shared": "shared", "private": "private",
                          "unspecified": "visible"}.get(candidate.get("visibility", "unspecified"))
        expected_day = (candidate.get("day") or "").strip()
        expected_days = candidate.get("days", 7)
        if (scope != expected_scope or intent.get("day", "") != expected_day
                or kind == "shopping" and expected_day):
            raise FamilyUnavailable()
        if expected_day and (kind != "task" or type(expected_days) is not int
                             or not 1 <= expected_days <= 31 or type(intent.get("days")) is not int
                             or intent["days"] != expected_days
                             or action != "search" and expected_days != 1):
            raise FamilyUnavailable()
    if action in ("search", "day_plan"):
        expected_scope = {"shared": "shared", "private": "private", "unspecified": "visible"}.get(candidate.get("visibility"))
        if expected_scope != scope:
            raise FamilyUnavailable()
        query = {"kind": kind, "action": action, "scope": read_scope}
        if kind == "event":
            query["from"] = expected_day
            if action == "search":
                query["days"] = expected_days
        else:
            query["status"] = "open"
            if kind == "task" and expected_day:
                query.update({"from": expected_day, "days": expected_days})
        if action == "search" and intent.get("query"):
            query["q"] = intent["query"]
        response = await execute(query)
        description = {"shared": "Gemeinsame Einträge", "private": "Eigene private Einträge",
                       "visible": "Gemeinsame und eigene private Einträge"}[scope]
        return {"speech": description + ". " + _format_voice_read(response, kind, action, private_only=scope == "private")}
    if intent.get("needs_confirmation") is not True:
        raise FamilyUnavailable()
    payload = {"kind": kind, "action": action, "operation_id": str(uuid4())}
    target = None
    if action == "create":
        payload.update(fields=intent["fields"], visibility=intent["visibility"])
    elif action in ("completion", "remove"):
        title = _voice_title(intent["query"])
        if kind == "event":
            if action != "remove":
                raise FamilyUnavailable()
            selected = await _voice_event_target(execute, title, expected_day, series=True,
                                                 scope=scope, days=expected_days)
            if selected is None or not selected[0]["owned"]:
                return {"speech": "Kein eindeutiger eigener Termin. Nichts geändert."}
            definition, _occurrence = selected
            # A natural-language removal does not distinguish an occurrence,
            # a suffix of a recurrence, or the entire definition. The existing
            # explicit commands remain the safe path for series and occurrences.
            if definition.get("frequency") != "none":
                return {"speech": "Einzelvorkommen oder ganze Terminserie? Bitte nutze den eindeutigen Familiengewebe-Befehl. Nichts geändert."}
            if ((scope == "private" and definition.get("visibility") != "private")
                    or (scope == "shared" and definition.get("visibility") != "shared")):
                return {"speech": "Die Sichtbarkeit ist nicht eindeutig. Nichts geändert."}
            target = definition
            payload.update(item_id=definition["id"], revision=definition["revision"])
        else:
            query = {"kind": kind, "action": "search", "q": title, "scope": read_scope}
            if kind == "task" and expected_day:
                query.update({"from": expected_day, "days": 1})
            if action == "completion":
                query["status"] = "open"
            response = await execute(query)
            rows = [row for row in response["items"] if row["title"].casefold() == title.casefold()
                    and (scope != "private" or row.get("visibility") == "private")]
            if response.get("truncated") is not False or len(rows) != 1:
                return {"speech": "Kein eindeutiger Eintrag. Nichts geändert."}
            row = rows[0]
            if action == "remove" and not row.get("owned"):
                return {"speech": "Dieser Eintrag gehört nicht zu deinem persönlichen Änderungsbereich."}
            payload.update(item_id=row["id"], revision=row["revision"])
            if action == "completion":
                payload["done"] = True
            target = row
    else:
        raise FamilyUnavailable()
    method, canonical = full_request(payload)
    if method != "POST":
        raise FamilyUnavailable()
    summary = _model_write_summary(canonical, target)
    return {"speech": "Vorschlag: " + summary + ". Sag bestätigen, um ihn auszuführen, oder abbrechen.",
            "payload": canonical, "summary": summary}


async def execute_confirmed_family_proposal(execute, payload):
    """The already bound exact operation, only after an authenticated user confirmation."""
    try:
        result = await execute(payload)
    except FullRejected:
        return "Familiengewebe hat die Änderung abgelehnt. Bitte den aktuellen Eintrag prüfen."
    if result.get("status") == "committed" or result.get("replayed") is True:
        return "Die Operation wurde registriert. Der aktuelle Eintrag ist nicht erneut bestätigt."
    if result.get("status") in ("unknown", "not_observed"):
        return ("Änderung nicht sicher bestätigt. Bitte erst den Eintrag prüfen, nicht erneut ausführen. "
                "Operations-ID: " + payload["operation_id"])
    # The canonical POST envelope does not distinguish a one-off definition
    # from a recurring definition. The confirmed preview already states scope;
    # the receipt proves the operation, not a series-specific assertion.
    return "Familiengewebe hat die Änderung bestätigt."


async def async_setup_family(hass, config):
    from homeassistant.core import SupportsResponse
    from homeassistant.exceptions import HomeAssistantError
    from .assist_memory import install_private_recall

    try:
        policy = FamilyPolicy.from_config(config)
    except (ValueError, TypeError):
        _LOGGER.warning("NABU family: invalid explicit configuration")
        return False

    async def read(owner, group, days):
        if not identity(owner) or owner not in policy.members:
            raise FamilyUnavailable()
        user = await hass.auth.async_get_user(owner)
        if user is None or not user.is_active or user.system_generated:
            raise FamilyUnavailable()
        # Voice-only intents keep the service's existing input contract.
        start = datetime.now(ZONE).date()
        if group == "tomorrow":
            return await fetch_snapshot(policy, policy.members[owner], start + timedelta(days=1), 1, "events")
        if group == "overdue":
            result = await fetch_snapshot(policy, policy.members[owner], start, 1, "tasks")
            rows = result["tasks"]
            rows["items"] = [r for r in rows["items"] if r["due"] and r["due"] < start.isoformat()]
            result["overdue"] = True
            return result
        return await fetch_snapshot(policy, policy.members[owner], start, days, group)

    async def service(call):
        try:
            group, days = query(dict(call.data))
            return await read(call.context.user_id, group, days)
        except (ValueError, FamilyUnavailable):
            raise HomeAssistantError("NABU family: Zugriff oder Abruf nicht verfügbar") from None

    async def assist(owner, data):
        if not identity(owner) or owner not in policy.full_members:
            raise FamilyUnavailable()
        user = await hass.auth.async_get_user(owner)
        if user is None or not user.is_active or user.system_generated:
            raise FamilyUnavailable()
        return await full_operation(policy, policy.full_members[owner], data)

    async def assist_service(call):
        try:
            return await assist(call.context.user_id, dict(call.data))
        except (ValueError, FamilyUnavailable, TypeError):
            raise HomeAssistantError("NABU family: Zugriff oder Operation nicht verfügbar") from None

    hass.data[FAMILY_READ] = (policy, read)
    hass.services.async_register("nabu_web", "family_read", service, supports_response=SupportsResponse.ONLY)
    if policy.full_members:
        hass.data[FAMILY_ASSIST] = (policy, assist)
        hass.services.async_register("nabu_web", "family_assist", assist_service,
                                     supports_response=SupportsResponse.ONLY)
    if policy.pipelines and not install_private_recall(hass, None, None, reuse_existing=True):
        _LOGGER.warning("NABU family: native Assist unavailable; authenticated service remains available")
    return True
