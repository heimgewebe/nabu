"""Account-bound Familiengewebe routes, using the existing scoped HTTP API.

Shared reads stay read-only. Full assistance is a separate explicit device mapping.
No model tool, URL argument, credential issuance or local family data store.
"""
from __future__ import annotations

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
            _exact_keys(data, base, {"scope", "q", "status", "responsibility"})
            state = data.get("status", "all")
            if state not in ("all", "open", "done"):
                raise ValueError("invalid status")
            params["status"] = state
            if "responsibility" in data:
                if kind != "task" or data["responsibility"] not in ("mine", "unassigned"):
                    raise ValueError("invalid responsibility")
                params["responsibility"] = data["responsibility"]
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
    return result


async def full_operation(policy, device, data):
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


_NEGATION_RE = re.compile(
    r"\b(?:nicht|nichts|nie|niemals|kein|keine|keinen|keinem|keiner|keines|ohne)\b",
    re.IGNORECASE,
)
_MULTI_CMD_RE = re.compile(
    r"\b(?:und|oder|sowie|außerdem|danach|anschließend)\b|;",
    re.IGNORECASE,
)
_QUESTION_START_RE = re.compile(
    r"^(?:wie|was|wann|wo|warum|wieso|weshalb|wer|welche[rsmn]?|"
    r"kann\s+ich|können\s+wir|könnte\s+ich|könnten\s+wir|würdest\s+du|"
    r"wenn\s+ich|angenommen)\b",
    re.IGNORECASE,
)
_SOLL_ICH_RE = re.compile(r"^(?:soll\s+ich|sollen\s+wir|sollte\s+ich)\b", re.IGNORECASE)
_PRIVATE_VIS_RE = re.compile(
    r"\b(?:privat(?:e|en|er|es)?|nur\s+für\s+mich|persönlich(?:e|en)?)\b",
    re.IGNORECASE,
)
_SHARED_VIS_RE = re.compile(
    r"\b(?:gemeinsam(?:e|en|er|es)?|unsere(?:r|n|m)?|familien(?:termin|aufgabe|kalender|einkaufsliste)?|"
    r"für\s+(?:uns|alle|die\s+familie))\b",
    re.IGNORECASE,
)
_WEEKDAYS = {
    "montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3,
    "freitag": 4, "samstag": 5, "sonnabend": 5, "sonntag": 6,
}
_WEEKDAY_LABELS = {
    0: "Montag", 1: "Dienstag", 2: "Mittwoch", 3: "Donnerstag",
    4: "Freitag", 5: "Samstag", 6: "Sonntag",
}
_MONTHS = {
    "januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4,
    "mai": 5, "juni": 6, "juli": 7, "august": 8, "september": 9,
    "oktober": 10, "november": 11, "dezember": 12,
}
_AMBIGUOUS_WEEKDAY_RE = re.compile(
    r"\b(?:am\s+)?(nächste[nrsm]?|kommende[nrsm]?|diese[nrsm]?|übernächste[nrsm]?)\s+("
    + "|".join(_WEEKDAYS) + r")\b",
    re.IGNORECASE,
)
_VAGUE_TIME_RE = re.compile(
    r"\b(?:irgendwann|bald|demnächst|nächste\s+woche|gelegentlich)\b",
    re.IGNORECASE,
)
_DE_DATE_RE = re.compile(
    r"\b(?:am\s+)?(\d{1,2})\.\s*(?:(\d{1,2})\.|(" + "|".join(_MONTHS) + r"))\s*(\d{4})?(?!\d)",
    re.IGNORECASE,
)
_ISO_DATE_RE = re.compile(r"\b(?:am\s+)?(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_REL_DAY_RE = re.compile(r"\b(heute|morgen|übermorgen)\b", re.IGNORECASE)
_PLAIN_WEEKDAY_RE = re.compile(r"\b(?:am\s+)?(" + "|".join(_WEEKDAYS) + r")\b", re.IGNORECASE)
_TIME_RANGE_RE = re.compile(
    r"\b(?:von\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr\s*)?(?:bis|-)\s*(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr)?\b",
    re.IGNORECASE,
)
_TIME_SINGLE_RE = re.compile(r"\b(?:um|ab)\s+(\d{1,2})(?:[:.](\d{2}))?\s*(?:uhr)?\b", re.IGNORECASE)
_ALL_DAY_RE = re.compile(r"\b(?:ganztägig|ganztags|den\s+ganzen\s+tag)\b", re.IGNORECASE)


def _strip_spans(text, spans):
    kept = [sp for sp in spans if sp is not None]
    out = text
    for start, end in sorted(kept, reverse=True):
        out = out[:start] + " " + out[end:]
    return " ".join(out.split())


def _explicit_visibility(text):
    has_priv = bool(_PRIVATE_VIS_RE.search(text))
    has_shared = bool(_SHARED_VIS_RE.search(text))
    if has_priv and not has_shared:
        return "private"
    if has_shared and not has_priv:
        return "shared"
    return None


def _resolve_natural_date(phrase, today):
    """Return (iso_date, span, clarify_question). Never slice via casefold()."""
    amb = _AMBIGUOUS_WEEKDAY_RE.search(phrase)
    if amb:
        wd = _WEEKDAYS[amb[2].casefold()]
        delta = (wd - today.weekday()) % 7
        d1 = today + timedelta(days=delta or 7)
        d2 = d1 + timedelta(days=7)
        label = _WEEKDAY_LABELS[wd]
        return None, amb.span(), (
            f"Meinst du {label}, den {d1.strftime('%d.%m.%Y')}, oder {label}, den {d2.strftime('%d.%m.%Y')}?"
        )
    vague = _VAGUE_TIME_RE.search(phrase)
    if vague:
        return None, vague.span(), "Für welches konkrete Datum soll ich den Termin anlegen?"
    iso_m = _ISO_DATE_RE.search(phrase)
    if iso_m:
        try:
            return date.fromisoformat(iso_m[1]).isoformat(), iso_m.span(), ""
        except ValueError:
            return None, iso_m.span(), "Das Datum ist ungültig. Welches Datum meinst du?"
    de_m = _DE_DATE_RE.search(phrase)
    if de_m:
        day_n = int(de_m[1])
        mon_n = int(de_m[2]) if de_m[2] else _MONTHS[de_m[3].casefold()]
        yr_n = int(de_m[4]) if de_m[4] else today.year
        try:
            cand = date(yr_n, mon_n, day_n)
            if not de_m[4] and cand < today:
                cand = date(yr_n + 1, mon_n, day_n)
            return cand.isoformat(), de_m.span(), ""
        except ValueError:
            return None, de_m.span(), "Das Datum ist ungültig. Welches Datum meinst du?"
    rel_m = _REL_DAY_RE.search(phrase)
    if rel_m:
        offsets = {"heute": 0, "morgen": 1, "übermorgen": 2}
        return (today + timedelta(days=offsets[rel_m[1].casefold()])).isoformat(), rel_m.span(), ""
    wd_m = _PLAIN_WEEKDAY_RE.search(phrase)
    if wd_m:
        wd = _WEEKDAYS[wd_m[1].casefold()]
        delta = (wd - today.weekday()) % 7
        if delta == 0:
            d_today = today
            d_next = today + timedelta(days=7)
            label = _WEEKDAY_LABELS[wd]
            return None, wd_m.span(), (
                f"Meinst du heute ({label}, {d_today.strftime('%d.%m.%Y')}) "
                f"oder nächsten {label} ({d_next.strftime('%d.%m.%Y')})?"
            )
        return (today + timedelta(days=delta)).isoformat(), wd_m.span(), ""
    return None, None, ""


def _resolve_natural_times(text):
    """Return (start_t, end_t, span, error_question)."""
    range_m = _TIME_RANGE_RE.search(text)
    if range_m:
        h1, m1 = int(range_m[1]), int(range_m[2] or 0)
        h2, m2 = int(range_m[3]), int(range_m[4] or 0)
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 23 and 0 <= m2 <= 59):
            return None, None, range_m.span(), "Diese Uhrzeit ist ungültig. Welche Uhrzeit soll ich eintragen?"
        t1, t2 = f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}"
        if t1 >= t2:
            return None, None, range_m.span(), (
                "Die Endzeit muss nach der Startzeit liegen. Welche Uhrzeit soll ich eintragen?"
            )
        return t1, t2, range_m.span(), ""
    single_m = _TIME_SINGLE_RE.search(text)
    if single_m:
        h1, m1 = int(single_m[1]), int(single_m[2] or 0)
        if not (0 <= h1 <= 23 and 0 <= m1 <= 59):
            return None, None, single_m.span(), "Diese Uhrzeit ist ungültig. Welche Uhrzeit soll ich eintragen?"
        return f"{h1:02d}:{m1:02d}", None, single_m.span(), ""
    return None, None, None, ""


