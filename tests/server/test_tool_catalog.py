"""Every galaius tool declares a category and publishes it in MCP `_meta`; the packaged snapshot
(`galaius/data/mcp_tools.json`, what the web server groups an agent's tools by) is the live list.

The announcement snapshot (`galaius/data/mcp_announcement.json`, what the upgrade relay answers a
client's handshake and first listings from) is what the live server says on the wire.

Regenerate both after changing a tool or the instructions:
    python -c "import json; from galaius.server import core; from galaius.data import PackageData; PackageData.path(PackageData.MCP_TOOLS).write_text(json.dumps(core.tool_catalog(), indent=1) + '\\n'); PackageData.path(PackageData.MCP_ANNOUNCEMENT).write_text(json.dumps(core.announcement(), indent=1, ensure_ascii=False) + '\\n')"
"""

import asyncio
import json
from importlib.metadata import version
from types import SimpleNamespace
from typing import get_args
from uuid import uuid4

import anyio
import pytest
from mcp import types
from mcp.server.session import ServerSession
from mcp.shared.message import SessionMessage

from galaius import __version__, mcp_relay
from galaius.agents.gateway.tool_gateway import AgentToolList, GatewayTool, ToolGateway
from galaius.data import PackageData
from galaius.mcp.announcement import GatewayServed, McpAnnouncement
from galaius.server import core
from galaius.upgrade.supervisor import McpAhead, Message


def test_every_tool_publishes_its_category_and_the_snapshot_is_current():
    listed = asyncio.run(core.mcp.list_tools())
    assert listed and all((tool.meta or {}).get("category") in get_args(core.ToolCategory) for tool in listed)
    assert json.loads(PackageData.read(PackageData.MCP_TOOLS)) == core.tool_catalog()


async def _initialize_answer(requested: str) -> dict:
    """The live server's own `initialize` result for a client asking protocol `requested`."""
    to_server, server_reads = anyio.create_memory_object_stream(1)
    server_writes, from_server = anyio.create_memory_object_stream(1)
    async with ServerSession(server_reads, server_writes, core.mcp._mcp_server.create_initialization_options()):
        request = types.JSONRPCRequest(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": requested, "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
        await to_server.send(SessionMessage(types.JSONRPCMessage(request)))
        return (await from_server.receive()).message.root.result


@pytest.mark.parametrize("requested", ["2024-11-05", "2025-06-18", "1999-01-01"])
def test_the_announcement_snapshot_is_current_and_answers_as_the_server_does(requested: str) -> None:
    assert json.loads(PackageData.read(PackageData.MCP_ANNOUNCEMENT)) == core.announcement()
    announced = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).resolved(__version__, version("mcp"))
    assert announced.initialize_result(requested) == asyncio.run(_initialize_answer(requested))
    wire = [tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in asyncio.run(core.mcp.list_tools())]
    assert announced.lists["tools/list"] == {"tools": wire}


def _listing(name: str) -> AgentToolList:
    return AgentToolList(revision=name, agents={"galaius": (name,)}, tools=(GatewayTool(name=name, server_id="s", tool="list_workflows", description="[galaius] List the workflows.",
                                                                                      input_schema={"type": "object", "properties": {}, "additionalProperties": False}),))


@pytest.mark.parametrize(("role", "listed"), [("galaius", True), ("main", False), (None, False)])
def test_the_relay_first_lists_the_gateway_tools_of_its_run_s_role(monkeypatch, role, listed) -> None:
    """An agent CLI fixes its tools at start: the relay's first `tools/list` already holds the gateway
    tools the server will list once started — those of the role its run plays, of the company the PC
    is linked to now (re-linked, unlinked), none for another role or outside a run."""
    snapshot = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT))
    if role is None:
        monkeypatch.delenv(GatewayServed.ROLE, raising=False)
    else:
        monkeypatch.setenv(GatewayServed.ROLE, role)
    for linked in (_listing("ext__galaius__list_workflows"), _listing("ext__other__search"), None):
        monkeypatch.setattr(ToolGateway, "linked", classmethod(lambda cls, linked=linked: None if linked is None else SimpleNamespace(cached=lambda: linked)))
        monkeypatch.setattr(core.mcp.gateway, "listing", ToolGateway.current(online=False))
        wire = [tool.model_dump(by_alias=True, mode="json", exclude_none=True) for tool in asyncio.run(core.mcp.list_tools())]
        assert snapshot.as_served().lists["tools/list"] == {"tools": wire}
        assert [tool["name"] for tool in wire if tool["name"].startswith("ext__")] == ([linked.tools[0].name] if listed and linked else [])


