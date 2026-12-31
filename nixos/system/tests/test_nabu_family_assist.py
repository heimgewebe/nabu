"""Full-assist contract: synthetic identities, no productive family data."""
import importlib
from pathlib import Path
import sys
import types
import unittest
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

PACKAGE = "_nabu_family_assist_tests"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(Path(__file__).resolve().parents[1] / "nabu")]
sys.modules[PACKAGE] = package
family = importlib.import_module(PACKAGE + ".family_read")
memory = importlib.import_module(PACKAGE + ".assist_memory")
ITEM = "00000000-0000-4000-8000-000000000001"
OP = "00000000-0000-4000-8000-000000000002"


def config():
    return {"origin": "https://localhost", "members": {
        "alice": {"login": "device-" + "a" * 32, "password": "a" * 43}},
        "full_members": {"alice": {"login": "device-" + "b" * 32, "password": "b" * 43}},
        "pipelines": ["local"], "tts_engines": ["tts.piper"]}


def row(**kw):
    return {"id": ITEM, "title": "Synthetic milk", "revision": 3,
            "owned": True, "visibility": "private", "done": False} | kw


def mutation(kind="shopping", action="completion", **kw):
    return {"kind": kind, "action": action, "item_id": ITEM, "revision": 3,
            "operation_id": OP} | kw


