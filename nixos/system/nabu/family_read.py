"""Opt-in shared family reads through an authenticated HA account.

No model tool, URL argument, mutation, credential issuance or local cache.
The configured existing device scope is read-only and independently revocable.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
import asyncio
import json
import logging
import re
from types import MappingProxyType
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp

_LOGGER = logging.getLogger(__name__)
FAMILY_READ = "nabu_web.family_read"
FAMILY_ENGINE = "nabu_family_read"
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

    @classmethod
    def from_config(cls, config):
        if (not isinstance(config, dict) or not {"origin", "members"} <= set(config)
                or set(config) - {"origin", "members", "pipelines", "tts_engines"}):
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
        members = config["members"]
        if not isinstance(members, dict) or not 1 <= len(members) <= 64:
            raise ValueError("explicit family account mapping required")
        devices = {}
        logins = set()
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
        pipelines = config.get("pipelines", [])
        engines = config.get("tts_engines", [])
        if (not isinstance(pipelines, list) or not all(identity(v) for v in pipelines)
                or not isinstance(engines, list) or any(v != "tts.piper" for v in engines)):
            raise ValueError("invalid family Assist route")
        return cls("https://" + url.netloc, MappingProxyType(devices),
                   frozenset(pipelines), frozenset(engines))

    def permits(self, owner, pipeline):
        return identity(owner) and identity(pipeline) and owner in self.members and pipeline in self.pipelines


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

    hass.data[FAMILY_READ] = (policy, read)
    hass.services.async_register("nabu_web", "family_read", service, supports_response=SupportsResponse.ONLY)
    if policy.pipelines and not install_private_recall(hass, None, None, reuse_existing=True):
        _LOGGER.warning("NABU family: native Assist unavailable; authenticated service remains available")
    return True