def _clean_natural_event_title(remainder):
    text = re.sub(
        r"^(?:bitte\s+)?(?:leg(?:e)?|trag(?:e)?|erstell(?:e)?)\s+",
        "", remainder.strip(), flags=re.IGNORECASE,
    )
    text = re.sub(r"\s+(?:anlegen|eintragen|an|ein)$", "", text.strip(), flags=re.IGNORECASE)
    text = re.sub(
        r"\b(?:ein(?:en)?\s+)?(?:(?:privat(?:en|er|e|es)?|gemeinsam(?:en|er|e|es)?)\s+)?"
        r"(?:familien)?termin\b",
        " ", text, flags=re.IGNORECASE,
    )
    text = re.sub(
        r"\b(?:im\s+kalender|in\s+den\s+kalender|für\s+die\s+familie|für\s+uns|für\s+alle|nur\s+für\s+mich)\b",
        " ", text, flags=re.IGNORECASE,
    )
    text = re.sub(r"^(?:namens|mit\s+titel)\s+", "", " ".join(text.split()), flags=re.IGNORECASE)
    text = re.sub(r"\s+(?:anlegen|eintragen|an|ein)$", "", text.strip(), flags=re.IGNORECASE)
    return " ".join(text.split()).strip(" :,-.?!")


def _draft_missing_prompt(draft):
    kind_label = "Termin" if draft["kind"] == "event" else "Aufgabe"
    if not draft.get("title"):
        when = draft.get("day") or ""
        if when and draft.get("start_time"):
            when = f" am {when} um {draft['start_time']} Uhr"
        elif when:
            when = f" am {when}"
        return "title", f"Wie soll der {kind_label}{when} heißen?"
    if draft["kind"] == "event" and not draft.get("day"):
        return "day", draft.get("day_prompt") or f"Für welches Datum soll ich den Termin „{draft['title']}“ anlegen?"
    if draft["kind"] == "event" and not draft.get("start_time") and not draft.get("all_day"):
        return "time", (
            draft.get("time_prompt")
            or f"Um welche Uhrzeit beginnt „{draft['title']}“ am {draft['day']} (oder ganztägig)?"
        )
    if not draft.get("visibility"):
        pronoun = "den Termin" if draft["kind"] == "event" else "die Aufgabe"
        return "visibility", f"Soll ich {pronoun} „{draft['title']}“ privat oder gemeinsam eintragen?"
    return "", ""