class RequestTest(unittest.TestCase):
    def test_separate_scope_and_no_reuse(self):
        policy = family.FamilyPolicy.from_config(config())
        self.assertTrue(policy.permits_full("alice", "local"))
        self.assertFalse(policy.permits_full("other", "local"))
        self.assertFalse(policy.permits_full("alice", "other"))
        self.assertNotEqual(policy.members["alice"], policy.full_members["alice"])
        self.assertNotIn("device-", repr(policy))
        bad = config()
        bad["full_members"]["alice"] = bad["members"]["alice"]
        with self.assertRaises(ValueError):
            family.FamilyPolicy.from_config(bad)

    def test_all_backend_actions(self):
        for kind, actions in family._WRITE_ACTIONS.items():
            for action in actions:
                data = {"kind": kind, "action": action, "operation_id": OP}
                if action == "create":
                    data.update(fields={"title": "Synthetic"}, visibility="private")
                elif action == "prepare":
                    data.update(event_id=ITEM, revision=3, fields={"title": "Synthetic", "lead_days": 2},
                                visibility="private")
                else:
                    data.update(item_id=ITEM, revision=3)
                    if action in ("update", "edit_occurrence"):
                        data["fields"] = {"title": "Synthetic"}
                    if action in family._OCCURRENCE:
                        data["occurrence_date"] = "2026-12-13"
                    if action == "completion":
                        data["done"] = True
                with self.subTest(kind=kind, action=action):
                    self.assertEqual(family.full_request(data), ("POST", data))
        self.assertEqual(family.full_request({"kind": "event", "action": "day_plan"}),
                         ("GET", {"scope": "visible", "plan": "day", "days": "1"}))
        for kind in family._KINDS:
            self.assertEqual(family.full_request({"kind": kind, "action": "operation", "operation_id": OP}),
                             ("GET", {"kind": kind, "operation_id": OP}))
            for action in ("get", "search"):
                data = {"kind": kind, "action": action}
                if action == "get":
                    data["item_id"] = ITEM
                self.assertEqual(family.full_request(data)[0], "GET")

    def test_ambiguous_series_and_natural_scope(self):
        from datetime import date
        today = date(2026, 12, 31)  # Thursday -> Friday is 2027-01-01
        self.assertEqual(("unsupported",), family.native_full_query(
            "Familiengewebe Terminserie Werkstatt ab 2026-12-13 löschen"))
        self.assertEqual(("unsupported",), family.native_full_query(
            "Familiengewebe Terminserie Werkstatt ab 2026-12-13 ändern Wiederholung wöchentlich Anzahl 4"))
        self.assertIsNone(family.native_full_query("Welche Aufgaben habe ich?", allow_natural=False))
        self.assertEqual(("search", "task"), family.native_full_query("Welche Aufgaben habe ich?"))
        self.assertEqual(("create", "shopping", "Milch", "shared"),
                         family.native_full_query("Setz Milch auf die Einkaufsliste", today=today))
        self.assertEqual(("create", "task", "Geschenk für Oma", "shared"),
                         family.native_full_query("Leg eine gemeinsame Aufgabe an: Geschenk für Oma", today=today))
        self.assertEqual(("create", "task", "Straße fegen", "private"),
                         family.native_full_query("Leg eine private Aufgabe an: Straße fegen", today=today))
        self.assertEqual(("create_event", "event", "Arzt", "shared", "2027-01-01", "17:00", None),
                         family.native_full_query("Leg Freitag um 17 Uhr einen gemeinsamen Termin Arzt an", today=today))
        self.assertEqual(("create_event", "event", "Zahnarzt", "private", "2027-01-05", "09:30", None),
                         family.native_full_query("Leg am 5.1. um 9:30 Uhr einen privaten Termin Zahnarzt an", today=today))
        # No inferred visibility on natural event/task creation (M13):
        vis_clarify = family.native_full_query("Leg morgen um 9 Uhr einen Termin Frauenarzt an", today=today)
        self.assertEqual(vis_clarify[0], "clarify")
        self.assertIn("privat oder gemeinsam", vis_clarify[1])
        clarify_title = family.native_full_query("Leg Freitag um 17 Uhr einen gemeinsamen Termin an", today=today)
        self.assertEqual(clarify_title[0], "clarify")
        self.assertIn("heißen", clarify_title[1])
        clarify_time = family.native_full_query("Leg Freitag einen gemeinsamen Termin Arzt an", today=today)
        self.assertEqual(clarify_time[0], "clarify")
        self.assertIn("Uhrzeit", clarify_time[1])
        # Invalid time range (18 bis 17 Uhr) rejected with clarification (M14):
        bad_time = family.native_full_query("Leg morgen von 18 bis 17 Uhr einen gemeinsamen Termin Arzt an", today=today)
        self.assertEqual(bad_time[0], "clarify")
        self.assertIn("Endzeit", bad_time[1])
        # Ambiguous relative weekday ("nächsten Freitag") asks concrete dates without leaking "nächsten" into title:
        amb_wd = family.native_full_query("Leg nächsten Freitag um 17 Uhr einen gemeinsamen Termin Arzt an", today=today)
        self.assertEqual(amb_wd[0], "clarify")
        self.assertEqual(amb_wd[2]["title"], "Arzt")
        self.assertIn("01.01.2027", amb_wd[1])
        self.assertIn("08.01.2027", amb_wd[1])
        self.assertIsNone(family.native_full_query("Setz Milch auf die Einkaufsliste", allow_natural=False))

    def test_negations_questions_and_multi_commands_never_open_write(self):
        from datetime import date
        today = date(2026, 12, 31)
        # Questions / how-to return None or clarify, NEVER create/create_event:
        self.assertIsNone(family.native_full_query(
            "Wie kann ich morgen um 17 Uhr einen Termin Arzt anlegen?", today=today))
        for phrase in (
            "Soll ich morgen um 9 Uhr einen Termin Arzt anlegen?",
            "Leg morgen um 17 Uhr keinen Termin Arzt an",
            "Leg keinen Termin morgen um 9 Uhr Arzt an",
            "Bitte trag morgen um 17 Uhr nicht den Termin Arzt ein",
            "Leg morgen um 17 Uhr einen Termin Arzt an und setz Milch auf die Einkaufsliste",
            "Leg keine Aufgabe an: Steuer",
            # Clock colons are not label colons: negations after "9:30" still block.
            "Leg morgen um 9:30 Uhr keinen Termin Arzt an",
            "Leg um 9:30 Uhr morgen keinen privaten Termin Arzt an",
            "Leg am 5.1. um 9:30 Uhr einen gemeinsamen Termin Arzt an und setz Milch auf die Einkaufsliste",
        ):
            with self.subTest(phrase=phrase):
                res = family.native_full_query(phrase, today=today)
                self.assertIsNotNone(res)
                self.assertEqual(res[0], "clarify", (phrase, res))

    def test_strict_envelope(self):
        good = mutation(done=True)
        for data in (good | {"owner": "bob"}, good | {"url": "https://invalid.example"},
                     good | {"revision": True}, good | {"operation_id": "bad"},
                     good | {"kind": "event"}, good | {"action": "delete_all"},
                     good | {"done": "true"}, {k: v for k, v in good.items() if k != "revision"},
                     {"kind": "task", "action": "search", "scope": "all"}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                family.full_request(data)


class OperationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = family.FamilyPolicy.from_config(config())
        self.device = self.policy.full_members["alice"]

    async def execute(self, data):
        return await family.full_operation(self.policy, self.device, data)

    async def test_bound_write_and_uncertain_outcome(self):
        good = {"schema_version": 1, "kind": "shopping", "operation_id": OP,
                "item": row(revision=4, done=True)}
        request = mutation(done=True)
        with patch.object(family, "full_http", AsyncMock(return_value=good)) as http:
            self.assertEqual(await self.execute(request), good)
            self.assertEqual(http.await_count, 1)
        receipt = {"schema_version": 1, "kind": "shopping", "operation_id": OP,
                   "status": "committed", "item_id": ITEM}
        with patch.object(family, "full_http", AsyncMock(side_effect=[family.FamilyUnavailable(), receipt])) as http:
            self.assertEqual(await self.execute(request), receipt)
            self.assertEqual([x.args[2] for x in http.await_args_list], ["POST", "GET"])
        with patch.object(family, "full_http", AsyncMock(side_effect=[good | {"operation_id": ITEM},
                                                                    family.FamilyUnavailable()])) as http:
            self.assertEqual((await self.execute(request))["status"], "unknown")
            self.assertEqual([x.args[2] for x in http.await_args_list], ["POST", "GET"])
        with patch.object(family, "full_http", AsyncMock(side_effect=[family.FamilyUnavailable(), receipt | {"item_id": OP}])):
            self.assertEqual((await self.execute(request))["status"], "unknown")
        with patch.object(family, "full_http", AsyncMock(side_effect=family.FullRejected())) as http:
            with self.assertRaises(family.FullRejected):
                await self.execute(request)
            self.assertEqual(http.await_count, 1)

    async def test_presentation_and_visibility_write_readback(self):
        for fields, correct, wrong in (
            ({"color": "#aabbcc"}, {"appearance": {"configured_color": "#AABBCC"}},
             {"appearance": {"configured_color": "", "color": "#AABBCC"}}),
            ({"color": ""}, {"appearance": {"configured_color": ""}},
             {"appearance": {"color": ""}}),
            ({"warning_minutes": 30}, {"appearance": {"configured_warning_minutes": 30}},
             {"appearance": {"configured_warning_minutes": 60}}),
            ({"warning_minutes": None}, {"appearance": {"configured_warning_minutes": None}},
             {"appearance": {"warning_minutes": 1440}}),
            ({"important": True}, {"appearance": {"important": True}},
             {"appearance": {"important": 1}}),
            ({"visibility": "shared"}, {"visibility": "shared"}, {"visibility": "private"}),
        ):
            with self.subTest(fields=fields):
                request = mutation(kind="task", action="update", fields=fields)
                base = {"schema_version": 1, "kind": "task", "operation_id": OP}
                valid = base | {"item": row(revision=4) | correct}
                with patch.object(family, "full_http", AsyncMock(return_value=valid)) as http:
                    self.assertEqual(await self.execute(request), valid)
                    http.assert_awaited_once()
                for invalid_row in (row(revision=4), row(revision=4) | wrong):
                    invalid = base | {"item": invalid_row}
                    receipt = {"schema_version": 1, "kind": "task", "operation_id": OP,
                               "status": "committed", "item_id": ITEM}
                    with patch.object(family, "full_http", AsyncMock(side_effect=[invalid, receipt])) as http:
                        self.assertEqual(await self.execute(request), receipt)
                        self.assertEqual([x.args[2] for x in http.await_args_list], ["POST", "GET"])
                    with patch.object(family, "full_http", AsyncMock(side_effect=[invalid, family.FamilyUnavailable()])):
                        self.assertEqual((await self.execute(request))["status"], "unknown")

    async def test_day_plan_replies_are_private_bounded_and_optional(self):
        empty = {"items": [], "truncated": False}
        base = {"schema_version": 1, "from": "2027-06-02", "events": empty,
                "tasks": empty, "shopping": empty}
        due = {"event_id": ITEM, "visibility": "private", "title": "Synthetic outing",
               "due": "2027-06-01", "due_state": "before_day"}
        command = family.native_full_query("Was habe ich heute vor?")
        valid = base | {"reply_deadlines": {"items": [due], "truncated": True}}
        with patch.object(family, "full_http", AsyncMock(return_value=valid)):
            answer = await family.full_voice(self.execute, command)
            self.assertTrue(answer.startswith("Offene Rückmeldungen: Synthetic outing, Antwort bis 01.06.2027"))
            self.assertIn("Ausschnitt", answer)
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute({"kind": "event", "action": "day_plan", "scope": "shared"})
        for plan in (base, base | {"reply_deadlines": empty}):
            with patch.object(family, "full_http", AsyncMock(return_value=plan)):
                self.assertNotIn("Rückmeldungen", await family.full_voice(self.execute, command))
        for bad in (None, {"items": [due] * 51, "truncated": True},
                    empty | {"items": [due | {"due": "2027-06-03"}]},
                    empty | {"items": [due | {"due_state": "on_day"}]},
                    empty | {"items": [due | {"title": "bad\ntext"}]}):
            with patch.object(family, "full_http", AsyncMock(return_value=base | {"reply_deadlines": bad})):
                with self.assertRaises(family.FamilyUnavailable):
                    await family.full_voice(self.execute, command)

    async def test_visible_and_shared_readback(self):
        request = {"kind": "task", "action": "search"}
        valid = {"schema_version": 1, "kind": "task", "items": [row()], "truncated": False}
        with patch.object(family, "full_http", AsyncMock(return_value=valid)):
            self.assertEqual(await self.execute(request), valid)
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute(request | {"scope": "shared"})
        with patch.object(family, "full_http", AsyncMock(return_value=valid | {"items": [row(owned=False)]})):
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute(request)
        with patch.object(family, "full_http", AsyncMock(return_value=valid | {"kind": "shopping"})):
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute(request)

    async def test_voice_add_and_unique_target(self):
        execute = AsyncMock(return_value={"operation_id": OP})
        command = family.native_full_query("Setze Milch auf unsere Einkaufsliste!")
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await family.full_voice(execute, command))
        request = execute.await_args.args[0]
        self.assertEqual(request["fields"], {"title": "Milch"})
        self.assertEqual(request["visibility"], "shared")
        self.assertEqual(request["action"], "create")
        command = family.native_full_query("Familiengewebe Aufgabe Synthetic milk erledigen")
        for rows, truncated in (([row(), row()], False), ([row()], True), ([row(title="Other")], False)):
            execute = AsyncMock(return_value={"items": rows, "truncated": truncated})
            self.assertIn("Nichts geändert", await family.full_voice(execute, command))
            self.assertEqual(execute.await_count, 1)
        execute = AsyncMock(side_effect=[{"items": [row()], "truncated": False}, {"operation_id": OP}])
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await family.full_voice(execute, command))
        request = execute.await_args.args[0]
        self.assertEqual((request["item_id"], request["revision"], request["done"]), (ITEM, 3, True))
        execute = AsyncMock()
        with self.assertRaises(ValueError):
            await family.full_voice(execute, family.native_full_query("Setze nicht Milch auf unsere Einkaufsliste"))
        execute.assert_not_awaited()

    async def test_voice_reject_and_uncertain_are_not_success(self):
        command = family.native_full_query("Setze Milch auf unsere Einkaufsliste")
        execute = AsyncMock(side_effect=family.FullRejected())
        self.assertIn("abgelehnt", await family.full_voice(execute, command))
        execute.assert_awaited_once()
        execute = AsyncMock(return_value={"status": "not_observed"})
        speech = await family.full_voice(execute, command)
        self.assertIn("nicht sicher bestätigt", speech)
        self.assertIn(execute.await_args.args[0]["operation_id"], speech)
        execute.assert_awaited_once()

    async def test_event_create_with_explicit_date(self):
        execute = AsyncMock(return_value={"operation_id": OP})
        command = family.native_full_query("Familiengewebe privaten Termin anlegen Werkstatt am 2026-12-13 von 10:00 bis 11:00")
        await family.full_voice(execute, command)
        request = execute.await_args.args[0]
        self.assertEqual(request["visibility"], "private")
        self.assertEqual(request["fields"], {"title": "Werkstatt", "start": "2026-12-13",
                                             "start_time": "10:00", "end_time": "11:00", "zone": "Europe/Berlin"})

    async def test_event_series_occurrence_and_preparation(self):
        day = "2026-12-13"
        event = {"event_id": ITEM, "title": "Werkstatt", "revision": 3,
                 "occurrence_date": day, "start": day}
        definition = {"id": ITEM, "title": "Werkstatt", "revision": 3,
                      "owned": True, "visibility": "private", "start": day}
        for phrase, action, fields in (
            ("Familiengewebe ganze Terminserie Werkstatt Suchdatum 2026-12-13 ändern Wiederholung wöchentlich Anzahl 4",
             "update", {"frequency": "weekly", "repeat_count": 4}),
            ("Familiengewebe Terminvorkommen Werkstatt am 2026-12-13 ändern Zeit 10:00 bis 11:00",
             "edit_occurrence", {"start_time": "10:00", "end_time": "11:00", "zone": "Europe/Berlin"}),
            ("Familiengewebe Termin Werkstatt am 2026-12-13 absagen", "cancel", None),
            ("Familiengewebe Termin Werkstatt am 2026-12-13 wiederherstellen", "restore", None),
            ("Familiengewebe Termin Werkstatt am 2026-12-13 zurücksetzen", "reset_occurrence", None),
            ("Familiengewebe ganze Terminserie Werkstatt Suchdatum 2026-12-13 löschen", "remove", None),
            ("Familiengewebe Termin Werkstatt am 2026-12-13 vorbereiten 2 Tage vorher Werkzeug holen",
             "prepare", {"title": "Werkzeug holen", "lead_days": 2}),
        ):
            with self.subTest(phrase=phrase):
                execute = AsyncMock(side_effect=[{"events": {"items": [event], "truncated": False}},
                                                 {"event": definition}, {"operation_id": OP}])
                speech = await family.full_voice(execute, family.native_full_query(phrase))
                self.assertEqual(speech, "Familiengewebe hat die Änderung der gesamten Terminserie bestätigt."
                                 if action in ("remove", "update") else "Familiengewebe hat die Änderung bestätigt.")
                data = execute.await_args.args[0]
                self.assertEqual(data["action"], action)
                self.assertEqual(data["revision"], 3)
                self.assertEqual(data.get("fields"), fields)
                self.assertEqual(data.get("event_id", data.get("item_id")), ITEM)
                self.assertEqual(family.full_request(data)[0], "POST")
        for rows in ([event, event | {"occurrence_date": "2026-12-12"}],
                     [event, event | {"event_id": OP}]):
            execute = AsyncMock(return_value={"events": {"items": rows, "truncated": False}})
            self.assertIn("Nichts geändert", await family.full_voice(execute, family.native_full_query(
                "Familiengewebe Termin Werkstatt am 2026-12-13 absagen")))
            self.assertEqual(execute.await_count, 1)
        execute = AsyncMock(side_effect=[{"events": {"items": [event], "truncated": False}},
                                        {"event": definition | {"revision": 4}}])
        self.assertIn("Nichts geändert", await family.full_voice(execute, family.native_full_query(
            "Familiengewebe Termin Werkstatt am 2026-12-13 absagen")))
        self.assertEqual(execute.await_count, 2)

    async def test_get_uses_selected_occurrence_not_series_start(self):
        day = "2026-12-13"
        event = {"event_id": ITEM, "title": "Werkstatt", "revision": 3,
                 "occurrence_date": day, "start": day}
        definition = {"id": ITEM, "title": "Werkstatt", "revision": 3,
                      "owned": True, "visibility": "private", "start": "2026-12-06"}
        for occurrence, expected in (
            (event, "Termin: Werkstatt, 2026-12-13 ganztägig"),
            (event | {"start_at": "2026-12-13T10:00:00+01:00"},
             "Termin: Werkstatt, 2026-12-13 10:00 Uhr"),
        ):
            with self.subTest(occurrence=occurrence):
                execute = AsyncMock(side_effect=[{"events": {"items": [occurrence], "truncated": False}},
                                                 {"event": definition}])
                speech = await family.full_voice(execute, family.native_full_query(
                    "Familiengewebe Termin Werkstatt am 2026-12-13 anzeigen"))
                self.assertEqual(speech, expected)
                self.assertEqual(execute.await_count, 2)

    async def test_recurring_task_completion_and_reopen_use_status(self):
        finished = row(title="Werkstatt prüfen", done=True, revision=4)
        successor = row(id=OP, title="Werkstatt prüfen", done=False, revision=1)
        for verb, status, target, done in (
            ("öffnen", "done", finished, False),
            ("erledigen", "open", successor, True),
        ):
            with self.subTest(verb=verb):
                async def execute_data(data):
                    if data["action"] == "search":
                        rows = [finished, successor]
                        if data.get("status") in ("open", "done"):
                            rows = [r for r in rows if r["done"] == (data["status"] == "done")]
                        return {"items": rows, "truncated": False}
                    return {"operation_id": OP}

                execute = AsyncMock(side_effect=execute_data)
                command = family.native_full_query("Familiengewebe Aufgabe Werkstatt prüfen " + verb)
                self.assertEqual(await family.full_voice(execute, command),
                                 "Familiengewebe hat die Änderung bestätigt.")
                self.assertEqual(execute.await_args_list[0].args[0]["status"], status)
                request = execute.await_args.args[0]
                self.assertEqual((request["item_id"], request["revision"], request["done"]),
                                 (target["id"], target["revision"], done))
                self.assertEqual(execute.await_count, 2)
                for rows in ([target, target], [target | {"done": done}]):
                    ambiguous = AsyncMock(return_value={"items": rows, "truncated": False})
                    self.assertIn("Nichts geändert", await family.full_voice(ambiguous, command))
                    ambiguous.assert_awaited_once()

    async def test_list_edit_and_no_multi_command(self):
        execute = AsyncMock(side_effect=[{"items": [row()], "truncated": False}, {"operation_id": OP}])
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await family.full_voice(execute, family.native_full_query(
            "Familiengewebe Einkauf Synthetic milk ändern Menge 2 Liter")))
        self.assertEqual(execute.await_args.args[0]["fields"], {"quantity": "2 Liter"})
        self.assertEqual(family.full_request(execute.await_args.args[0])[0], "POST")
        for quantity in ("2 Liter und lösche Brot", "2 Liter danach lösche Brot",
                         "2 Liter anschließend lösche Brot", "2 Liter oder 3 Liter"):
            execute = AsyncMock(return_value={"items": [row()], "truncated": False})
            with self.assertRaises(ValueError):
                await family.full_voice(execute, family.native_full_query(
                    "Familiengewebe Einkauf Synthetic milk ändern Menge " + quantity))
            execute.assert_awaited_once()
            self.assertEqual(execute.await_args.args[0]["action"], "search")
        execute = AsyncMock()
        with self.assertRaises(ValueError):
            await family.full_voice(execute, family.native_full_query(
                "Setze Milch und lösche Brot auf unsere Einkaufsliste"))
        execute.assert_not_awaited()


