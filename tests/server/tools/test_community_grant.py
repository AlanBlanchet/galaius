"""Every role with a tool list can search the community library and start its agents and skills, and gains no other spawn:
one rule (`Spawn.reach`), asked the same by the tool and by the terminal commands a run's shell reaches (2026-12-22: a run
started any role with `galaius agents spawn`, which never asked it)."""

import asyncio
from collections import namedtuple
from types import SimpleNamespace

import pytest

from galaius.account.caller import Caller
from galaius.agents import messaging, registry as reg, run, spawn_line
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.connection import RoleAbsent
from galaius.agents.catalog.entries import AgentCatalog, CatalogSnapshot
from galaius.agents.policy import Policy
from galaius.agents.tool_gateway import AgentToolList
from galaius.cli.commands.agents import spawn as terminal
from galaius.server.tools import agents
from galaius_core import AgentRelation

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


#: What `galaius agents run` takes of a start, and what the tool does not (its parent is the run asking); `galaius agents
#: spawn` takes every naming.
RUN_TAKES = {"agent", "agent_ref", "delegate", "parent_run_id"}
TOOL_LACKS = {"parent_run_id"}
ENTRIES = ("tool", "spawn", "run")


def _through_each_entry(rows: list[tuple], ids: list[str]) -> list:
    """Each row asked through every entry that takes its arguments (`kwargs` its second member)."""
    return [pytest.param(entry, *row, id=f"{name}, by {entry}") for row, name in zip(rows, ids, strict=True)
            for entry in ENTRIES if (entry != "run" or set(row[1]) <= RUN_TAKES) and (entry != "tool" or not set(row[1]) & TOOL_LACKS)]


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """One start asked through an entry, as its caller reads it: the tool's answer, a terminal command's last line."""
    monkeypatch.setattr(AgentCatalog, "reference", staticmethod(lambda agent_id, revision: agent_id and _ref(agent_id, revision)))

    def asked(entry: str, **kwargs) -> str:
        if entry == "tool":
            return asyncio.run(agents.agent_spawn(task="t", **kwargs))
        if (reference := kwargs.pop("agent_ref", None)) is not None:
            kwargs |= dict(agent_id=reference.id, agent_revision=reference.revision)
        try:
            (terminal.agents_spawn if entry == "spawn" else terminal.agents_run)(task="t", **kwargs)
        except SystemExit:
            pass
        said = capsys.readouterr()
        return (said.err.strip().splitlines() or said.out.strip().splitlines() or [""])[-1]
    return asked


@pytest.fixture
def asking(monkeypatch: pytest.MonkeyPatch):
    """Run `r1` asks, its record the one given, and is the parent of what it starts unless it names another run (`LEAD`)."""
    monkeypatch.setattr(messaging, "asking_run", lambda: "r1")
    monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", "r1")
    monkeypatch.setattr(Caller, "unowned", lambda self: False)
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"], "lead": ["Read", "agent_spawn"]}))
    monkeypatch.setattr(agents, "_peer_spawn", lambda *args: pytest.fail("a refused spawn reached another PC"))
    monkeypatch.setattr(terminal, "_spawn_on_machine", lambda *args, **named: pytest.fail("a refused spawn reached another PC"))
    monkeypatch.setattr(CommunityAgent, "read", classmethod(lambda cls, entry, task: pytest.fail("a refused spawn read its entry")))
    monkeypatch.setattr(reg, "resolve_run_id", lambda run_id: run_id)

    def run(record) -> None:
        monkeypatch.setattr(reg, "get_run", lambda run_id: LEAD if run_id == "lead" else record)
    return run


_ref = namedtuple("_ref", ("id", "revision"), defaults=("head",))
CRITIC = SimpleNamespace(agent="critic", community=None, agent_ref=None)
#: Another run of the asking run's conversation, the coordinator's: a start may name it as its parent (`--parent-run-id lead`).
LEAD = SimpleNamespace(agent="main", community=None, agent_ref=_ref("main"))