def _draft_to_command(draft):
    op_id = draft.get("operation_id") or str(uuid4())
    if draft["kind"] == "event":
        return (
            "create_event", "event", draft["title"], draft["visibility"],
            draft["day"], draft.get("start_time"), draft.get("end_time"), op_id,
        )
    return ("create", draft["kind"], draft["title"], draft["visibility"], op_id)


@dataclass
class PendingFamilyDraft:
    owner: str
    pipeline: str
    conversation_id: str
    draft: dict
    missing: str
    expires_at: float


class FamilyClarificationStore:
    """Short-lived owner-, pipeline-, and conversation-bound slot filler (60s TTL)."""

    TTL_SECONDS = 60.0
    MAX_ITEMS = 64

    def __init__(self):
        self._items: dict[tuple[str, str, str], PendingFamilyDraft] = {}

    def _prune(self, now_mono: float):
        expired = [k for k, v in self._items.items() if v.expires_at <= now_mono]
        for k in expired:
            self._items.pop(k, None)

    def bind(self, *, owner: str, pipeline: str, conversation_id: str, draft: dict,
             now_mono: float | None = None):
        if not (identity(owner) and identity(pipeline) and identity(conversation_id)):
            return
        now = time.monotonic() if now_mono is None else now_mono
        self._prune(now)
        missing, _ = _draft_missing_prompt(draft)
        if not missing:
            return
        if len(self._items) >= self.MAX_ITEMS:
            oldest = min(self._items, key=lambda k: self._items[k].expires_at)
            self._items.pop(oldest, None)
        merged = dict(draft)
        merged.setdefault("operation_id", str(uuid4()))
        self._items[(owner, pipeline, conversation_id)] = PendingFamilyDraft(
            owner=owner, pipeline=pipeline, conversation_id=conversation_id,
            draft=merged, missing=missing, expires_at=now + self.TTL_SECONDS,
        )

    def clear(self, *, owner: str, pipeline: str, conversation_id: str):
        self._items.pop((owner, pipeline, conversation_id), None)

    def consume(self, *, owner: str, pipeline: str, conversation_id: str, text: str,
                today: date | None = None, now_mono: float | None = None):
        if not isinstance(text, str):
            return None
        now = time.monotonic() if now_mono is None else now_mono
        self._prune(now)
        key = (owner, pipeline, conversation_id)
        entry = self._items.get(key)
        if entry is None:
            return None
        raw = " ".join(text.split()).strip()
        if not raw or "?" in raw or _QUESTION_START_RE.search(raw):
            return None
        cleaned = raw.rstrip(".!")
        if cleaned.casefold() in ("abbrechen", "stopp", "nein", "doch nicht", "nichts"):
            self._items.pop(key, None)
            return ("clarify", "Alles klar, ich habe nichts eingetragen.")
        if _NEGATION_RE.search(cleaned) or _MULTI_CMD_RE.search(cleaned):
            return None
        ref_day = today or datetime.now(ZONE).date()
        draft = dict(entry.draft)
        progressed = False

        if entry.missing in ("day", "time"):
            day_iso, day_span, day_q = _resolve_natural_date(cleaned, ref_day)
            rest = _strip_spans(cleaned, [day_span])
            start_t, end_t, _, time_err = _resolve_natural_times(rest)
            all_day = bool(_ALL_DAY_RE.search(cleaned))
            vis = _explicit_visibility(cleaned)
            if day_q or time_err:
                draft["day_prompt"] = day_q
                draft["time_prompt"] = time_err
                missing, prompt = _draft_missing_prompt(draft)
                entry.draft, entry.missing, entry.expires_at = draft, missing, now + self.TTL_SECONDS
                return ("clarify", day_q or time_err, draft)
            if day_iso and not draft.get("day"):
                draft["day"] = day_iso
                draft.pop("day_prompt", None)
                progressed = True
            if (start_t or all_day) and not draft.get("start_time") and not draft.get("all_day"):
                draft["start_time"] = start_t
                draft["end_time"] = end_t
                draft["all_day"] = all_day
                draft.pop("time_prompt", None)
                progressed = True
            if vis and not draft.get("visibility"):
                draft["visibility"] = vis
        elif entry.missing == "visibility":
            vis = _explicit_visibility(cleaned)
            if vis:
                draft["visibility"] = vis
                progressed = True
        elif entry.missing == "title":
            if not re.search(r"\b(?:setz|leg|trag|lösch|erledig|familiengewebe)\w*\b", cleaned, re.IGNORECASE):
                try:
                    draft["title"] = _voice_title(cleaned)
                    progressed = True
                except ValueError:
                    return None

        if not progressed:
            return None
        missing, prompt = _draft_missing_prompt(draft)
        if missing:
            entry.draft = draft
            entry.missing = missing
            entry.expires_at = now + self.TTL_SECONDS
            return ("clarify", prompt, draft)
        self._items.pop(key, None)
        return _draft_to_command(draft)