@pytest.mark.parametrize(("gifts", "run", "told_ahead"), [(True, "GALAIUS_RUN_ID", False), (True, "GALAIUS_PARENT_RUN_ID", False), (True, None, True),
                                                           (False, "GALAIUS_RUN_ID", True)])
def test_a_run_its_server_may_give_tools_reads_its_first_tool_list_from_that_server(tmp_path, monkeypatch, gifts, run, told_ahead) -> None:
    """2026-12-28: two runs given a tool listed galaius's own and their role's, none of theirs, and said they had none. What
    a run was given stands in no file (its server asks it on the run's pass), so no relay may answer such a run's first
    `tools/list` itself: it is held for the server, the handshake and the other lists still answered at once. A PC whose
    server gives none, and a caller that is no run, are told ahead as before."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in ("GALAIUS_RUN_ID", "GALAIUS_PARENT_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    if run is not None:
        monkeypatch.setenv(run, str(uuid4()))
    monkeypatch.setenv(GatewayServed.ROLE, "galaius")
    McpAnnouncement.record_gateway(_listing("ext__galaius__list_workflows").model_copy(update={"gifts": gifts}).served())
    announced = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).resolved("1.2.3", "1.0").as_served()
    asks = {method: {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
            for method, params in (("initialize", {"protocolVersion": announced.protocol_versions[-1]}), ("tools/list", {}), ("prompts/list", {}))}
    listed = {"jsonrpc": "2.0", "id": 8, "result": {"tools": [{"name": "ext__given__find", "inputSchema": {"type": "object"}}]}}
    shared, supervised = mcp_relay.Ahead(announced.model_dump(mode="json")), McpAhead(announced=announced)
    answers = {"the shared server's relay": ({method: (line := shared.answer(mcp_relay.Line.of(ask))) and line.body for method, ask in asks.items()},
                                             shared.changed(mcp_relay.Line.of(listed))),
               "a run's own server's supervisor": ({method: (message := supervised.answer(Message.of(ask))) and message.body for method, ask in asks.items()},
                                                   bool(supervised.changed(Message.of(listed))))}
    for relay, (answered, corrects) in answers.items():
        assert answered["initialize"]["result"]["serverInfo"]["name"] == announced.server_name, relay
        assert ("prompts/list" not in announced.lists) or answered["prompts/list"] is not None, relay
        if told_ahead:
            assert "ext__galaius__list_workflows" in [tool["name"] for tool in answered["tools/list"]["result"]["tools"]] and corrects, relay
        else:
            assert answered["tools/list"] is None, f"{relay} answered a run's tool list before its server gave what the run holds"
            assert not corrects, f"{relay}: nothing was told ahead, so nothing is corrected"


def test_only_tools_that_change_nothing_say_they_are_read_only():
    """`readOnlyHint` is what lets a read-only run call a tool (Claude Code's plan runs only those): a tool that writes a
    file (`path`, `debug_dir`), clears state, or drives an app, page, window or run must never carry it."""
    marked = [tool for tool in asyncio.run(core.mcp.list_tools()) if tool.annotations and tool.annotations.readOnlyHint]
    assert {tool.name for tool in marked} == {"list_desktop_windows", "list_providers", "community_search", "agent_list",
                                              "agent_providers", "conversation_search", "conversation_read"}
    writing = {"path", "debug_dir", "folder", "output", "clear", "session"}
    assert not [(tool.name, name) for tool in marked for name in tool.inputSchema.get("properties", {}) if name in writing]
