"""Read-only family contract: synthetic accounts and loopback TLS only."""
import asyncio
from datetime import date
import importlib
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web

_PACKAGE = "_nabu_family_read_tests"
package = types.ModuleType(_PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "nabu")]
sys.modules[_PACKAGE] = package
family = importlib.import_module(_PACKAGE + ".family_read")
memory = importlib.import_module(_PACKAGE + ".assist_memory")
DAY = date(2026, 12, 3)


def configuration(origin="https://localhost:443"):
    # Synthetic placeholders, never production credentials.
    return {"origin": origin, "members": {
        "alice": {"login": "device-" + "a" * 32, "password": "a" * 43},
        "bob": {"login": "device-" + "b" * 32, "password": "b" * 43}},
        "pipelines": ["local"], "tts_engines": ["tts.piper"]}


def snapshot():
    return {"schema_version": 1, "from": "2026-12-03", "to_exclusive": "2026-12-10",
            "display_zone": "Europe/Berlin",
            "events": {"items": [{"title": "Synthetic appointment", "id": "not projected",
                                 "start": "2026-12-03", "end": "2026-12-04",
                                 "all_day": False, "start_at": "2026-12-03T08:00:00Z",
                                 "end_at": "2026-12-03T09:00:00Z"}], "truncated": False},
            "tasks": {"items": [{"title": "Synthetic task", "due": None}], "truncated": False},
            "shopping": {"items": [{"title": "Synthetic milk", "quantity": "2"}], "truncated": False}}


