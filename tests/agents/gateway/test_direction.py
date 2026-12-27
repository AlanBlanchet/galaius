"""The agent heading a conversation gives work to the directors, each director to its own people. Owner 2026-12-27: « by default
galaius calls the backend engineers etc... on its own, whereas we should have the directors for those, for the project, they're
the ones who decide »; « some agents are being called whereas they're not in the team »."""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from galaius.account.caller import Caller
from galaius.agents import messaging, registry as reg, spawn_line
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.connection import RoleAbsent
from galaius.agents.gateway.project_team import ProjectTeams
from galaius.agents.messaging import Asker
from galaius.agents.policy import Policy
from galaius.agents.spawn_line import Spawn
from galaius.agents.turns import commands
from galaius.cli.commands.agents import spawn as terminal
from galaius.server.tools import agents as tool
from galaius_core import AgentRelation, AgentRevisionRef

HEAD = uuid.UUID(int=99)
ASKING, MANAGER_RUN, OWN_RUN, OTHER_RUN = (str(uuid.UUID(int=n << 96)) for n in range(1, 5))

#: The company: each role, whom it reports to, its department.
CHART = {
    "main": (None, None), "production-manager": ("main", "direction"), "marketing-director": ("main", "direction"), "finance-director": ("main", "direction"),
    "legal-director": ("main", "direction"), "backend-engineer": ("production-manager", "engineering"), "deployer": ("production-manager", "engineering"),
    "tester": ("main", "quality"), "ux-critic": ("main", "quality"), "threat-modeler": ("main", "quality"), "web-researcher": ("marketing-director", "research"),
    "writer": ("marketing-director", "production"), "accountant": ("finance-director", "production"), "librarian": ("main", "records"),
    "proofreader": ("librarian", "records"), "greeter": ("main", None), "loner": (None, None),
    "desk-lead": ("production-manager", "engineering"), "desk-hand": ("desk-lead", "engineering"),
}
#: The roles only these may call; every other one answers anyone.
NAMED_CALLERS = {"production-manager": ("main", "marketing-director"), "legal-director": ("marketing-director",)}


def _agent(role: str) -> SimpleNamespace:
    boss, department = CHART[role]
    identity = lambda key: uuid.uuid5(uuid.NAMESPACE_URL, key)  # noqa: E731
    led = [each for each, (over, _) in CHART.items() if over == role]
    return SimpleNamespace(
        id=identity(role), revision=HEAD, role_key=role, name=role.replace("-", " ").capitalize(), department=department, reports_to=identity(boss) if boss else None,
        harness_tools=None if role == "main" else ("Read",), relations=tuple(AgentRelation(caller=each) for each in NAMED_CALLERS.get(role, ("*",))),
        capabilities=[SimpleNamespace(kind="delegate", name=f"ask_{each.replace('-', '_')}", agent=AgentRevisionRef(id=identity(each), revision=HEAD)) for each in led])


def _policy(**changed) -> Policy:
    heads = [_agent(role) for role in CHART]

    def found(matches) -> SimpleNamespace:
        if (held := next((agent for agent in heads if matches(agent)), None)) is None:
            raise RoleAbsent(sentence="absent")
        return held

    role = lambda key: found(lambda agent: agent.role_key == key)  # noqa: E731
    revision = lambda reference: found(lambda agent: (agent.id, agent.revision) == (reference.id, reference.revision))  # noqa: E731
    catalog = SimpleNamespace(snapshot=SimpleNamespace(agents=heads, role=role, revision=revision), role=role, revision=revision)
    catalog.at_revision = lambda reference: revision(reference) and catalog
    return Policy(**{"catalog": catalog, "relations": {agent.role_key: agent.relations for agent in heads},
                     "departments": {agent.role_key: agent.department for agent in heads if agent.department}, **changed})


def _team(name: str = "Shop", team: str | None = "Launch", **under: str | None) -> dict:
    """A project as its server says it: each agent of its team by role, and the one it stands under there."""
    label = lambda key: key.replace("_", " ").capitalize()  # noqa: E731
    return {"name": name, "team": team, "agents": [
        {"role_key": key.replace("_", "-"), "name": label(key), "under": label(over) if over else None, "leads": [label(each) for each, boss in under.items() if boss == key]}
        for key, over in under.items()]}


NO_TEAM = _team(team=None)
#: A person's team drawn with no director in it: every one of them straight under the main agent.
FLAT = _team(greeter=None, ux_critic=None, tester=None)
FLAT_MAKERS = _team(backend_engineer=None, finance_director=None, tester=None)
LED = _team(production_manager=None, backend_engineer="production_manager", tester="production_manager")
#: He put the tester over the backend engineer, and the marketing director over the tester.
HIS_WAY = _team(marketing_director=None, tester="marketing_director", backend_engineer="tester")
#: An engineer with someone under it, below its director, then drawn straight under the main agent: leading one agent makes no director.
LEADS_ONE = _team(production_manager=None, backend_engineer="production_manager", deployer="backend_engineer")
LEADS_ONE_ALONE = _team(backend_engineer=None, deployer="backend_engineer")
#: Leaders straight under the main agent there, with nobody over them in the chart either.
OWN_LEADERS = _team(greeter=None, writer="greeter", tester=None, ux_critic="tester")