# A label colon ("Aufgabe: …") separates command and literal payload; a clock
# colon ("9:30") between two digits never does.
_LABEL_COLON_RE = re.compile(r"(?<!\d):|:(?!\d)")


def _split_label(raw_phrase):
    m = _LABEL_COLON_RE.search(raw_phrase)
    if not m:
        return raw_phrase, "", False
    return raw_phrase[:m.start()], raw_phrase[m.end():], True


def _check_natural_guards(raw_phrase, check_segment):
    if _QUESTION_START_RE.search(raw_phrase):
        return ("ignore",)
    if "?" in raw_phrase or _SOLL_ICH_RE.search(raw_phrase):
        return ("clarify", "Das klang nach einer Frage – ich habe nichts eingetragen. Sag bitte direkt Bescheid, wenn ich es anlegen soll.")
    if _NEGATION_RE.search(check_segment):
        return ("clarify", "Ich habe eine Verneinung erkannt und nichts eingetragen.")
    if _MULTI_CMD_RE.search(check_segment):
        return ("clarify", "Bitte nenne nur eine Änderung auf einmal, damit nichts falsch eingetragen wird.")
    return None


def native_full_query(text, *, allow_natural=True, today=None):
    """Explicit local family commands, before the general model/chat log.

    Recognized but unsupported/ambiguous commands fail closed. No inferred
    visibility or mutation of a fuzzy match. Structured service covers the
    remaining canonical operation parameters.
    """
    if not isinstance(text, str):
        return None
    raw_phrase = " ".join(text.split())
    phrase = raw_phrase.rstrip("?!.")
    phrase = re.sub(r"^familiengewebe\s*[:,]\s*", "Familiengewebe ", phrase, flags=re.IGNORECASE)
    lower = phrase.casefold()
    if len(phrase) > 400:
        return ("unsupported",) if lower.startswith("familiengewebe ") else None
    natural_reads = {
        "was steht heute in meinem kalender": ("search", "event", "heute"),
        "was steht morgen in meinem kalender": ("search", "event", "morgen"),
        "was habe ich heute vor": ("day_plan", "event", "heute"),
        "was steht auf meiner einkaufsliste": ("search", "shopping"),
        "welche aufgaben habe ich": ("search", "task"),
        "welche aufgaben habe ich noch": ("search", "task"),
    }
    if allow_natural and lower in natural_reads:
        return natural_reads[lower]
    shared_add = re.fullmatch(
        r"(?:bitte )?(?:setz(?:e)?|pack(?:e)?|schreib(?:e)?) (.+?) auf (?:unsere|die) (?:familien)?einkaufsliste",
        phrase, re.IGNORECASE,
    )
    if allow_natural and shared_add:
        if _QUESTION_START_RE.search(raw_phrase):
            return None
        if "?" in raw_phrase or _SOLL_ICH_RE.search(raw_phrase):
            return ("clarify", "Das klang nach einer Frage – ich habe nichts auf die Einkaufsliste gesetzt.")
        return ("create", "shopping", shared_add.group(1), "shared")
    if allow_natural and not lower.startswith("familiengewebe "):
        ref_day = today or datetime.now(ZONE).date()
        natural_task = re.fullmatch(
            r"(?:bitte )?(?:leg(?:e)?|erstell(?:e)?) (?:(?:eine|keine) )?(?:(private|gemeinsame) )?(?:(familien))?aufgabe(?: an)?(?:\s*:\s*(.*)|\s+(.*))?",
            phrase, re.IGNORECASE,
        )
        if natural_task:
            prefix_part, _after, has_colon = _split_label(raw_phrase)
            body_part = (natural_task[3] if natural_task[3] is not None else (natural_task[4] or "")).strip()
            guard = _check_natural_guards(raw_phrase, prefix_part if has_colon else raw_phrase)
            if guard is not None:
                return None if guard[0] == "ignore" else guard
            if has_colon and (_NEGATION_RE.search(body_part) or _MULTI_CMD_RE.search(body_part)):
                return ("clarify", "Bitte nenne genau eine eindeutige Aufgabe ohne Verneinung.")
            vis = ("private" if (natural_task[1] or "").casefold() == "private"
                   else "shared" if (natural_task[1] or natural_task[2]) else _explicit_visibility(prefix_part))
            title = re.sub(r"\s+an$", "", body_part, flags=re.IGNORECASE).strip(" :,-.?!")
            draft = {"kind": "task", "title": title, "visibility": vis, "operation_id": str(uuid4())}
            missing, prompt = _draft_missing_prompt(draft)
            if missing:
                return ("clarify", prompt, draft)
            return ("create", "task", title, vis)
        natural_event = _natural_event_query(raw_phrase, phrase, today=ref_day)
        if natural_event is not None:
            return None if natural_event[0] == "ignore" else natural_event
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
    if (not title
            or _NEGATION_RE.search(title)
            or re.search(r"\b(?:alle|alles|oder|und|sowie|außerdem|danach|anschließend)\b", title, re.IGNORECASE)):
        raise AmbiguousFamilyCommand("Bitte nenne genau einen eindeutigen Eintrag ohne Verneinung.")
    return title