@pytest.mark.parametrize(("entry", "record", "kwargs", "said"), _through_each_entry([
    (CRITIC, dict(agent="backend-engineer"), "community agents and skills only"),
    (CRITIC, dict(agent="backend-engineer", machine="auto", project="p"), "community agents and skills only"),
    (CRITIC, dict(agent="backend-engineer", machine="auto", project="p", community="anything"), "on this PC only"),
    (SimpleNamespace(agent="lead", community=None, agent_ref=None), dict(machine="auto", project="p", community="x"), "on this PC only"),
    (SimpleNamespace(agent="lead", community=object(), agent_ref=None), dict(agent="backend-engineer"), "community agents and skills only"),
    (None, dict(agent="backend-engineer"), "has no record"),
    (CRITIC, dict(community="anything", parent_run_id="lead"), "as your own child"),
], ["local", "another PC", "another PC as a community id", "community on another PC for anyone", "a community run", "no record",
    "a community entry under another run of its conversation"]))
def test_a_spawn_beyond_the_grant_is_refused_before_anything_is_read_or_placed(asking, ask, entry, record, kwargs, said) -> None:
    asking(record)
    answer = ask(entry, **kwargs)
    assert answer.startswith("ERROR:") and said in answer


@pytest.mark.parametrize("entry", ["tool", "spawn"])
def test_a_role_holding_the_grant_alone_starts_no_mcp_member_holder(asking, ask, entry, monkeypatch: pytest.MonkeyPatch) -> None:
    asking(CRITIC)
    holder = SimpleNamespace(member="lib:abc", handing=lambda files: holder)
    monkeypatch.setattr(CommunityAgent, "read", classmethod(lambda cls, entry, task: holder))
    answer = ask(entry, community="lib:abc")
    assert answer.startswith("ERROR:") and "MCP server's holder" in answer


def _agent(role: str, delegates: tuple[str, ...] = (), revision: str = "head", tools: tuple[str, ...] = ("Read",),
           callers: tuple[str, ...] = ()) -> SimpleNamespace:
    """A role listing `tools` (Read alone), declaring each of `delegates` as its `ask_<role>` capability, called by every
    role (`*`) and naming each of `callers` among its callers."""
    capabilities = [SimpleNamespace(kind="delegate", name=f"ask_{each.replace('-', '_')}", agent=_ref(each)) for each in delegates]
    relations = tuple(AgentRelation(caller=each) for each in ("*", *callers))
    return SimpleNamespace(id=role, revision=revision, role_key=role, harness_tools=tools, capabilities=capabilities, relations=relations)


def _company() -> SimpleNamespace:
    """A catalog whose director declares two engineers, another lead the deployer (so the catalog declares that name too,
    never the director's revision), an earlier director revision the backend engineer alone, a coordinator whose own
    list names agent_spawn, and the roles naming their callers: two checks and a researcher their makers, a teacher its
    manager, the other lead and a reviewer the director; another reviewer names nobody (`*` alone). The coordinator declares
    both reviewers at their heads and the researcher at an earlier revision (a pin gone stale)."""
    heads = [_agent("director", ("app-engineer", "backend-engineer")), _agent("ops-lead", ("deployer",), callers=("director",)),
             _agent("app-engineer"), _agent("backend-engineer"), _agent("deployer"), _agent("main", ("code-reviewer", "visual-critic"), tools=("Read", f"{PREFIX}agent_spawn")),
             _agent("threat-modeler", callers=("backend-engineer",)), _agent("ux-critic", callers=("app-engineer",)),
             _agent("web-researcher", callers=("backend-engineer", "app-engineer")), _agent("teacher", callers=("support-manager",)),
             _agent("support-manager"), _agent("code-reviewer", callers=("director",)), _agent("visual-critic")]
    heads[5].capabilities.append(SimpleNamespace(kind="delegate", name="ask_web_researcher", agent=_ref("web-researcher", "earlier")))
    earlier = (_agent("director", ("backend-engineer",), revision="earlier"), _agent("web-researcher", revision="earlier"))

    def role(key: str):
        if (found := next((agent for agent in heads if agent.role_key == key), None)) is None:
            raise RoleAbsent(sentence="absent")
        return found

    def revision(reference):
        held = next((agent for agent in (*heads, *earlier) if (agent.id, agent.revision) == (reference.id, reference.revision)), None)
        if held is None:
            raise RoleAbsent(sentence="pinned revision absent")
        return held
    snapshot = SimpleNamespace(agents=heads, role=role, revision=lambda reference: revision(reference) if reference.revision == "head" else role(""))
    snapshot.delegate_name = lambda name: CatalogSnapshot.delegate_name(snapshot, name)
    snapshot.delegated = lambda name: CatalogSnapshot.delegated(snapshot, name)
    catalog = SimpleNamespace(snapshot=snapshot, role=role, revision=revision)
    catalog.at_revision = lambda reference: revision(reference) and catalog
    return catalog


