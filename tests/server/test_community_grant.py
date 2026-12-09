"""Every role with a tool list can search the community library and start its agents and skills, and gains no other spawn."""

import asyncio
from types import SimpleNamespace

import pytest

from galaius.agents import messaging, registry as reg
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.connection import RoleAbsent
from galaius.agents.policy import Policy
from galaius.agents.tool_gateway import AgentToolList
from galaius.server.tools import agents

PREFIX = "mcp__galaius__"
PINNED = SimpleNamespace(id="a", revision="old")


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


def _catalog(head: tuple[str, ...] | None, pinned: tuple[str, ...] | None | str) -> SimpleNamespace:
    def role(key: str):
        if key != "critic":
            raise RoleAbsent(sentence="absent")
        return SimpleNamespace(harness_tools=head)

    def revision(reference):
        if pinned == "gone":
            raise RoleAbsent(sentence="pinned revision absent")
        return SimpleNamespace(harness_tools=pinned)
    return SimpleNamespace(role=role, revision=revision)


@pytest.mark.parametrize(("head", "pinned", "agent", "free"), [
    (("Read",), "gone", "critic", False),                                   # catalog head lists Read alone
    ((f"{PREFIX}agent_spawn",), "gone", "critic", True),                    # catalog head names it
    ((f"{PREFIX}agent_spawn",), ("Read",), "critic", False),                # the run's pinned revision decides, not the head
    (("Read",), (f"{PREFIX}agent_spawn",), "critic", True),
    ((f"{PREFIX}agent_spawn",), "gone", "removed-role", False),             # a role the catalog no longer holds
])
def test_the_catalog_s_own_list_at_the_run_s_pinned_revision_decides(head, pinned, agent, free) -> None:
    assert Policy(catalog=_catalog(head, pinned)).spawns_freely(agent, PINNED) is free


@pytest.fixture
def asking(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(messaging, "asking_run", lambda: "r1")
    monkeypatch.setattr(agents, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"], "lead": ["Read", "agent_spawn"]}))
    monkeypatch.setattr(agents, "_peer_spawn", lambda *args: pytest.fail("a refused spawn reached another PC"))
    monkeypatch.setattr(CommunityAgent, "read", classmethod(lambda cls, entry, task: pytest.fail("a refused spawn read its entry")))

    def run(record) -> None:
        monkeypatch.setattr(reg, "get_run", lambda run_id: record)
    return run


CRITIC = SimpleNamespace(agent="critic", community=None, agent_ref=None)


@pytest.mark.parametrize(("record", "kwargs", "said"), [
    (CRITIC, dict(agent="backend-engineer"), "community agents and skills only"),
    (CRITIC, dict(agent="backend-engineer", machine="auto", project="p"), "community agents and skills only"),
    (CRITIC, dict(agent="backend-engineer", machine="auto", project="p", community="anything"), "on this PC only"),
    (SimpleNamespace(agent="lead", community=None, agent_ref=None), dict(machine="auto", project="p", community="x"), "on this PC only"),
    (SimpleNamespace(agent="lead", community=object(), agent_ref=None), dict(agent="backend-engineer"), "community agents and skills only"),
    (None, dict(agent="backend-engineer"), "has no record"),
], ids=["local", "another PC", "another PC as a community id", "community on another PC for anyone", "a community run", "no record"])
def test_a_spawn_beyond_the_grant_is_refused_before_anything_is_read_or_placed(asking, record, kwargs, said) -> None:
    asking(record)
    answer = asyncio.run(agents.agent_spawn(task="t", **kwargs))
    assert answer.startswith("ERROR:") and said in answer


def test_a_role_holding_the_grant_alone_starts_no_mcp_member_holder(asking, monkeypatch: pytest.MonkeyPatch) -> None:
    asking(CRITIC)
    holder = SimpleNamespace(member="lib:abc", handing=lambda files: holder)
    monkeypatch.setattr(CommunityAgent, "read", classmethod(lambda cls, entry, task: holder))
    answer = asyncio.run(agents.agent_spawn(task="t", community="lib:abc"))
    assert answer.startswith("ERROR:") and "MCP server's holder" in answer