class AuthTest(unittest.IsolatedAsyncioTestCase):
    async def test_full_service_separate_account_and_denial(self):
        registered = {}
        hass = types.SimpleNamespace(data={}, services=types.SimpleNamespace(
            async_register=lambda domain, name, handler, **kw: registered.update({name: handler})),
            auth=types.SimpleNamespace(async_get_user=AsyncMock(
                return_value=types.SimpleNamespace(is_active=True, system_generated=False))))
        modules = {"homeassistant.core": types.SimpleNamespace(SupportsResponse=types.SimpleNamespace(ONLY=1)),
                   "homeassistant.exceptions": types.SimpleNamespace(HomeAssistantError=type("HAError", (Exception,), {}))}
        cfg = config()
        cfg["pipelines"] = []
        with patch.dict(sys.modules, modules), patch.object(family, "full_operation", AsyncMock(return_value={})) as op:
            self.assertTrue(await family.async_setup_family(hass, cfg))
            async def call(owner):
                return await registered["family_assist"](types.SimpleNamespace(
                    context=types.SimpleNamespace(user_id=owner), data={"kind": "task", "action": "search"}))
            for owner in (None, "bob"):
                with self.assertRaises(modules["homeassistant.exceptions"].HomeAssistantError):
                    await call(owner)
            op.assert_not_awaited()
            await call("alice")
            self.assertEqual(op.await_args.args[1], hass.data[family.FAMILY_ASSIST][0].full_members["alice"])
            hass.auth.async_get_user.return_value.is_active = False
            with self.assertRaises(modules["homeassistant.exceptions"].HomeAssistantError):
                await call("alice")
            self.assertEqual(op.await_count, 1)

    async def test_full_voice_stays_in_private_pipeline(self):
        policy = family.FamilyPolicy.from_config(config())
        operation = AsyncMock(return_value={"operation_id": OP})
        hass = types.SimpleNamespace(data={family.FAMILY_READ: (policy, AsyncMock()),
                                          family.FAMILY_ASSIST: (policy, operation)})
        delegated, events = [], []
        session_owner = "alice"
        active_log = None
        class Processor:
            async def recognize_intent(self, intent_input, conversation_id, conversation_extra_system_prompt):
                delegated.append(intent_input)
                return "ordinary", False
        @contextmanager
        def session(hass_obj, conversation_id, *, context):
            yield types.SimpleNamespace(user_id=session_owner, conversation_id=conversation_id)
        class Response:
            def __init__(self, language): self.speech = None
            def async_set_speech(self, speech): self.speech = speech
        class Result:
            def __init__(self, response, conversation_id): self.response = response
            def as_dict(self): return {"speech": self.response.speech}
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
        with patch.dict(sys.modules, modules):
            self.assertTrue(memory.install_private_recall(hass, None, None))
        async def invoke(owner="alice", pipeline="local", satellite=None, tts="tts.piper",
                         stt=memory.LOCAL_MEMORY_STT, agent=memory.LOCAL_MEMORY_AGENT, device=None,
                         phrase="Familiengewebe gemeinsame Einkauf anlegen Milch"):
            proc = Processor()
            proc.host = types.SimpleNamespace(hass=hass, context=types.SimpleNamespace(user_id=owner),
                satellite_id=satellite, device_id=device, end_stage="tts", process_event=events.append,
                pipeline=types.SimpleNamespace(id=pipeline, tts_engine=tts, stt_engine=stt,
                                               conversation_language="de", conversation_engine=agent))
            return await proc.recognize_intent(phrase, "session", None)
        for changes in ({"owner": "bob"}, {"pipeline": "other"}, {"satellite": "shared"},
                        {"tts": "tts.cloud"}, {"stt": "stt.cloud"}, {"agent": "conversation.other"}):
            self.assertNotIn("bestätigt", (await invoke(**changes))[0])
        session_owner = "bob"
        self.assertNotIn("bestätigt", (await invoke())[0])
        session_owner = "alice"
        active_log = object()
        self.assertNotIn("bestätigt", (await invoke())[0])
        active_log = None
        registry = types.SimpleNamespace(async_get=lambda _: object(), async_entries_for_device=lambda *_: [
            types.SimpleNamespace(entity_id="assist_satellite.shared")])
        with patch.dict(sys.modules, {"homeassistant.helpers": types.SimpleNamespace(entity_registry=registry)}):
            self.assertNotIn("bestätigt", (await invoke(device="shared"))[0])
        operation.assert_not_awaited()
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", (await invoke())[0])
        operation.assert_awaited_once()
        self.assertEqual(events[-2][1]["engine"], family.FAMILY_FULL_ENGINE)
        self.assertEqual(delegated, [])
        ordinary = "Setze Milch auf unsere Einkaufsliste"
        self.assertEqual(("ordinary", False), await invoke(owner="bob", phrase=ordinary))
        self.assertEqual(("ordinary", False), await invoke(pipeline="other", phrase=ordinary))
        self.assertEqual(delegated, [ordinary, ordinary])
        self.assertEqual(operation.await_count, 1)

        # Negative regressions on the full Assist pipeline route: ZERO additional POSTs!
        before_count = operation.await_count
        for blocked in (
            "Leg morgen um 17 Uhr keinen Termin Arzt an",
            "Bitte trag morgen um 17 Uhr nicht den Termin Arzt ein",
            "Soll ich morgen um 9 Uhr einen Termin Arzt anlegen?",
            "Setz Milch nicht auf die Einkaufsliste",
            "Setze Milch und Brot auf unsere Einkaufsliste",
            "Leg morgen um 17 Uhr einen Termin Arzt an und setz Milch auf die Einkaufsliste",
        ):
            with self.subTest(blocked=blocked):
                speech, _ = await invoke(phrase=blocked)
                self.assertNotIn("bestätigt", speech)
                self.assertNotIn("nicht verfügbar", speech)
        # How-to question delegates to ordinary conversation agent without family POST:
        self.assertEqual(("ordinary", False), await invoke(
            phrase="Wie kann ich morgen um 17 Uhr einen Termin Arzt anlegen?"))
        self.assertEqual(operation.await_count, before_count)

        # Bound multi-turn clarification on the Assist pipeline:
        # "Zahnarzt irgendwann" -> asks for date; "Milch" in between writes nothing;
        # foreign user/session cannot hijack; "am 2026-01-06 von 10:00 bis 11:00" creates 1 event!
        s1, cont1 = await invoke(phrase="Leg einen privaten Termin Zahnarzt irgendwann an")
        self.assertTrue(cont1)
        self.assertIn("Datum", s1)
        self.assertEqual(operation.await_count, before_count)

        # Unrelated utterance "Milch" does NOT fill the date slot and executes zero writes:
        self.assertEqual(("ordinary", False), await invoke(phrase="Milch"))
        self.assertEqual(operation.await_count, before_count)

        # Another owner cannot fill Alice's pending draft:
        self.assertEqual(("ordinary", False), await invoke(
            owner="bob", phrase="am 2026-01-06 von 10:00 bis 11:00"))
        self.assertEqual(operation.await_count, before_count)

        # Exact missing date+time on Alice's bound session executes exactly ONE create POST:
        s_done, cont_done = await invoke(phrase="am 2026-01-06 von 10:00 bis 11:00")
        self.assertFalse(cont_done)
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", s_done)
        self.assertEqual(operation.await_count, before_count + 1)
        self.assertEqual(operation.await_args.args[0], "alice")
        created_payload = operation.await_args.args[1]
        self.assertEqual(created_payload["kind"], "event")
        self.assertEqual(created_payload["visibility"], "private")
        self.assertEqual(created_payload["fields"], {
            "title": "Zahnarzt", "start": "2026-01-06",
            "start_time": "10:00", "end_time": "11:00", "zone": "Europe/Berlin",
        })

    def test_bound_clarification_store_ttl_title_and_visibility(self):
        from datetime import date
        today = date(2026, 12, 31)
        store = family.FamilyClarificationStore()
        # Missing title -> reply "Zahnarzt" fills title; missing visibility -> reply "privat" completes!
        q1 = family.native_full_query("Leg morgen um 10 Uhr einen Termin an", today=today)
        self.assertEqual(q1[0], "clarify")
        bound_op = q1[2]["operation_id"]
        store.bind(owner="alice", pipeline="local", conversation_id="conv1", draft=q1[2], now_mono=100.0)
        q2 = store.consume(owner="alice", pipeline="local", conversation_id="conv1",
                           text="Frauenarzt", today=today, now_mono=110.0)
        self.assertEqual(q2[0], "clarify")
        self.assertIn("privat oder gemeinsam", q2[1])
        # Wrong conversation_id cannot consume:
        self.assertIsNone(store.consume(owner="alice", pipeline="local", conversation_id="conv2",
                                        text="privat", today=today, now_mono=115.0))
        q3 = store.consume(owner="alice", pipeline="local", conversation_id="conv1",
                           text="privat", today=today, now_mono=115.0)
        self.assertEqual(q3, ("create_event", "event", "Frauenarzt", "private", "2027-01-01", "10:00", None, bound_op))

        # Expiry after 60s drops draft cleanly:
        store.bind(owner="alice", pipeline="local", conversation_id="conv_exp", draft=q1[2], now_mono=200.0)
        self.assertIsNone(store.consume(owner="alice", pipeline="local", conversation_id="conv_exp",
                                        text="Zahnarzt", today=today, now_mono=261.0))