def _run(role: str, revision: str | None = "head", community: object | None = None) -> SimpleNamespace:
    return SimpleNamespace(agent=role, community=community, agent_ref=_ref(role, revision) if revision else None)


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> tuple[Policy, dict]:
    """The company's policy, and what a start let through reached its launch with (here, or on another PC)."""
    company, reached = _company(), {}
    policy = Policy(catalog=company, relations={agent.role_key: agent.relations for agent in company.snapshot.agents})

    def asked(*_provider_and_task, **fields):
        reached.update(fields)
        raise ValueError("reached the launch")
    monkeypatch.setattr(spawn_line, "load_policy", lambda: policy)
    monkeypatch.setattr(run, "AgentRevisionRef", _ref)   # an unpinned parent resolves from its role's head, named as this company names revisions
    monkeypatch.setattr(agents, "PROVIDERS", {"any": SimpleNamespace(valid_definition=lambda name: True, permission_modes=lambda: ())})
    monkeypatch.setattr(spawn_line.Spawn, "asked", asked)
    monkeypatch.setattr(terminal, "run_agent", asked)
    monkeypatch.setattr(agents, "_peer_spawn", lambda machine, project, task, agent, *rest: reached.update(agent=agent) or "placed")
    monkeypatch.setattr(terminal, "_spawn_on_machine", lambda *args, agent, **named: reached.update(agent=agent) or print("placed"))
    return policy, reached


DIRECTOR = _run("director")
BACKEND = _run("backend-engineer")
APP = "ask_app_engineer"
OWN = "its own delegates (ask_app_engineer, ask_backend_engineer)"
NAMING_APP = "the roles naming it among their callers by name (ux-critic, web-researcher: agent=<one of them>)"
NAMING_BACKEND = "the roles naming it among their callers by name (threat-modeler, web-researcher: agent=<one of them>)"
REVIEW = "ask_code_reviewer"
ONLY = "community agents and skills only"
UNREAD = "cannot be read"