class Contract(unittest.TestCase):
    def test_strict_configuration_and_no_caller_identity(self):
        for origin in ("http://localhost", "https://a.example/path", "https://a.example?x=1",
                       "https://u@a.example", "https://a.example#x", "https://a.example:0"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                family.FamilyPolicy.from_config(configuration(origin))
        bad = configuration()
        bad["members"]["bob"] = bad["members"]["alice"]
        with self.assertRaises(ValueError):
            family.FamilyPolicy.from_config(bad)
        bad = configuration()
        bad["tts_engines"] = ["tts.cloud"]
        with self.assertRaises(ValueError):
            family.FamilyPolicy.from_config(bad)
        for args in ({"owner": "bob"}, {"group": "private"}, {"days": True},
                     {"days": 365}, {"url": "https://example.invalid"}):
            with self.assertRaises(ValueError):
                family.query(args)
        policy = family.FamilyPolicy.from_config(configuration())
        self.assertTrue(policy.permits("alice", "local"))
        self.assertFalse(policy.permits(None, "local"))
        self.assertFalse(policy.permits("alice", "other"))
        self.assertNotIn("device-", repr(policy))
        self.assertNotIn("a" * 43, repr(policy.members["alice"]))
        self.assertEqual(family.native_family_query("Familienkalender heute?"), ("events", 1))
        self.assertIsNone(family.native_family_query("Lösche den Familienkalender"))
        self.assertIsNone(family.native_family_query("Was steht auf der Einkaufsliste?"))

    def test_unexpected_private_row_aborts_projection(self):
        for kind in family.GROUPS:
            data = snapshot()
            data[kind]["items"][0]["visibility"] = "private"
            with self.assertRaises(ValueError):
                family.project(data, DAY, 7, "all")

    def test_requested_natural_queries(self):
        for phrase, expected in (
            ("Was steht heute bei uns an?", ("all", 1)),
            ("Was steht morgen im Familienkalender?", ("tomorrow", 1)),
            ("Welche Familienaufgaben sind überfällig?", ("overdue", 1)),
            ("Was müssen wir noch einkaufen?", ("shopping", 7)),
            ("Gib mir eine Familienübersicht.", ("all", 7)),
            ("Was steht heute im Familienkalender?", ("events", 1)),
            ("Welche Termine haben wir in den nächsten sieben Tagen?", ("events", 7)),
            ("Welche Familienaufgaben sind offen?", ("tasks", 7)),
            ("Was steht auf unserer Einkaufsliste?", ("shopping", 7)),
        ):
            with self.subTest(phrase=phrase):
                self.assertEqual(family.native_family_query(phrase), expected)
                self.assertEqual(family.native_family_query(phrase.upper()), expected)
        self.assertIsNone(family.native_family_query("Setze Milch auf unsere Einkaufsliste."))
        self.assertIsNone(family.native_family_query("Welche privaten Termine haben wir in den nächsten sieben Tagen?"))

    def test_projection_and_truthful_speech(self):
        raw = snapshot()
        data = family.project(raw, DAY, 7, "all")
        self.assertNotIn("not projected", repr(data))
        self.assertIn("09:00 Uhr", family.speech(data))
        self.assertIn("Synthetic milk", family.speech(data))
        self.assertNotIn("shopping", family.project(raw, DAY, 7, "events"))
        raw["events"]["invalid_count"] = 1
        self.assertIn("unvollständig", family.speech(family.project(raw, DAY, 7, "all")))
        raw["events"]["items"] *= 9
        self.assertIn("unvollständig", family.speech(family.project(raw, DAY, 7, "all")))
        for change in ({"schema_version": True}, {"display_zone": "UTC"},
                       {"from": "2026-12-04"}, {"to_exclusive": "2026-12-11"}):
            with self.assertRaises(ValueError):
                family.project(snapshot() | change, DAY, 7, "all")

    def test_private_family_reply_is_not_recaptured(self):
        policy = memory.CapturePolicy(frozenset({"alice"}), frozenset({"local"}))
        capture = memory.AssistCapture(policy)
        args = dict(owner="alice", pipeline="local", run_id="run", timestamp="2026-12-03T09:00:00+00:00")
        self.assertIsNone(capture.observe(**args, event_type="intent-start",
            data={"engine": family.FAMILY_ENGINE, "conversation_id": "chat", "intent_input": "Familienübersicht"}))
        self.assertIsNone(capture.observe(**args, event_type="intent-end",
            data={"intent_output": {"conversation_id": "chat", "response": {
                "response_type": "query_answer", "speech": {"plain": {"speech": "synthetic family"}}}}}))
        self.assertEqual(capture.pending, {})
        self.assertIsNone(capture.observe(**args, event_type="intent-start",
            data={"engine": family.FAMILY_FULL_ENGINE, "conversation_id": "chat", "intent_input": "Familiengewebe Aufgaben"}))
        self.assertEqual(capture.pending, {})


class RealTLS(unittest.IsolatedAsyncioTestCase):
    async def test_real_transport_and_no_redirect_or_insecure_fallback(self):
        with tempfile.TemporaryDirectory(prefix="nabu-family-tls-") as tmp:
            cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-keyout", str(key), "-out", str(cert), "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            server_ssl = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ssl.load_cert_chain(cert, key)
            client_ssl = ssl.create_default_context(cafile=str(cert))
            calls = []
            mode = "ok"

            async def handle(request):
                calls.append((request.path, dict(request.query), request.method,
                              request.headers.get("Authorization"), request.headers.get("Cookie")))
                if request.path not in ("/api/v1/widget/snapshot/", "/api/v1/calendar-assistant/"):
                    self.fail("unexpected redirect or path")
                if mode == "redirect":
                    raise web.HTTPFound("/unexpected")
                if mode == "revoked":
                    raise web.HTTPUnauthorized()
                if mode == "oversize":
                    return web.Response(body=b"x" * (family.MAX_BYTES + 1), content_type="application/json")
                if request.path == "/api/v1/calendar-assistant/":
                    self.assertEqual(request.headers["X-Familiengewebe-Appearance"], "1")
                    self.assertEqual(request.method, "POST")
                    payload = await request.json()
                    self.assertEqual(payload["action"], "create")
                    return web.json_response({"schema_version": 1, "kind": "shopping",
                        "operation_id": payload["operation_id"], "item": {
                            "id": "00000000-0000-4000-8000-000000000001",
                            "revision": 1, "title": payload["fields"]["title"],
                            "visibility": "private", "owned": True, "done": False}})
                return web.json_response(snapshot())

            app = web.Application()
            app.router.add_route("*", "/{path:.*}", handle)
            runner = web.AppRunner(app, access_log=None)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_ssl)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            cfg = configuration(f"https://localhost:{port}")
            cfg["full_members"] = {"alice": {"login": "device-" + "c"*32, "password": "c"*43}}
            policy = family.FamilyPolicy.from_config(cfg)
            real_session = aiohttp.ClientSession

            def trusted_test_session(**kwargs):
                # Trust only the synthetic fixture certificate in this test.
                self.assertFalse(kwargs["trust_env"])
                return real_session(connector=aiohttp.TCPConnector(ssl=client_ssl), **kwargs)

            try:
                # The default production trust store does not trust this fixture.
                with self.assertRaises(family.FamilyUnavailable):
                    await family.fetch_snapshot(policy, policy.members["alice"], DAY, 7, "all")
                self.assertEqual(calls, [])
                with patch.object(family.aiohttp, "ClientSession", trusted_test_session):
                    result = await family.fetch_snapshot(policy, policy.members["alice"], DAY, 7, "all")
                    self.assertIn("Synthetic task", family.speech(result))
                    self.assertEqual(calls[0][:3], ("/api/v1/widget/snapshot/",
                        {"from": "2026-12-03", "days": "7", "scope": "shared"}, "GET"))
                    self.assertEqual(calls[0][3], aiohttp.BasicAuth("device-" + "a"*32, "a"*43).encode())
                    self.assertIsNone(calls[0][4])
                    for mode in ("redirect", "revoked", "oversize"):
                        count = len(calls)
                        with self.assertRaises(family.FamilyUnavailable):
                            await family.fetch_snapshot(policy, policy.members["bob"], DAY, 7, "all")
                        self.assertEqual(len(calls), count + 1)
                        self.assertEqual(calls[-1][3], aiohttp.BasicAuth("device-" + "b"*32, "b"*43).encode())
                    mode = "ok"
                    payload = {"kind": "shopping", "action": "create",
                               "operation_id": "00000000-0000-4000-8000-000000000002",
                               "fields": {"title": "Synthetic TLS write"}, "visibility": "private"}
                    result = await family.full_operation(policy, policy.full_members["alice"], payload)
                    self.assertEqual(result["item"]["title"], "Synthetic TLS write")
                    self.assertEqual(calls[-1][:3], ("/api/v1/calendar-assistant/", {}, "POST"))
                    self.assertEqual(calls[-1][3], aiohttp.BasicAuth("device-" + "c"*32, "c"*43).encode())
                    self.assertIsNone(calls[-1][4])
                    for mode in ("redirect", "revoked", "oversize"):
                        count = len(calls)
                        with self.assertRaises(family.FamilyUnavailable):
                            await family.full_http(policy, policy.full_members["alice"], "POST", payload)
                        self.assertEqual(len(calls), count + 1)
            finally:
                await runner.cleanup()


