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

    def test_free_utterances_have_no_direct_native_write_parser(self):
        self.assertEqual(("unsupported",), family.native_full_query(
            "Familiengewebe Terminserie Werkstatt ab 2026-12-13 löschen"))
        self.assertEqual(("unsupported",), family.native_full_query(
            "Familiengewebe Terminserie Werkstatt ab 2026-12-13 ändern Wiederholung wöchentlich Anzahl 4"))
        for phrase in (
            "Welche Aufgaben habe ich?", "Setz Milch auf die Einkaufsliste",
            "Leg eine gemeinsame Aufgabe an: Geschenk für Oma",
            "Leg morgen um 9 Uhr einen Termin Frauenarzt an",
            "Wie kann ich morgen um 17 Uhr einen Termin Arzt anlegen?",
            "Soll ich morgen um 9 Uhr einen Termin Arzt anlegen?",
            "Leg morgen um 17 Uhr keinen Termin Arzt an",
            "Bitte trag morgen um 17 Uhr nicht den Termin Arzt ein",
            "Leg morgen um 17 Uhr einen Termin Arzt an und setz Milch auf die Einkaufsliste",
            "Leg keine Aufgabe an: Steuer", "Leg morgen um 9:30 Uhr keinen Termin Arzt an",
            "Leg nächsten Freitag um 17 Uhr einen gemeinsamen Termin Arzt an",
            "Setz Milch nicht auf die Einkaufsliste",
        ):
            with self.subTest(phrase=phrase):
                self.assertIsNone(family.native_full_query(phrase))

    def test_explicit_task_date_filter_is_native_and_bounded(self):
        base = {"kind": "task", "action": "search", "scope": "shared", "status": "open"}
        self.assertEqual(family.full_request(base | {"from": "2027-01-02", "days": 1}),
                         ("GET", {"kind": "task", "scope": "shared", "status": "open",
                                  "from": "2027-01-02", "days": "1"}))
        for bad in ({"days": 1}, {"from": "2027-01-02"}, {"from": "2027-01-02", "days": 32},
                    {"from": "2027-01-02", "days": True}, {"kind": "shopping", "from": "2027-01-02", "days": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                family.full_request(base | bad)
        self.assertNotIn("from", family.full_request(base)[1])

    def test_strict_envelope(self):
        good = mutation(done=True)
        for data in (good | {"owner": "bob"}, good | {"url": "https://invalid.example"},
                     good | {"revision": True}, good | {"operation_id": "bad"},
                     good | {"kind": "event"}, good | {"action": "delete_all"},
                     good | {"done": "true"}, {k: v for k, v in good.items() if k != "revision"},
                     {"kind": "task", "action": "search", "scope": "all"}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                family.full_request(data)


async def confirmed_voice(execute, command):
    """Test the explicit two-step path, never call a direct speech writer."""
    prepared = await family.full_voice(execute, command)
    if not isinstance(prepared, dict):
        return prepared
    store = family.FamilyConfirmationStore()
    store.bind_operation(owner="alice", pipeline="local", conversation_id="session",
                         payload=prepared["payload"], summary=prepared["summary"])
    confirmed = store.confirm_operation(owner="alice", pipeline="local", conversation_id="session",
                                        text="bestätigen")
    assert confirmed[0] == "confirmed_operation"
    return await family.execute_confirmed_family_proposal(execute, confirmed[1])


class OperationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = family.FamilyPolicy.from_config(config())
        self.device = self.policy.full_members["alice"]

    async def execute(self, data):
        return await family.full_operation(self.policy, self.device, data)

    async def test_shared_typed_proposal_never_executes_or_claims_receipt(self):
        candidate = {"intent": "create", "kind": "shopping", "title": "Milch", "reply": ""}
        request = {"action": "proposal", "schema_version": 1, "reference_day": "2027-01-01",
                   "proposal": candidate}
        preview = {"schema_version": 1, "write_authorized": False,
                   "proposal": {"mode": "action", "kind": "shopping", "action": "create",
                                "visibility": "shared", "fields": {"title": "Milch"},
                                "summary": "Gemeinsamer Einkauf Milch anlegen", "needs_confirmation": True}}
        with patch.object(family, "full_http", AsyncMock(return_value=preview)) as transport:
            self.assertEqual(await self.execute(request), preview)
            transport.assert_awaited_once()
            self.assertEqual(transport.await_args.args[2], "POST")
            self.assertEqual(transport.await_args.args[3]["action"], "proposal")
        with patch.object(family, "full_http", AsyncMock(return_value=preview | {"write_authorized": True})):
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute(request)
        model_execute = AsyncMock(return_value=preview)
        prepared = await family.prepare_model_family_proposal(model_execute, candidate)
        model_execute.assert_awaited_once()
        self.assertEqual(model_execute.await_args.args[0]["action"], "proposal")
        self.assertEqual(prepared["payload"]["fields"], {"title": "Milch"})
        self.assertIn("bestätigen", prepared["speech"])
        # Exact owner-session confirmation is the only one-time transition.
        store = family.FamilyConfirmationStore()
        store.bind_operation(owner="alice", pipeline="local", conversation_id="session",
                             payload=prepared["payload"], summary=prepared["summary"])
        self.assertIsNone(store.confirm_operation(owner="bob", pipeline="local", conversation_id="session",
                                                  text="bestätigen"))
        confirmed = store.confirm_operation(owner="alice", pipeline="local", conversation_id="session",
                                            text="bestätigen")
        model_execute = AsyncMock(return_value={"operation_id": OP})
        self.assertEqual(await family.execute_confirmed_family_proposal(model_execute, confirmed[1]),
                         "Familiengewebe hat die Änderung bestätigt.")
        self.assertEqual(model_execute.await_args.args[0], prepared["payload"])
        model_execute.assert_awaited_once()
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="session",
                                                  text="bestätigen"))

    async def test_model_preview_describes_canonical_write_not_untrusted_summary(self):
        for kind, fields, labels in (
            ("shopping", {"title": "Milch", "quantity": "2 Liter"}, ("Milch", "2 Liter")),
            ("task", {"title": "Fahrrad prüfen", "due": "2027-01-03"}, ("Fahrrad prüfen", "2027-01-03")),
            ("event", {"title": "Arzt", "start": "2027-01-03", "start_time": "09:30",
                       "zone": "Europe/Berlin", "open_end": True}, ("Arzt", "2027-01-03", "09:30", "offen")),
        ):
            with self.subTest(kind=kind):
                execute = AsyncMock(return_value={"write_authorized": False, "proposal": {
                    "mode": "action", "kind": kind, "action": "create", "visibility": "private",
                    "fields": fields, "summary": "Gemeinsam Brot anlegen", "needs_confirmation": True}})
                prepared = await family.prepare_model_family_proposal(execute, {})
                for label in (*labels, "privat"):
                    self.assertIn(label, prepared["speech"])
                self.assertNotIn("Brot", prepared["speech"])
                self.assertEqual(prepared["payload"]["fields"], fields)
                self.assertEqual(prepared["payload"]["visibility"], "private")
                execute.assert_awaited_once()

    async def test_model_removal_cannot_delete_a_series_or_widen_search_window(self):
        day = "2027-01-03"
        proposal = {"write_authorized": False, "proposal": {
            "mode": "action", "kind": "event", "action": "remove", "query": "Arzt",
            "day": day, "days": 1, "read_scope": "private", "summary": "Arzt löschen",
            "needs_confirmation": True}}
        candidate = {"intent": "remove", "kind": "event", "day": day, "visibility": "private",
                     "title": "Arzt", "reply": ""}
        event = {"event_id": ITEM, "title": "Arzt", "revision": 3,
                 "occurrence_date": day, "start": day, "visibility": "private"}
        definition = {"id": ITEM, "title": "Arzt", "revision": 3, "owned": True,
                      "visibility": "private", "start": day}
        for extra in ({}, {"frequency": "weekly"}):
            execute = AsyncMock(side_effect=[proposal, {"events": {"items": [event], "truncated": False}},
                                             {"event": definition | extra}])
            refused = await family.prepare_model_family_proposal(execute, candidate)
            self.assertNotIn("payload", refused)
            self.assertEqual(execute.await_args_list[1].args[0]["days"], 1)
        execute = AsyncMock(side_effect=[proposal, {"events": {"items": [event], "truncated": False}},
                                         {"event": definition | {"frequency": "none"}}])
        prepared = await family.prepare_model_family_proposal(execute, candidate)
        self.assertIn("privat", prepared["speech"])
        self.assertIn(day, prepared["speech"])
        self.assertNotIn(" ab ", prepared["speech"])
        self.assertEqual(prepared["payload"]["item_id"], ITEM)
        self.assertEqual(execute.await_count, 3)

    async def test_model_read_defaults_to_shared_and_one_explicit_day(self):
        day = "2027-01-02"
        candidate = {"intent": "search", "kind": "event", "day": day, "reply": ""}
        preview = {"write_authorized": False, "proposal": {
            "mode": "action", "kind": "event", "action": "search",
            "read_scope": "shared", "day": day, "days": 1, "query": ""}}
        result = {"events": {"items": [], "truncated": False}}
        execute = AsyncMock(side_effect=[preview, result])
        await family.prepare_model_family_proposal(execute, candidate)
        request = execute.await_args_list[0].args[0]["proposal"]
        self.assertEqual(request["visibility"], "shared")
        self.assertEqual(request["days"], 1)
        self.assertEqual(execute.await_args_list[1].args[0]["scope"], "shared")
        self.assertEqual(execute.await_args_list[1].args[0]["days"], 1)
        for choice, expected, actual_scope in (("visible", "unspecified", "visible"),
                                               ("private", "private", "private")):
            execute = AsyncMock(side_effect=[{"write_authorized": False, "proposal": {
                **preview["proposal"], "read_scope": actual_scope}}, result])
            await family.prepare_model_family_proposal(execute, {**candidate, "visibility": choice})
            self.assertEqual(execute.await_args_list[0].args[0]["proposal"]["visibility"], expected)
            self.assertEqual(execute.await_args_list[1].args[0]["scope"], "visible")
        # A conflicting upstream scope must not trigger a broad read.
        execute = AsyncMock(return_value={"write_authorized": False, "proposal": {
            **preview["proposal"], "read_scope": "visible"}})
        with self.assertRaises(family.FamilyUnavailable):
            await family.prepare_model_family_proposal(execute, candidate)
        execute.assert_awaited_once()

    async def test_task_date_proposal_cannot_broaden_lookup_or_change(self):
        day = "2027-01-02"
        for action in ("search", "completion", "remove"):
            candidate = {"intent": action, "kind": "task", "day": day,
                         "visibility": "private", "title": "Synthetic milk", "reply": ""}
            intent = {"mode": "action", "kind": "task", "action": action,
                      "day": day, "days": 1, "read_scope": "private",
                      "query": "Synthetic milk", "needs_confirmation": action != "search"}
            preview = {"write_authorized": False, "proposal": intent}
            execute = AsyncMock(side_effect=[preview, {"kind": "task", "items": [row(due=day)], "truncated": False}])
            prepared = await family.prepare_model_family_proposal(execute, candidate)
            query = execute.await_args_list[1].args[0]
            self.assertEqual((query["from"], query["days"]), (day, 1))
            self.assertEqual(query["scope"], "visible")
            if action != "search":
                self.assertEqual(prepared["payload"]["item_id"], ITEM)
            for changed in ({"day": ""}, {"day": "2027-01-03"}, {"days": 7}, {"read_scope": "visible"}):
                execute = AsyncMock(return_value=preview | {"proposal": intent | changed})
                with self.assertRaises(family.FamilyUnavailable):
                    await family.prepare_model_family_proposal(execute, candidate)
                execute.assert_awaited_once()
        # API readback must not accept a wrong-dated row even if a buggy server returns one.
        data = {"kind": "task", "action": "search", "scope": "visible", "from": day, "days": 1}
        good = {"kind": "task", "items": [row(due=day)], "truncated": False}
        self.assertEqual(family._readback(good, data), good)
        with self.assertRaises(ValueError):
            family._readback(good | {"items": [row(due="2027-01-03")]}, data)

    async def test_inconsistent_non_event_day_plan_fails_closed_before_lookup(self):
        for kind in ("task", "shopping"):
            candidate = {"intent": "day_plan", "kind": kind, "day": "2027-01-02", "reply": ""}
            bad = {"write_authorized": False, "proposal": {
                "mode": "action", "kind": kind, "action": "day_plan",
                "day": "2027-01-02", "days": 1, "read_scope": "shared"}}
            execute = AsyncMock(return_value=bad)
            with self.subTest(kind=kind), self.assertRaises(family.FamilyUnavailable):
                await family.prepare_model_family_proposal(execute, candidate)
            execute.assert_awaited_once()

    async def test_event_window_projection_cannot_widen_or_shift(self):
        day = "2027-01-03"
        for action in ("search", "remove"):
            for days in (1, 7, 31):
                candidate = {"intent": action, "kind": "event", "day": day, "days": days,
                             "visibility": "private", "title": "Arzt", "reply": ""}
                expected = {"mode": "action", "kind": "event", "action": action,
                            "day": day, "days": days, "read_scope": "private",
                            "query": "Arzt", "needs_confirmation": action == "remove"}
                # Correct projections preserve legitimate requests, not only refuse bad ones.
                execute = AsyncMock(side_effect=[
                    {"write_authorized": False, "proposal": expected},
                    {"events": {"items": [], "truncated": False}}])
                await family.prepare_model_family_proposal(execute, candidate)
                self.assertEqual(execute.await_args_list[1].args[0]["from"], day)
                self.assertEqual(execute.await_args_list[1].args[0]["days"], days)
                variants = [expected | {"read_scope": "visible"},
                            {k: v for k, v in expected.items() if k != "days"},
                            {k: v for k, v in expected.items() if k != "day"},
                            expected | {"day": "2027-01-04"},
                            expected | {"days": 31 if days != 31 else 7},
                            expected | {"days": True}]
                for invalid in variants:
                    with self.subTest(action=action, days=days, invalid=invalid):
                        execute = AsyncMock(return_value={"write_authorized": False, "proposal": invalid})
                        with self.assertRaises(family.FamilyUnavailable):
                            await family.prepare_model_family_proposal(execute, candidate)
                        execute.assert_awaited_once()

    async def test_single_event_commit_does_not_claim_series(self):
        execute = AsyncMock(return_value={"operation_id": OP})
        speech = await family.execute_confirmed_family_proposal(
            execute, mutation(kind="event", action="remove"))
        self.assertEqual(speech, "Familiengewebe hat die Änderung bestätigt.")
        execute.assert_awaited_once()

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
        command = family.native_full_query("Familiengewebe Tagesplan heute")
        valid = base | {"reply_deadlines": {"items": [due], "truncated": True}}
        with patch.object(family, "full_http", AsyncMock(return_value=valid)):
            answer = await confirmed_voice(self.execute, command)
            self.assertTrue(answer.startswith("Offene Rückmeldungen: Synthetic outing, Antwort bis 01.06.2027"))
            self.assertIn("Ausschnitt", answer)
            with self.assertRaises(family.FamilyUnavailable):
                await self.execute({"kind": "event", "action": "day_plan", "scope": "shared"})
        for plan in (base, base | {"reply_deadlines": empty}):
            with patch.object(family, "full_http", AsyncMock(return_value=plan)):
                self.assertNotIn("Rückmeldungen", await confirmed_voice(self.execute, command))
        for bad in (None, {"items": [due] * 51, "truncated": True},
                    empty | {"items": [due | {"due": "2027-06-03"}]},
                    empty | {"items": [due | {"due_state": "on_day"}]},
                    empty | {"items": [due | {"title": "bad\ntext"}]}):
            with patch.object(family, "full_http", AsyncMock(return_value=base | {"reply_deadlines": bad})):
                with self.assertRaises(family.FamilyUnavailable):
                    await confirmed_voice(self.execute, command)

    def test_private_empty_truncated_projection_is_not_reported_as_empty(self):
        data = {"items": [row(visibility="shared")], "truncated": True}
        result = family._format_voice_read(data, "task", "search", private_only=True)
        self.assertIn("Ausschnitt", result)
        self.assertNotIn("keine Einträge (Ausschnitt)", result)
        self.assertIn("weitere", result)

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
        command = family.native_full_query("Familiengewebe gemeinsame Einkauf anlegen Milch")
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await confirmed_voice(execute, command))
        request = execute.await_args.args[0]
        self.assertEqual(request["fields"], {"title": "Milch"})
        self.assertEqual(request["visibility"], "shared")
        self.assertEqual(request["action"], "create")
        command = family.native_full_query("Familiengewebe Aufgabe Synthetic milk erledigen")
        for rows, truncated in (([row(), row()], False), ([row()], True), ([row(title="Other")], False)):
            execute = AsyncMock(return_value={"items": rows, "truncated": truncated})
            self.assertIn("Nichts geändert", await confirmed_voice(execute, command))
            self.assertEqual(execute.await_count, 1)
        execute = AsyncMock(side_effect=[{"items": [row()], "truncated": False}, {"operation_id": OP}])
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await confirmed_voice(execute, command))
        request = execute.await_args.args[0]
        self.assertEqual((request["item_id"], request["revision"], request["done"]), (ITEM, 3, True))
        self.assertIsNone(family.native_full_query("Setze nicht Milch auf unsere Einkaufsliste"))

    async def test_voice_reject_and_uncertain_are_not_success(self):
        command = family.native_full_query("Familiengewebe gemeinsame Einkauf anlegen Milch")
        execute = AsyncMock(side_effect=family.FullRejected())
        self.assertIn("abgelehnt", await confirmed_voice(execute, command))
        execute.assert_awaited_once()
        execute = AsyncMock(return_value={"status": "not_observed"})
        speech = await confirmed_voice(execute, command)
        self.assertIn("nicht sicher bestätigt", speech)
        self.assertIn(execute.await_args.args[0]["operation_id"], speech)
        execute.assert_awaited_once()

    async def test_event_create_with_explicit_date(self):
        execute = AsyncMock(return_value={"operation_id": OP})
        command = family.native_full_query("Familiengewebe privaten Termin anlegen Werkstatt am 2026-12-13 von 10:00 bis 11:00")
        await confirmed_voice(execute, command)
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
                speech = await confirmed_voice(execute, family.native_full_query(phrase))
                self.assertEqual(speech, "Familiengewebe hat die Änderung bestätigt.")
                data = execute.await_args.args[0]
                self.assertEqual(data["action"], action)
                self.assertEqual(data["revision"], 3)
                self.assertEqual(data.get("fields"), fields)
                self.assertEqual(data.get("event_id", data.get("item_id")), ITEM)
                self.assertEqual(family.full_request(data)[0], "POST")
        for rows in ([event, event | {"occurrence_date": "2026-12-12"}],
                     [event, event | {"event_id": OP}]):
            execute = AsyncMock(return_value={"events": {"items": rows, "truncated": False}})
            self.assertIn("Nichts geändert", await confirmed_voice(execute, family.native_full_query(
                "Familiengewebe Termin Werkstatt am 2026-12-13 absagen")))
            self.assertEqual(execute.await_count, 1)
        execute = AsyncMock(side_effect=[{"events": {"items": [event], "truncated": False}},
                                        {"event": definition | {"revision": 4}}])
        self.assertIn("Nichts geändert", await confirmed_voice(execute, family.native_full_query(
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
                speech = await confirmed_voice(execute, family.native_full_query(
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
                self.assertEqual(await confirmed_voice(execute, command),
                                 "Familiengewebe hat die Änderung bestätigt.")
                self.assertEqual(execute.await_args_list[0].args[0]["status"], status)
                request = execute.await_args.args[0]
                self.assertEqual((request["item_id"], request["revision"], request["done"]),
                                 (target["id"], target["revision"], done))
                self.assertEqual(execute.await_count, 2)
                for rows in ([target, target], [target | {"done": done}]):
                    ambiguous = AsyncMock(return_value={"items": rows, "truncated": False})
                    self.assertIn("Nichts geändert", await confirmed_voice(ambiguous, command))
                    ambiguous.assert_awaited_once()

    async def test_explicit_preview_includes_replacement_and_preparation_titles(self):
        execute = AsyncMock(return_value={"items": [row(title="Milch")], "truncated": False})
        proposed = await family.full_voice(execute, family.native_full_query(
            "Familiengewebe Einkauf Milch ändern Titel Brot"))
        self.assertEqual(proposed["payload"]["fields"], {"title": "Brot"})
        self.assertIn("Brot", proposed["speech"])
        execute.assert_awaited_once()
        day = "2026-12-13"
        event = {"event_id": ITEM, "title": "Werkstatt", "revision": 3,
                 "occurrence_date": day, "start": day}
        definition = {"id": ITEM, "title": "Werkstatt", "revision": 3,
                      "owned": True, "visibility": "private", "start": day}
        execute = AsyncMock(side_effect=[{"events": {"items": [event], "truncated": False}},
                                         {"event": definition}])
        proposed = await family.full_voice(execute, family.native_full_query(
            "Familiengewebe Termin Werkstatt am 2026-12-13 vorbereiten 2 Tage vorher Werkzeug holen"))
        self.assertEqual(proposed["payload"]["fields"], {"title": "Werkzeug holen", "lead_days": 2})
        self.assertIn("Werkzeug holen", proposed["speech"])
        self.assertEqual(execute.await_count, 2)

    async def test_list_edit_and_no_multi_command(self):
        execute = AsyncMock(side_effect=[{"items": [row()], "truncated": False}, {"operation_id": OP}])
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", await confirmed_voice(execute, family.native_full_query(
            "Familiengewebe Einkauf Synthetic milk ändern Menge 2 Liter")))
        self.assertEqual(execute.await_args.args[0]["fields"], {"quantity": "2 Liter"})
        self.assertEqual(family.full_request(execute.await_args.args[0])[0], "POST")
        # Explicit field values remain literal in a preview, never a second command.
        execute = AsyncMock(return_value={"items": [row()], "truncated": False})
        proposed = await family.full_voice(execute, family.native_full_query(
            "Familiengewebe Einkauf Synthetic milk ändern Menge 2 Liter und lösche Brot"))
        self.assertEqual(proposed["payload"]["fields"], {"quantity": "2 Liter und lösche Brot"})
        execute.assert_awaited_once()
        self.assertEqual(execute.await_args.args[0]["action"], "search")
        self.assertIsNone(family.native_full_query("Setze Milch und lösche Brot auf unsere Einkaufsliste"))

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
        delegated, events, processors = [], [], []
        session_owner = "alice"
        active_log = None
        class Processor:
            async def recognize_intent(self, intent_input, conversation_id, conversation_extra_system_prompt):
                delegated.append(intent_input)
                access = family.FAMILY_MODEL_CONTEXT.get()
                if access and intent_input in ("Modellvorschlag vorbereiten", "Fremder Modellvorschlag"):
                    if self.tts_stream is not None:
                        raise AssertionError("model streaming must not precede the canonical result")
                    access["prepared"] = {
                        "payload": {"kind": "shopping", "action": "create", "operation_id": OP,
                                    "visibility": "private", "fields": {"title": "Brot"}},
                        "summary": "Privater Einkauf Brot anlegen",
                        "speech": "Vorschlag: privater Einkauf Brot. Sag bestätigen.",
                    }
                    response = Response(language="de")
                    response.async_set_speech("Modelltext ohne sichere Vorschau")
                    result = Result(response, conversation_id)
                    # Emulate upstream HA: converse returns its result before
                    # the processor publishes INTENT_END and extracts speech.
                    result = memory.publish_family_model_result(
                        result, hass=hass, text=intent_input,
                        conversation_id=conversation_id,
                        context=(self.host.context if intent_input != "Fremder Modellvorschlag"
                                 else types.SimpleNamespace(user_id="bob")),
                        agent_id=self.host.pipeline.conversation_engine,
                        device_id=self.host.device_id, satellite_id=self.host.satellite_id)
                    if result.continue_conversation:
                        self._conversation_data.continue_conversation_agent = self.host.pipeline.conversation_engine
                    self.host.process_event(("intent-end", {"intent_output": result.as_dict()}))
                    return result.response.speech, False
                return "ordinary", False
        @contextmanager
        def session(hass_obj, conversation_id, *, context):
            yield types.SimpleNamespace(user_id=session_owner, conversation_id=conversation_id)
        class Response:
            def __init__(self, language): self.speech = None
            def async_set_speech(self, speech): self.speech = speech
        class Result:
            def __init__(self, response, conversation_id, continue_conversation=False):
                self.response = response
                self.conversation_id = conversation_id
                self.continue_conversation = continue_conversation
            def as_dict(self):
                return {"speech": self.response.speech,
                        "continue_conversation": self.continue_conversation}
        modules = {
            "homeassistant.const": types.SimpleNamespace(__version__=memory.SUPPORTED_HA_VERSION),
            "homeassistant.components.assist_pipeline.default_pipeline": types.SimpleNamespace(_DefaultPipelineProcessor=Processor),
            "homeassistant.components.assist_pipeline.models": types.SimpleNamespace(
                PipelineEvent=lambda kind, data: (kind, data),
                PipelineEventType=types.SimpleNamespace(INTENT_START="intent-start", INTENT_END="intent-end")),
            "homeassistant.components.conversation": types.SimpleNamespace(
                ConversationResult=Result, async_converse=types.SimpleNamespace(_nabu_family_result_hass=hass)),
            "homeassistant.components.conversation.chat_log": types.SimpleNamespace(
                current_chat_log=types.SimpleNamespace(get=lambda: active_log)),
            "homeassistant.helpers.chat_session": types.SimpleNamespace(async_get_chat_session=session),
            "homeassistant.helpers.intent": types.SimpleNamespace(IntentResponse=Response),
        }
        with patch.dict(sys.modules, modules):
            self.assertTrue(memory.install_private_recall(hass, None, None))
        async def invoke(owner="alice", pipeline="local", satellite=None, tts="tts.piper",
                         stt=memory.LOCAL_MEMORY_STT, agent=memory.LOCAL_MEMORY_AGENT, device=None,
                         phrase="Familiengewebe gemeinsame Einkauf anlegen Milch", end_stage="tts"):
            proc = Processor()
            proc._conversation_data = types.SimpleNamespace(continue_conversation_agent=None)
            proc.tts_stream = object()
            processors.append(proc)
            proc.host = types.SimpleNamespace(hass=hass, context=types.SimpleNamespace(user_id=owner),
                satellite_id=satellite, device_id=device, end_stage=end_stage, process_event=events.append,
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
        speech, satellite_ack = await invoke()
        self.assertFalse(satellite_ack)
        self.assertEqual(processors[-1]._conversation_data.continue_conversation_agent, memory.LOCAL_MEMORY_AGENT)
        self.assertIn("Vorschlag:", speech)
        self.assertTrue(events[-1][1]["intent_output"]["continue_conversation"])
        operation.assert_not_awaited()
        # A foreign or shared session cannot confirm the exact preview.
        self.assertNotIn("bestätigt", (await invoke(owner="bob", phrase="bestätigen"))[0])
        self.assertNotIn("bestätigt", (await invoke(pipeline="other", phrase="bestätigen"))[0])
        self.assertNotIn("bestätigt", (await invoke(satellite="shared", phrase="bestätigen"))[0])
        operation.assert_not_awaited()
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", (await invoke(phrase="bestätigen"))[0])
        operation.assert_awaited_once()
        self.assertEqual(events[-2][1]["engine"], family.FAMILY_FULL_ENGINE)
        self.assertFalse(events[-1][1]["intent_output"]["continue_conversation"])
        self.assertIsNone(processors[-1]._conversation_data.continue_conversation_agent)
        self.assertEqual(operation.await_args.args[1]["fields"], {"title": "Milch"})
        self.assertEqual(("ordinary", False), await invoke(phrase="bestätigen"))
        self.assertEqual(operation.await_count, 1)
        ordinary = "Setze Milch auf unsere Einkaufsliste"
        self.assertEqual(("ordinary", False), await invoke(owner="bob", phrase=ordinary))
        self.assertEqual(("ordinary", False), await invoke(pipeline="other", phrase=ordinary))
        self.assertEqual(("ordinary", False), await invoke(phrase=ordinary))
        for blocked in (
            "Leg morgen um 17 Uhr keinen Termin Arzt an",
            "Bitte trag morgen um 17 Uhr nicht den Termin Arzt ein",
            "Soll ich morgen um 9 Uhr einen Termin Arzt anlegen?",
            "Setz Milch nicht auf die Einkaufsliste",
            "Setze Milch und Brot auf unsere Einkaufsliste",
        ):
            self.assertEqual(("ordinary", False), await invoke(phrase=blocked))
        self.assertEqual(operation.await_count, 1)
        # Explicit unsupported commands must not reach the model or arm a write.
        for phrase in ("Familiengewebe Terminserie Werkstatt ab 2026-12-13 löschen",
                       "Familiengewebe private Aufgabe anlegen Arzt?"):
            count = len(delegated)
            result = await invoke(phrase=phrase)
            self.assertIn("nicht eindeutig ausführen", result[0])
            self.assertEqual(len(delegated), count)
        self.assertEqual(operation.await_count, 1)
        # One model call can only stage a proposal; exact native speech is
        # returned for TTS and no action is sent until the next user turn.
        self.assertEqual(("ordinary", False), await invoke(owner="bob", phrase="Modellvorschlag vorbereiten"))
        self.assertEqual(operation.await_count, 1)
        proposal = await invoke(phrase="Modellvorschlag vorbereiten")
        self.assertEqual(events[-1][1]["intent_output"]["speech"],
                         "Vorschlag: privater Einkauf Brot. Sag bestätigen.")
        self.assertTrue(events[-1][1]["intent_output"]["continue_conversation"])
        self.assertEqual(proposal, ("Vorschlag: privater Einkauf Brot. Sag bestätigen.", False))
        self.assertIsNotNone(processors[-1].tts_stream)
        self.assertEqual(processors[-1]._conversation_data.continue_conversation_agent, memory.LOCAL_MEMORY_AGENT)
        self.assertEqual(operation.await_count, 1)
        self.assertEqual(("ordinary", False), await invoke(phrase="Wie spät ist es?"))
        self.assertEqual(("ordinary", False), await invoke(phrase="bestätigen"))
        self.assertEqual(operation.await_count, 1)
        self.assertEqual(("Vorschlag: privater Einkauf Brot. Sag bestätigen.", False),
                         await invoke(phrase="Modellvorschlag vorbereiten"))
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.", (await invoke(phrase="bestätigen"))[0])
        self.assertEqual(operation.await_count, 2)
        self.assertEqual(operation.await_args.args[1]["fields"], {"title": "Brot"})
        # Text-only clients receive the same canonical result and may confirm.
        result = await invoke(phrase="Modellvorschlag vorbereiten", end_stage="intent")
        self.assertEqual(result, ("Vorschlag: privater Einkauf Brot. Sag bestätigen.", False))
        self.assertEqual(events[-1][1]["intent_output"]["speech"], result[0])
        self.assertTrue(events[-1][1]["intent_output"]["continue_conversation"])
        self.assertEqual(operation.await_count, 2)
        self.assertEqual("Familiengewebe hat die Änderung bestätigt.",
                         (await invoke(phrase="bestätigen", end_stage="intent"))[0])
        self.assertEqual(operation.await_count, 3)
        # A foreign result or unavailable pre-publication hook cannot arm a write.
        self.assertIn("nicht eindeutig dargestellt", (await invoke(phrase="Fremder Modellvorschlag"))[0])
        self.assertFalse(events[-1][1]["intent_output"]["continue_conversation"])
        self.assertEqual(("ordinary", False), await invoke(phrase="bestätigen"))
        modules["homeassistant.components.conversation"].async_converse._nabu_family_result_hass = None
        self.assertEqual(("ordinary", False), await invoke(phrase="Modellvorschlag vorbereiten"))
        self.assertEqual(("ordinary", False), await invoke(phrase="bestätigen"))
        self.assertEqual(operation.await_count, 3)

    async def test_real_ha_converse_hook_publishes_only_exact_family_result(self):
        try:
            from homeassistant.components import conversation
            from homeassistant.components.assist_pipeline import default_pipeline
            from homeassistant.const import __version__ as version
            from homeassistant.helpers.intent import IntentResponse
        except ImportError:
            self.skipTest("requires real Home Assistant runtime")
        if version != memory.SUPPORTED_HA_VERSION:
            self.skipTest("requires pinned Home Assistant runtime")
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
            native = importlib.import_module("nabu")
            native_family = importlib.import_module("nabu.family_read")
        hass = object()
        context = types.SimpleNamespace(user_id="alice")

        async def original(hass, text, conversation_id, context, language=None, agent_id=None,
                           device_id=None, satellite_id=None, extra_system_prompt=None):
            response = IntentResponse(language="de")
            response.async_set_speech("Modelltext")
            return conversation.ConversationResult(response, conversation_id)

        processor = default_pipeline._DefaultPipelineProcessor
        with patch.object(conversation, "async_converse", original), \
                patch.object(processor, "recognize_intent", processor.recognize_intent), \
                patch.object(processor, "_speech_to_text_stream", processor._speech_to_text_stream):
            self.assertTrue(native.register_native_dialogue_mode(hass))
            self.assertIs(conversation.async_converse._nabu_family_result_hass, hass)
            access = {"hass": hass, "owner": "alice", "conversation_id": "session",
                      "context": context, "text": "Brot notieren", "device_id": "phone",
                      "prepared": {"speech": "Kanonischer Vorschlag"}}
            def publish(result):
                result.response.async_set_speech(access["prepared"]["speech"])
                result.continue_conversation = True
                access["published"] = True
            access["publish"] = publish
            token = native_family.FAMILY_MODEL_CONTEXT.set(access)
            try:
                wrong = await conversation.async_converse(
                    hass, "Brot notieren", "session", types.SimpleNamespace(user_id="bob"),
                    "de", memory.LOCAL_MEMORY_AGENT, "phone", None)
                self.assertFalse(wrong.continue_conversation)
                self.assertNotIn("published", access)
                result = await conversation.async_converse(
                    hass, "Brot notieren", "session", context,
                    "de", memory.LOCAL_MEMORY_AGENT, "phone", None)
                self.assertTrue(result.as_dict()["continue_conversation"])
                self.assertEqual(result.as_dict()["response"]["speech"]["plain"]["speech"],
                                 "Kanonischer Vorschlag")
                self.assertTrue(access["published"])
            finally:
                native_family.FAMILY_MODEL_CONTEXT.reset(token)
            result = await conversation.async_converse(
                hass, "Andere Frage", "session", context,
                "de", memory.LOCAL_MEMORY_AGENT, "phone", None)
            self.assertFalse(result.continue_conversation)
            self.assertEqual(result.response.speech["plain"]["speech"], "Modelltext")

    def test_bound_confirmation_store_expiry_and_exact_session(self):
        store = family.FamilyConfirmationStore()
        payload = {"kind": "shopping", "action": "create", "visibility": "shared",
                   "fields": {"title": "Milch"}, "operation_id": OP}
        store.bind_operation(owner="alice", pipeline="local", conversation_id="conv1",
                             payload=payload, summary="Milch gemeinsam", now_mono=100)
        self.assertIsNone(store.confirm_operation(owner="bob", pipeline="local", conversation_id="conv1",
                                                 text="bestätigen", now_mono=110))
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="other", conversation_id="conv1",
                                                 text="bestätigen", now_mono=110))
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv2",
                                                 text="bestätigen", now_mono=110))
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv1",
                                                 text="bestätigen und Brot", now_mono=110))
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv1",
                                                 text="bestätigen", now_mono=115))
        store.bind_operation(owner="alice", pipeline="local", conversation_id="conv1",
                             payload=payload, summary="Milch gemeinsam", now_mono=115)
        self.assertEqual(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv1",
                                                text="bestätigen", now_mono=115), ("confirmed_operation", payload))
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv1",
                                                 text="bestätigen", now_mono=116))
        store.bind_operation(owner="alice", pipeline="local", conversation_id="conv_exp",
                             payload=payload, summary="Milch", now_mono=200)
        self.assertIsNone(store.confirm_operation(owner="alice", pipeline="local", conversation_id="conv_exp",
                                                 text="bestätigen", now_mono=261))