@pytest.fixture
def asks(monkeypatch):
    """A start of `role` asked by the coordinator's run (else by `asker`), its conversation in `projects` (an exception: not read)."""
    read: list[tuple] = []
    runs = {ASKING: SimpleNamespace(run_id=ASKING, agent="main", community=None, agent_ref=None, parent_run_id=None, session_id="talk", taken_by=None),
            MANAGER_RUN: SimpleNamespace(run_id=MANAGER_RUN, agent="production-manager", community=None, agent_ref=None, parent_run_id=ASKING, session_id="talk", taken_by=None)}
    for run_id, parent in ((OWN_RUN, ASKING), (OTHER_RUN, MANAGER_RUN)):
        runs[run_id] = SimpleNamespace(run_id=run_id, agent="backend-engineer", community=None, agent_ref=None, parent_run_id=parent, session_id="talk", taken_by=None,
                                       plays=lambda role: role == "backend-engineer")
    monkeypatch.setattr(reg, "get_run", runs.get)
    monkeypatch.setattr(reg, "resolve_run_id", lambda run_id: run_id if run_id in runs else None)
    monkeypatch.setattr(reg, "conversation_of", lambda run_id: ASKING)
    monkeypatch.delenv("GALAIUS_PARENT_RUN_ID", raising=False)

    def ask(role: str, projects=(), *, asker: Asker | None = None, policy: Policy | None = None, **named) -> str | None:
        def teams(cls, run_id, project=None):
            read.append((run_id, project))
            if isinstance(projects, Exception):
                raise projects
            return cls.model_validate({"projects": list(projects)})
        monkeypatch.setattr(ProjectTeams, "read", classmethod(teams))
        monkeypatch.setattr(spawn_line, "load_policy", lambda: policy or _policy())
        free, refused = Spawn.reach(asker or Asker(kind="run", run_id=ASKING, role="main"), None, named.pop("machine", None), agent=role, **named)
        assert not (free and refused)
        return refused
    ask.read, ask.runs = read, runs
    return ask


UNKNOWN = ValueError("the server does not know this conversation yet")
MANAGER, NOT_IN_TEAM = "agent=production-manager", "not in this project's team"


@pytest.mark.parametrize(("role", "projects", "said"), [
    ("backend-engineer", [NO_TEAM], MANAGER),
    ("backend-engineer", [], MANAGER),
    ("backend-engineer", [FLAT], MANAGER),
    ("backend-engineer", [FLAT_MAKERS], MANAGER),
    ("backend-engineer", [LED], MANAGER),
    ("backend-engineer", [HIS_WAY], "agent=marketing-director"),
    ("desk-hand", [], MANAGER),                          # the leader nearest the main agent, not the one just over it
    ("desk-lead", [], MANAGER), ("backend-engineer", [LEADS_ONE], MANAGER), ("backend-engineer", [LEADS_ONE_ALONE], MANAGER),
    ("greeter", [OWN_LEADERS], None), ("tester", [OWN_LEADERS], None),
    ("librarian", [_team(production_manager=None, librarian="production_manager", proofreader="librarian")], MANAGER),
    *((check, [team], MANAGER) for check in ("tester", "ux-critic", "threat-modeler") for team in (NO_TEAM, FLAT, LED)),
    ("tester", [HIS_WAY], "agent=marketing-director"),   # it leads people there, under a director
    ("web-researcher", [FLAT], "agent=marketing-director"),
    ("accountant", [FLAT], "agent=finance-director"),
    ("proofreader", [], "agent=librarian"),
    *((director, [team], None) for director in ("production-manager", "marketing-director", "finance-director", "librarian") for team in (NO_TEAM, FLAT, LED)),
    ("greeter", [NO_TEAM], None), ("greeter", [FLAT], None), ("greeter", [LED], NOT_IN_TEAM),
    ("loner", [], None), ("loner", [LED], NOT_IN_TEAM),
    *(("main", [team], None) for team in (NO_TEAM, FLAT, LED)),   # its own role: a hand-off once its context is full, a helper
    ("greeter", UNKNOWN, None), ("backend-engineer", UNKNOWN, MANAGER), ("production-manager", UNKNOWN, None),
    ("greeter", [LED, FLAT], None), ("greeter", [LED, LED], NOT_IN_TEAM), ("backend-engineer", [LED, FLAT], MANAGER),
], ids=lambda value: value if isinstance(value, str) else None)
def test_the_main_agent_starts_directors_and_is_told_the_director_of_anyone_else(asks, role, projects, said):
    refused = asks(role, projects)
    assert (refused is None) if said is None else (said in refused and role in refused)


def test_a_director_is_started_without_asking_the_server_anything(asks):
    """Work can always be given: a server that is slow or away never stands between the main agent and a director."""
    assert asks("production-manager", RuntimeError("asked")) is None and asks.read == []