@pytest.mark.parametrize(("entry", "record", "kwargs", "said"), _through_each_entry([
    (DIRECTOR, dict(delegate=APP), None),
    (DIRECTOR, dict(delegate="app-engineer"), None),
    (DIRECTOR, dict(agent="backend-engineer"), None),
    (DIRECTOR, dict(agent_ref=_ref("app-engineer")), None),
    (DIRECTOR, dict(delegate=APP, agent="app-engineer", agent_ref=_ref("app-engineer")), None),
    (DIRECTOR, dict(agent="backend-engineer", machine="auto", project="p"), None),
    (_run("director", None), dict(delegate=APP), None),
    (_run("director", "earlier"), dict(delegate="ask_backend_engineer"), None),
    (_run("director", "earlier"), dict(delegate=APP), "its own delegates (ask_backend_engineer)"),
    (DIRECTOR, dict(delegate="ask_deployer"), OWN),
    (DIRECTOR, dict(agent="deployer"), OWN),
    (DIRECTOR, dict(agent="no-such-role"), OWN),
    (DIRECTOR, dict(agent=APP), OWN),
    (DIRECTOR, dict(agent_ref=_ref("deployer")), OWN),
    (DIRECTOR, dict(agent_ref=_ref("app-engineer", "another")), OWN),
    (DIRECTOR, dict(), OWN),
    (DIRECTOR, dict(delegate=APP, agent="deployer"), OWN),
    (DIRECTOR, dict(delegate=APP, agent="backend-engineer"), OWN),
    (DIRECTOR, dict(delegate=APP, agent_ref=_ref("deployer")), OWN),
    (DIRECTOR, dict(agent="app-engineer", agent_ref=_ref("deployer")), OWN),
    (DIRECTOR, dict(agent="deployer", agent_ref=_ref("app-engineer")), OWN),
    (DIRECTOR, dict(delegate=APP, machine="auto", project="p"), OWN),
    (DIRECTOR, dict(delegate=APP, agent="deployer", machine="auto", project="p"), OWN),
    (_run("director", "gone"), dict(delegate=APP), UNREAD),
    (_run("removed-role"), dict(delegate=APP), UNREAD),
    (_run("director", community=object()), dict(delegate=APP), ONLY),
    (_run("app-engineer"), dict(delegate="ask_backend_engineer"), ONLY),
    (_run("app-engineer"), dict(agent="backend-engineer"), ONLY),
    (_run("ops-lead"), dict(delegate="ask_deployer", for_run="r1"), None),
    (_run("app-engineer"), dict(delegate="ask_deployer", for_run="r1"), ONLY),
    (_run("app-engineer"), dict(agent="app-engineer", helper=True), None),
    (_run("app-engineer"), dict(agent="app-engineer", continues="r1"), None),
    (_run("app-engineer"), dict(agent="app-engineer"), None),
    (_run("app-engineer"), dict(agent="backend-engineer", helper=True), ONLY),
    (_run("app-engineer"), dict(agent="backend-engineer", continues="r1"), ONLY),
    (_run("app-engineer"), dict(agent="app-engineer", agent_ref=_ref("app-engineer", "another")), ONLY),
    (_run("app-engineer"), dict(agent="app-engineer", machine="auto", project="p"), ONLY),
    (_run("app-engineer", community=object()), dict(agent="app-engineer"), ONLY),
    (DIRECTOR, dict(delegate=APP, agent="director"), OWN),
    (BACKEND, dict(agent="threat-modeler"), None),
    (_run("app-engineer"), dict(agent="ux-critic"), None),
    (_run("app-engineer"), dict(agent="code-reviewer"), NAMING_APP),
    (_run("support-manager"), dict(agent="teacher"), None),
    (BACKEND, dict(agent="web-researcher"), None),
    (BACKEND, dict(agent="visual-critic"), NAMING_BACKEND),
    (DIRECTOR, dict(agent="visual-critic"), OWN),
    (DIRECTOR, dict(agent="ops-lead"), None),
    (BACKEND, dict(agent="threat-modeler", for_run="r1"), None),
    (BACKEND, dict(agent_ref=_ref("threat-modeler")), None),
    (BACKEND, dict(agent="threat-modeler", machine="auto", project="p"), None),
    (_run("backend-engineer", "gone"), dict(agent="threat-modeler"), UNREAD),
    (BACKEND, dict(agent_ref=_ref("threat-modeler", "earlier")), NAMING_BACKEND),
    (BACKEND, dict(delegate="ask_threat_modeler"), NAMING_BACKEND),
    (BACKEND, dict(agent="threat-modeler", delegate="ask_threat_modeler"), NAMING_BACKEND),
    (BACKEND, dict(agent="threat-modeler", agent_ref=_ref("web-researcher")), NAMING_BACKEND),
    (BACKEND, dict(agent_ref=_ref("threat-modeler"), machine="auto", project="p"), NAMING_BACKEND),
    (_run("backend-engineer", community=object()), dict(agent="threat-modeler"), ONLY),
    (_run("threat-modeler"), dict(agent="backend-engineer"), ONLY),
    (DIRECTOR, dict(delegate=REVIEW), None),
    (DIRECTOR, dict(delegate=REVIEW, for_run="r1"), None),
    (DIRECTOR, dict(delegate="code-reviewer", agent="code-reviewer", agent_ref=_ref("code-reviewer")), None),
    (DIRECTOR, dict(delegate="ask_visual_critic"), OWN),
    (DIRECTOR, dict(delegate=REVIEW, agent="ops-lead"), OWN),
    (DIRECTOR, dict(delegate=REVIEW, agent_ref=_ref("ops-lead")), OWN),
    (DIRECTOR, dict(delegate=REVIEW, machine="auto", project="p"), OWN),
    (_run("app-engineer"), dict(delegate=REVIEW), NAMING_APP),
    (BACKEND, dict(delegate="ask_web_researcher"), NAMING_BACKEND),
    (BACKEND, dict(agent="web-researcher", parent_run_id="lead"), NAMING_BACKEND),
    (BACKEND, dict(agent_ref=_ref("web-researcher", "earlier")), NAMING_BACKEND),
    (DIRECTOR, dict(agent="code-reviewer", parent_run_id="lead"), None),
    (DIRECTOR, dict(agent_ref=_ref("code-reviewer")), None),
    (BACKEND, dict(agent_ref=_ref("visual-critic")), NAMING_BACKEND),
    (BACKEND, dict(delegate="ask_visual_critic"), NAMING_BACKEND),
    (BACKEND, dict(agent="visual-critic", parent_run_id="lead"), NAMING_BACKEND),
    (DIRECTOR, dict(delegate="ask_visual_critic", parent_run_id="lead"), OWN),
    (_run("app-engineer"), dict(delegate="ask_app_engineer"), None),
    (_run("app-engineer"), dict(agent_ref=_ref("app-engineer")), None),
    (_run("director", "earlier"), dict(agent_ref=_ref("director", "earlier")), None),
    (_run("director", "earlier"), dict(agent="director"), None),
], [
    "its delegate by name", "its delegate spelled as the role", "its delegate as agent", "its delegate's exact revision",
    "its delegate named three ways", "its delegate on another PC", "an unpinned run reads its role's head",
    "the pinned revision's delegate", "a delegate only the head declares", "another lead's delegate",
    "another lead's delegate as agent", "an unknown role", "a capability's name as agent", "another role's revision",
    "its delegate at a revision it does not pin", "no role named", "its delegate beside another lead's role",
    "its delegate beside another of its own", "its delegate beside another role's revision", "its delegate as agent beside another revision",
    "another role as agent beside its delegate's revision", "another PC told no role", "another PC told another role beside its delegate",
    "a pinned revision the catalog cannot answer for", "a role the catalog no longer holds", "a community run",
    "a maker declaring none", "a maker declaring none, by agent",
    "a check its revision declares, for a run it names", "a check its revision does not declare, for a run it names",
    "its own role as a helper", "its own role taking over", "its own role", "another role as a helper", "another role taking over",
    "its own role at a revision it does not run", "its own role on another PC", "a community run naming its caller's role",
    "its delegate beside its own role",
    "a check naming its role", "another check naming its role", "a check naming every caller alone", "a role naming its role that is no check",
    "a researcher naming its role", "a reviewer naming nobody", "a reviewer naming nobody, asked by a lead", "another lead naming its role",
    "a check naming its role, for a run it names", "a role naming it, by its head revision", "a role naming it, on another PC",
    "a role naming it while its own revision cannot be read", "a role naming it, at an earlier revision", "a role naming it, by a delegate name nobody declares",
    "a role naming it beside a delegate name nobody declares", "a role naming it beside another's revision", "a role naming it on another PC told no role",
    "a community run of a named role", "the role it names asking back",
    "a check naming its role, by the catalog's delegate name", "a check naming its role, by its delegate name for a run it names",
    "a check naming its role, named three ways", "a reviewer naming nobody, by its delegate name",
    "a check's delegate name beside another role naming it", "a check's delegate name beside another role's revision",
    "a check's delegate name on another PC told no role", "a check naming another role, by its delegate name",
    "a role naming it, by a delegate name the catalog pins at an earlier revision",
    "a role naming it, under a parent pinning it at an earlier revision", "a role naming it, by that earlier revision",
    "a check naming its role, under a parent pinning its head", "a check naming its role, by its head revision",
    "a reviewer naming nobody, by its head revision", "a reviewer naming nobody, by its delegate name, asked by a maker",
    "a reviewer naming nobody, under a parent declaring it", "a reviewer naming nobody, by its delegate name under a parent declaring it",
    "its own role by its delegate name", "its own role by its head revision", "its own role at the earlier revision it runs",
    "its own role's head while it runs an earlier revision",
]))
def test_a_role_starts_the_delegates_its_own_revision_declares_and_no_other_role(asking, ask, launches, entry, record, kwargs, said) -> None:
    """Through each entry itself: a start it lets through reaches the launch (another PC with `machine`) carrying no bare role
    name but one of the asking run's own delegates (what an overflow to another PC would start, `Spawn._role_name`) or its
    own role, and what that launch resolves it to (role and revision, under the parent it names) is one of: a delegate its
    revision declares, the head of a role naming its role, its own role at its revision or head (2026-12-22: a start named
    by a role naming the caller, under a parent pinning that role earlier, was judged at the head and started the earlier one)."""
    asking(record)
    policy, reached = launches
    answer = ask(entry, **kwargs)
    if said is None:
        own = {record.agent, *policy.callable_by(record.agent)}
        if record.agent_ref is None or record.agent_ref.revision != "gone":
            own |= {pin.id for pin in policy.own_delegates(record.agent, record.agent_ref).values()}
        assert answer == ("placed" if "machine" in kwargs else "ERROR: reached the launch")
        assert reached["agent"] in own or (reached["agent"] is None and "machine" not in kwargs)
        if "machine" not in kwargs:   # what the launch resolves from what reached it (`Policy.for_launch`'s own reading), never outside the rule
            role, pin = run.launch_pin(policy, reached["agent"], reference=reached.get("agent_ref"),
                                       parent=reached.get("parent_run_id") or "r1", delegate=reached.get("delegate"))
            within = {*policy.own_delegates(record.agent, record.agent_ref).values(), *map(_ref, policy.callable_by(record.agent)),
                      _ref(record.agent), record.agent_ref}
            assert (pin or _ref(role)) in within
    else:
        assert answer.startswith("ERROR:") and said in answer and ONLY in answer and not reached
        assert ("its own delegates" in answer) == ("its own delegates" in said)


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize(("caller", "record"), [(None, None), ("r1", _run("main"))], ids=["no run asking", "a role whose list names agent_spawn"])
def test_the_person_s_terminal_and_a_role_naming_agent_spawn_start_any_role(asking, ask, launches, monkeypatch, entry, caller, record) -> None:
    asking(record)
    monkeypatch.setattr(messaging, "asking_run", lambda: caller)
    assert ask(entry, agent="deployer") == "ERROR: reached the launch" and launches[1]["agent"] == "deployer"


@pytest.mark.parametrize("entry", ENTRIES)
def test_a_unit_systemd_run_started_starts_no_agent_whatever_run_its_variables_name(asking, ask, launches, monkeypatch, entry) -> None:
    asking(_run("main"))
    monkeypatch.setattr(Caller, "unowned", lambda self: True)
    answer = ask(entry, agent="deployer")
    assert answer.startswith("ERROR:") and "systemd-run" in answer and not launches[1]