def _natural_event_query(raw_phrase, phrase, *, today=None):
    """Parse unambiguous imperative German event requests; ask bound clarifications when incomplete."""
    if not re.search(r"\b(?:familien)?termin\b", phrase, re.IGNORECASE):
        return None
    if not re.search(r"\b(?:leg(?:e)?|trag(?:e)?|erstell(?:e)?|anlegen|eintragen)\b", phrase, re.IGNORECASE):
        return None
    if re.search(r"\b(?:lösch|entfern|absag|änder|verschieb)\w*\b", phrase, re.IGNORECASE):
        return None
    guard = _check_natural_guards(raw_phrase, _split_label(raw_phrase)[0])
    if guard is not None:
        return guard
    ref_day = today or datetime.now(ZONE).date()
    vis = _explicit_visibility(phrase)
    day_iso, day_span, day_q = _resolve_natural_date(phrase, ref_day)
    without_day = _strip_spans(phrase, [day_span])
    all_day_m = _ALL_DAY_RE.search(without_day)
    without_day_all = _strip_spans(without_day, [all_day_m.span() if all_day_m else None])
    start_t, end_t, time_span, time_err = _resolve_natural_times(without_day_all)
    rem = _strip_spans(without_day_all, [time_span])
    title = _clean_natural_event_title(rem)
    if title and (_NEGATION_RE.search(title) or _MULTI_CMD_RE.search(title)):
        return ("clarify", "Bitte nenne genau einen eindeutigen Termin ohne Verneinung.")
    draft = {
        "kind": "event",
        "title": title,
        "visibility": vis,
        "day": day_iso,
        "start_time": start_t,
        "end_time": end_t,
        "all_day": bool(all_day_m),
        "day_prompt": day_q,
        "time_prompt": time_err,
        "operation_id": str(uuid4()),
    }
    if time_err:
        return ("clarify", time_err, draft)
    if day_q:
        return ("clarify", day_q, draft)
    missing, prompt = _draft_missing_prompt(draft)
    if missing:
        return ("clarify", prompt, draft)
    return ("create_event", "event", title, vis, day_iso, start_t, end_t)


