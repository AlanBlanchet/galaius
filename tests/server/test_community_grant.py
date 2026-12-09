"""Every role with a tool list can search the community library and start its entries, and gains no other spawn."""

import asyncio
from types import SimpleNamespace

import pytest

from galaius.agents import messaging, registry as reg
from galaius.agents.policy import Policy
from galaius.agents.tool_gateway import AgentToolList
from galaius.server.tools import agents

PREFIX = "mcp__galaius__"


@pytest.mark.parametrize("tools", [["Read"], ["Write"], ["Bash", "Edit"]])
def test_every_role_with_a_tool_list_gets_the_community_tools_and_lists_of_none_or_no_tool_stay(tools: list[str]) -> None:
    granted = AgentToolList().granted("any", tools, PREFIX)
    assert {f"{PREFIX}community_search", f"{PREFIX}agent_spawn"} <= set(granted)
    assert AgentToolList().granted("any", [], PREFIX) == [] and AgentToolList().granted("any", None, PREFIX) is None


@pytest.mark.parametrize(("listed", "free"), [
    ({"critic": ["Read"]}, False),                              # agent_spawn only through the grant
    ({"critic": ["Read", "agent_spawn"]}, True),                # its own list names it
    ({}, True),                                                 # no list: unrestricted
])
def test_only_a_role_naming_agent_spawn_or_unrestricted_spawns_freely(listed: dict[str, list[str]], free: bool) -> None:
    policy = Policy(agent_tools=listed)
    assert policy.spawns_freely("critic") is free and policy.spawns_freely(None)
    if listed.get("critic"):
        assert f"{PREFIX}agent_spawn" in AgentToolList().granted("critic", policy.tools_for("critic"), PREFIX)


@pytest.mark.parametrize("machine", [None, "auto"])
def test_a_role_holding_the_grant_alone_is_refused_any_spawn_but_a_community_entry(monkeypatch: pytest.MonkeyPatch, machine: str | None) -> None:
    monkeypatch.setattr(messaging, "asking_run", lambda: "r1")
    monkeypatch.setattr(reg, "get_run", lambda run_id: SimpleNamespace(agent="critic", community=None))
    monkeypatch.setattr(agents, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"]}))
    monkeypatch.setattr(agents, "_peer_spawn", lambda *args: pytest.fail("a refused spawn reached another PC"))
    said = asyncio.run(agents.agent_spawn(task="t", agent="backend-engineer", machine=machine, project="p" if machine else None))
    assert said.startswith("ERROR:") and "community entries only" in said