def test_the_project_a_start_names_is_the_one_whose_team_decides(asks):
    both = [_team("Shop", greeter=None), _team("Office", tester=None)]
    assert asks("greeter", both, machine="auto", project="Shop") is None and NOT_IN_TEAM in asks("greeter", both, machine="auto", project="office")


@pytest.mark.parametrize(("asker", "said"), [
    (Asker(kind="session", role=Asker.COORDINATOR), MANAGER),
    (Asker(kind="run", run_id=ASKING, role="main", outside="session"), MANAGER),
    (Asker(kind="run", run_id=ASKING, role="main", outside="person"), None),     # galaius's own service, asking a review on the coordinator's behalf
    (Asker(kind="person"), None),
    (Asker(kind="run", run_id=MANAGER_RUN, role="production-manager"), None),
], ids=["an editor session", "an editor session naming a run", "the runtime's own review", "the person's terminal", "the director"])
def test_who_asks_decides(asks, asker, said):
    refused = asks("backend-engineer", [LED], asker=asker)
    assert (refused is None) if said is None else said in refused


def test_a_director_starts_its_own_people_and_the_checks(asks):
    manager = Asker(kind="run", run_id=MANAGER_RUN, role="production-manager")
    assert [asks(role, [FLAT], asker=manager) for role in ("backend-engineer", "deployer", "tester", "ux-critic")] == [None] * 4


@pytest.mark.parametrize(("continues", "role", "passes"), [(OWN_RUN, "backend-engineer", True), (OTHER_RUN, "backend-engineer", False), (OWN_RUN, "deployer", False), ("gone", "backend-engineer", False)],
                         ids=["its own agent's", "a director's agent's", "another role", "no such run"])
def test_a_hand_off_of_an_agent_it_started_itself_goes_on(asks, continues, role, passes):
    assert (asks(role, [LED], continues=continues) is None) is passes


@pytest.mark.parametrize(("role", "policy", "said"), [
    ("backend-engineer", dict(paused_roles=("production-manager",)), None),
    ("tester", dict(paused_roles=("production-manager",)), None),
    ("desk-hand", dict(paused_roles=("production-manager",)), "agent=desk-lead"),
    ("backend-engineer", dict(catalog=None), None),
], ids=["its director paused here", "a check, its director paused here", "the next leader down", "no company here"])
def test_a_refusal_never_names_a_director_that_cannot_be_started(asks, role, policy, said):
    refused = asks(role, [], policy=_policy(**policy))
    assert (refused is None) if said is None else said in refused


def test_a_leader_who_answers_only_others_is_not_the_one_named(asks):
    refused = asks("writer", [_team(legal_director=None, writer="legal_director")])
    assert "agent=marketing-director" in refused and "legal" not in refused


@pytest.mark.parametrize(("entry", "named", "said"), [
    (dict(kind="agent"), "id", "Marketing director (agent=marketing-director)"),
    (dict(kind="skill"), "id", None),
    (dict(kind="agent"), "role:backend-engineer", MANAGER),
    (dict(kind="skill"), "role:backend-engineer+id", MANAGER),
    (dict(kind="agent", member="lib:x", role="backend-engineer"), "lib:x", MANAGER),
    (dict(kind="agent", member="lib:x", role="librarian"), "lib:x", None),
], ids=["an agent", "a skill", "a role of ours as an entry", "a role of ours with a skill added", "a server's holder", "a director holding a server"])
def test_a_community_agent_is_a_director_s_to_start_and_a_skill_is_not(asks, entry, named, said):
    asks("production-manager")
    started = CommunityAgent.model_construct(**{"member": None, "role": None, **entry})
    main, manager = Asker(kind="run", run_id=ASKING, role="main"), Asker(kind="run", run_id=MANAGER_RUN, role="production-manager")
    refused = Spawn.entry_refusal(main, named, started, True)
    assert (refused is None) if said is None else said in refused
    assert Spawn.entry_refusal(Asker(kind="person"), named, started, True) is None
    assert entry.get("member") or Spawn.entry_refusal(manager, named, started, False) is None


@pytest.mark.parametrize("entry", ["tool", "spawn", "run", "native"])
def test_every_entry_asks_the_same_rule(asks, monkeypatch, capsys, entry):
    asks("greeter")
    monkeypatch.setattr(messaging.Asker, "asking", classmethod(lambda cls: Asker(kind="run", run_id=ASKING, role="main")))
    monkeypatch.setattr(Spawn, "asked", lambda **asked: pytest.fail("a refused start was made"))
    if entry == "tool":
        said = asyncio.run(tool.agent_spawn(task="t", agent="backend-engineer"))
    elif entry == "native":
        printed = []
        with Caller.here().bound():
            asyncio.run(commands.Start(command="agents spawn", task="t", agent="backend-engineer").run(printed.append))
        said = printed[0].err
    else:
        with pytest.raises(SystemExit):
            (terminal.agents_spawn if entry == "spawn" else terminal.agents_run)("t", agent="backend-engineer")
        said = capsys.readouterr().err
    assert MANAGER in said and "ERROR" in said