def _voice_day(value):
    today = datetime.now(ZONE).date()
    if value == "heute":
        return today.isoformat()
    if value == "morgen":
        return (today + timedelta(days=1)).isoformat()
    if value == "übermorgen":
        return (today + timedelta(days=2)).isoformat()
    if value in _WEEKDAYS:
        delta = (_WEEKDAYS[value] - today.weekday()) % 7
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


async def _voice_event_target(execute, title, day, *, series):
    # For series actions, a 31-day window can contain several occurrences of
    # one definition. Never choose between different definitions.
    result = await execute({"kind": "event", "action": "search", "q": title,
                            "from": day, "days": 31 if series else 1})
    section = result["events"]
    if section.get("truncated") is not False:
        return None
    candidates = {}
    for row in section["items"]:
        if row["title"].casefold() != title.casefold():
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


async def full_voice(execute, command):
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
            segments.append(label + ": " + ("; ".join(names) if names else "keine Einträge") + suffix)
        return ". ".join(segments)[:1600]
    title = _voice_title(command[2])
    bound_op = None
    if action == "create" and len(command) > 4:
        bound_op = _uuid_text(command[4])
    elif action == "create_event" and len(command) > 7:
        bound_op = _uuid_text(command[7])
    op = bound_op or str(uuid4())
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
    try:
        result = await execute(data)
    except FullRejected:
        return "Familiengewebe hat die Änderung abgelehnt. Bitte den aktuellen Eintrag prüfen."
    if result.get("status") == "committed" or result.get("replayed") is True:
        return "Die Operation wurde registriert. Der aktuelle Eintrag ist nicht erneut bestätigt."
    if result.get("status") in ("unknown", "not_observed"):
        return ("Änderung nicht sicher bestätigt. Bitte erst den Eintrag prüfen, nicht erneut anlegen. "
                "Operations-ID: " + op)
    if kind == "event" and action in ("remove", "update"):
        return "Familiengewebe hat die Änderung der gesamten Terminserie bestätigt."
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