"""Fast regressions for the actual NABU tool boundary, without HA installed."""
import ast
import asyncio
from contextvars import ContextVar
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

SOURCE = Path(__file__).resolve().parents[1] / "nabu" / "llm.py"


def result(data, error=False):
    return types.SimpleNamespace(data=data, error=error)


class ToolResultContent:
    def __init__(self, tool_name, result):
        self.tool_name = tool_name
        self.result = result


def load():
    root = ast.parse(SOURCE.read_text())
    names = {"_context_denial", "_is_context_denial", "_admit_tool_context",
             "_guard_external_tool", "_family_model_context"}
    nodes = [n for n in root.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(nodes) == len(names)
    for n in root.body:
        if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in ("_MEMORY_TOOL_NAME", "_FAMILY_TOOL_NAME", "_CONTEXT_CONFLICT")
                for t in n.targets):
            nodes.append(n)
        if isinstance(n, ast.ClassDef) and n.name in ("PersonalMemory", "FamilyProposal"):
            method = next(x for x in n.body if isinstance(x, ast.AsyncFunctionDef)
                          and x.name == "async_call")
            method.name = "call_memory" if n.name == "PersonalMemory" else "call_family"
            method.returns = None
            for arg in method.args.args:
                arg.annotation = None
            nodes.append(method)
    ns = {"ToolResult": result, "memory_tool_available": lambda *_: True,
          "re": re, "DOMAIN": "nabu_web",
          "FAMILY_MODEL_CONTEXT": ContextVar("test_family", default=None),
          "LOCAL_MEMORY_AGENT": "conversation.nabu_ki_lokal",
          "FamilyUnavailable": type("FamilyUnavailable", (Exception,), {}),
          "prepare_model_family_proposal": AsyncMock()}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])),
                 str(SOURCE), "exec"), ns)
    return ns


class MemoryToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = load()
        self.current = ContextVar("test_chat", default=None)
        self.service = AsyncMock(return_value={"memories": []})
        self.hass = types.SimpleNamespace(services=types.SimpleNamespace(async_call=self.service))
        self.context = types.SimpleNamespace(context=object())
        self.module_patch = patch.dict(sys.modules, {
            "homeassistant.components.conversation.chat_log": types.SimpleNamespace(
                current_chat_log=self.current, ToolResultContent=ToolResultContent),
            "homeassistant.exceptions": types.SimpleNamespace(HomeAssistantError=type("HAError", (Exception,), {})),
        })
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)

    def log(self, *rows):
        log = types.SimpleNamespace(hass=self.hass, content=list(rows))
        self.current.set(log)
        return log

    async def memory(self, **args):
        return await self.ns["call_memory"](None, self.hass,
            types.SimpleNamespace(tool_args=args, external=False), self.context)

    def other(self):
        original = AsyncMock(return_value=result({"ordinary": True}))
        tool = self.ns["_guard_external_tool"](types.SimpleNamespace(async_call=original))
        return tool, original

    async def test_no_context_invalid_arguments_and_bad_versions(self):
        self.assertTrue((await self.memory(operation="search")).error)
        self.log()
        for args in ({"operation": "other"}, {"operation": "search", "owner": "foreign"},
                     {"operation": "remember", "topic": "a"},
                     {"operation": "correct", "topic": "a", "value": "b", "version": None},
                     {"operation": "forget", "topic": "a", "version": "x"*32}):
            self.assertIn("error", (await self.memory(**args)).data)
        self.service.assert_not_awaited()

    async def test_retained_results_and_denials(self):
        for name in ("nabu_web__read_page", "nabu_web__grabowski", "nabu_web__future"):
            self.log(ToolResultContent(name, result({"synthetic": "untrusted"})))
            for op, args in (
                ("search", {}), ("remember", {"topic": "a", "value": "b"}),
                ("correct", {"topic": "a", "value": "b", "version": "a"*32}),
                ("forget", {"topic": "a", "version": "a"*32}),
            ):
                self.assertTrue((await self.memory(operation=op, **args)).error)
        self.service.assert_not_awaited()
        self.log(ToolResultContent("nabu_web__memory", result({"memories": [{"value": "synthetic"}]})))
        tool, original = self.other()
        self.assertTrue((await tool.async_call(self.hass, None, self.context)).error)
        original.assert_not_awaited()
        self.log(ToolResultContent("nabu_web__grabowski", self.ns["_context_denial"]()))
        self.assertEqual((await self.memory(operation="search")).data, {"memories": []})

    async def test_family_context_is_owner_bound_and_denies_external_tools(self):
        self.log()
        context = types.SimpleNamespace(context=types.SimpleNamespace(user_id="alice"),
                                        assistant="conversation", platform="ollama",
                                        agent_id="conversation.nabu_ki_lokal")
        args = types.SimpleNamespace(external=False,
                                     tool_args={"intent": "create", "kind": "shopping", "title": "Milch"})
        call = self.ns["call_family"]
        self.assertTrue((await call(None, self.hass, args, context)).error)
        self.ns["FAMILY_MODEL_CONTEXT"].set({"hass": self.hass, "owner": "alien", "execute": AsyncMock()})
        self.assertTrue((await call(None, self.hass, args, context)).error)
        access = {"hass": self.hass, "owner": "alice", "execute": AsyncMock()}
        self.ns["FAMILY_MODEL_CONTEXT"].set(access)
        self.ns["prepare_model_family_proposal"].return_value = {
            "speech": "Vorschlag Milch", "summary": "Milch",
            "payload": {"kind": "shopping", "action": "create"},
        }
        args.external = True
        self.assertTrue((await call(None, self.hass, args, context)).error)
        self.ns["prepare_model_family_proposal"].assert_not_awaited()
        args.external = False
        prepared = await call(None, self.hass, args, context)
        self.assertFalse(prepared.error)
        self.assertFalse(prepared.data["änderung_ausgeführt"])
        self.assertIn("prepared", access)
        # A second tool call cannot replace the bound proposal.
        self.assertTrue((await call(None, self.hass, args, context)).error)
        self.ns["prepare_model_family_proposal"].assert_awaited_once()
        other, original = self.other()
        self.assertTrue((await other.async_call(self.hass, None, self.context)).error)
        original.assert_not_awaited()
        self.assertTrue((await self.memory(operation="search")).error)
        # Externally admitted context cannot be switched to private family either.
        self.log()
        self.assertFalse((await other.async_call(self.hass, None, self.context)).error)
        self.assertFalse(self.ns["_admit_tool_context"](self.hass, memory=False, family=True))

    async def test_parallel_admission_both_orders(self):
        for first_memory in (True, False):
            with self.subTest(first_memory=first_memory):
                self.log()
                self.service.reset_mock()
                entered, release = asyncio.Event(), asyncio.Event()

                async def paused(*args, **kwargs):
                    entered.set()
                    await release.wait()
                    return {"memories": []} if first_memory else result({"ordinary": True})

                tool, original = self.other()
                (self.service if first_memory else original).side_effect = paused
                first = asyncio.create_task(self.memory(operation="search") if first_memory
                                            else tool.async_call(self.hass, None, self.context))
                try:
                    await asyncio.wait_for(entered.wait(), 2)
                    second = (await tool.async_call(self.hass, None, self.context) if first_memory
                              else await self.memory(operation="search"))
                    self.assertTrue(second.error)
                    (original if first_memory else self.service).assert_not_awaited()
                finally:
                    release.set()
                    await first
                    self.service.side_effect = None
                # A refusal does not contaminate the admitted family.
                self.current.get().content.append(ToolResultContent(
                    "nabu_web__grabowski" if first_memory else "nabu_web__memory",
                    second))
                if first_memory:
                    self.assertEqual((await self.memory(operation="search")).data, {"memories": []})
                else:
                    self.assertFalse((await tool.async_call(self.hass, None, self.context)).error)
                # Independent new conversation is ordinary again.
                self.log()
                fresh, fresh_original = self.other()
                self.assertFalse((await fresh.async_call(self.hass, None, self.context)).error)
                fresh_original.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