class ServiceAuthorization(unittest.IsolatedAsyncioTestCase):
    async def test_berlin_tomorrow_and_overdue(self):
        hass = types.SimpleNamespace(data={}, services=types.SimpleNamespace(async_register=lambda *a, **k: None),
            auth=types.SimpleNamespace(async_get_user=AsyncMock(
                return_value=types.SimpleNamespace(is_active=True, system_generated=False))))
        modules = {"homeassistant.core": types.SimpleNamespace(SupportsResponse=types.SimpleNamespace(ONLY=1)),
                   "homeassistant.exceptions": types.SimpleNamespace(HomeAssistantError=Exception)}
        cfg = configuration()
        cfg["pipelines"] = []
        with patch.dict(sys.modules, modules), patch.object(family, "fetch_snapshot", AsyncMock()) as fetch:
            self.assertTrue(await family.async_setup_family(hass, cfg))
            read = hass.data[family.FAMILY_READ][1]
            now = family.datetime(2026, 12, 31, 23, 55, tzinfo=family.ZONE)
            with patch.object(family, "datetime") as clock:
                clock.now.return_value = now
                await read("alice", *family.native_family_query("Familienkalender morgen"))
                clock.now.assert_called_with(family.ZONE)
                self.assertEqual(fetch.await_args.args[2:], (date(2027, 1, 1), 1, "events"))
                fetch.return_value = {"tasks": {"items": [{"title":"task","due":d} for d in
                                      (None, "2026-12-30", "2026-12-31", "2027-01-01")], "truncated":True}}
                result = await read("alice", "overdue", 1)
                self.assertEqual([r["due"] for r in result["tasks"]["items"]], ["2026-12-30"])
                self.assertIn("unvollständig", family.speech(result))
                with self.assertRaises(family.FamilyUnavailable):
                    await read("other", "tomorrow", 1)
                self.assertEqual(fetch.await_count, 2)

    async def test_service_uses_actual_context_not_arguments(self):
        registered = {}
        hass = types.SimpleNamespace(data={}, services=types.SimpleNamespace(
            async_register=lambda domain, name, handler, **kw: registered.update({name: handler})),
            auth=types.SimpleNamespace(async_get_user=AsyncMock(
                return_value=types.SimpleNamespace(is_active=True, system_generated=False))))
        modules = {
            "homeassistant.core": types.SimpleNamespace(SupportsResponse=types.SimpleNamespace(ONLY=1)),
            "homeassistant.exceptions": types.SimpleNamespace(HomeAssistantError=type("HAError", (Exception,), {})),
        }
        cfg = configuration()
        cfg["pipelines"] = []
        with patch.dict(sys.modules, modules), patch.object(family, "fetch_snapshot", AsyncMock(
                return_value={"synthetic": True})) as fetch:
            self.assertTrue(await family.async_setup_family(hass, cfg))
            service = registered["family_read"]
            async def call(caller, **data):
                return await service(types.SimpleNamespace(context=types.SimpleNamespace(user_id=caller), data=data))
            self.assertEqual(await call("alice"), {"synthetic": True})
            self.assertEqual(fetch.await_args.args[1], hass.data[family.FAMILY_READ][0].members["alice"])
            for owner, args in ((None, {}), ("unknown", {}), ("alice", {"owner": "bob"})):
                with self.assertRaises(modules["homeassistant.exceptions"].HomeAssistantError):
                    await call(owner, **args)
            self.assertEqual(fetch.await_count, 1)
            hass.auth.async_get_user.return_value.is_active = False
            with self.assertRaises(modules["homeassistant.exceptions"].HomeAssistantError):
                await call("alice")
            self.assertEqual(fetch.await_count, 1)
