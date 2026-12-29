"""The agent heading a conversation gives work to the directors, each director to its own people. Owner 2026-12-27: « by default
galaius calls the backend engineers etc... on its own, whereas we should have the directors for those, for the project, they're
the ones who decide »; « some agents are being called whereas they're not in the team »."""

import asyncio
import random
import uuid
from types import SimpleNamespace

import pytest

from galaius.account.caller import Caller
from galaius.agents import messaging, registry as reg, spawn_line
from galaius.agents.catalog import relations
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.connection import RoleAbsent
from galaius.agents.gateway import direction
from galaius.agents.gateway.project_team import ProjectTeam, ProjectTeams
from galaius.agents.messaging import Asker
from galaius.agents.policy import Policy
from galaius.agents.spawn_line import Spawn
from galaius.agents.turns import commands
from galaius.cli.commands.agents import spawn as terminal
from galaius.machine.peer.client import PeerClient, PeerUnavailable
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
#: What a role says of itself; the others have a summary alone.
DESCRIBED = {"finance-director": "Use when: MONEY is the ask, e.g. an invoice (v1.2). Leads the accountant. Skip offers.", "marketing-director": "use when a page is\nSHOWN outside"}
#: The roles only these may call; every other one answers anyone.
NAMED_CALLERS = {"production-manager": ("main", "marketing-director"), "legal-director": ("marketing-director",)}


def _agent(role: str) -> SimpleNamespace:
    boss, department = CHART[role]
    identity = lambda key: uuid.uuid5(uuid.NAMESPACE_URL, key)  # noqa: E731
    led = [each for each, (over, _) in CHART.items() if over == role]
    return SimpleNamespace(
        id=identity(role), revision=HEAD, role_key=role, name=role.replace("-", " ").capitalize(), department=department, reports_to=identity(boss) if boss else None,
        description=DESCRIBED.get(role, ""), summary=f"Does the {role} work.",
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
    monkeypatch.setattr(relations, "outgrown", lambda run: run.run_id in ask.full)
    ask.read, ask.runs, ask.full = read, runs, set()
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


SHOP, OFFICE, ELSEWHERE = (str(uuid.UUID(int=n)) for n in range(11, 14))


@pytest.mark.parametrize(("project", "said"), [("Shop", None), ("office", NOT_IN_TEAM), (SHOP, None), (OFFICE, NOT_IN_TEAM), ("Garden", None), (ELSEWHERE, None), (None, None)],
                         ids=["by name", "by name, case aside", "by id", "by id, not in its team", "another project", "another project by id", "none named"])
def test_the_project_a_start_names_is_the_one_whose_team_decides(asks, monkeypatch, project, said):
    """One the conversation is not in: the company's chart alone, never another project's team."""
    named = SimpleNamespace(projects=[SimpleNamespace(id=uuid.UUID(key), name=name) for key, name in ((SHOP, "Shop"), (OFFICE, "Office"), (ELSEWHERE, "Garden"))])
    monkeypatch.setattr(PeerClient, "projects", lambda self: named)
    both = [_team("Shop", greeter=None), _team("Office", tester=None)]
    refused = asks("greeter", both, machine="auto", project=project)
    assert (refused is None) if said is None else said in refused
    assert MANAGER in asks("backend-engineer", both, machine="auto", project=project)


def test_a_project_whose_id_cannot_be_read_leaves_the_chart_to_decide(asks, monkeypatch):
    def away(self):
        raise PeerUnavailable("not running")
    monkeypatch.setattr(PeerClient, "projects", away)
    office = [_team("Office", tester=None)]
    assert asks("greeter", office, machine="auto", project=OFFICE) is None and MANAGER in asks("backend-engineer", office, machine="auto", project=OFFICE)


@pytest.mark.parametrize("machine", ["auto", "desk"])
def test_a_start_on_another_pc_naming_nobody_keeps_its_default(asks, machine):
    asks("greeter")
    for asker in (Asker(kind="run", run_id=ASKING, role="main"), Asker(kind="session", role="main")):
        assert Spawn.reach(asker, None, machine, project="Shop") == (True, None)
    assert Spawn.reach(asker, None, None)[1] is not None, "here, a start names its agent"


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
    asks.full |= {OWN_RUN, OTHER_RUN}
    assert (asks(role, [LED], continues=continues) is None) is passes


def test_an_agent_it_started_with_room_left_is_handed_to_nobody_and_new_work_goes_to_the_director(asks):
    assert MANAGER in asks("backend-engineer", [LED], continues=OWN_RUN)


@pytest.mark.parametrize(("role", "policy", "said"), [
    ("backend-engineer", dict(paused_roles=("production-manager",)), None),
    ("tester", dict(paused_roles=("production-manager",)), None),
    ("desk-hand", dict(paused_roles=("production-manager",)), "agent=desk-lead"),
    ("backend-engineer", dict(catalog=None), None),
], ids=["its director paused here", "a check, its director paused here", "the next leader down", "no company here"])
def test_a_refusal_never_names_a_director_that_cannot_be_started(asks, role, policy, said):
    refused = asks(role, [], policy=_policy(**policy))
    assert (refused is None) if said is None else said in refused


ONLY_MAIN = (AgentRelation(caller="main"),)
#: The chart has the proofreader under the librarian: he drew them the other way round on this project.
ROUND = _team(proofreader=None, librarian="proofreader")


@pytest.mark.parametrize(("role", "projects", "callers", "said"), [
    ("librarian", [ROUND], {}, None), ("proofreader", [ROUND], {}, None),
    ("tester", [], {"tester": ONLY_MAIN}, None), ("backend-engineer", [], {"backend-engineer": ONLY_MAIN}, None),
    ("tester", [_team(production_manager=None, tester="production_manager")], {"tester": ONLY_MAIN}, MANAGER),   # its server names it to its leader there
    ("greeter", [_team(tester=None, greeter="tester")], {}, "agent=tester"),       # leading someone there, under nobody: the main agent starts it
], ids=["one circle, one end", "one circle, the other", "a check only main calls", "a maker only main calls", "the same, put under a director", "under a check"])
def test_a_refusal_never_names_a_director_that_cannot_start_it(asks, role, projects, callers, said):
    policy = _policy()
    refused = asks(role, projects, policy=_policy(relations={**policy.relations, **callers}))
    assert (refused is None) if said is None else said in refused


@pytest.mark.parametrize("seed", range(60))
def test_whoever_a_refusal_names_can_be_started_and_have_the_work_done(asks, seed):
    """Whatever is drawn, paused or closed to some: no role is left that nobody can start."""
    draw = random.Random(seed)
    roles = [role for role in CHART if role != "main"]

    def team(name: str) -> dict:
        held = draw.sample(roles, draw.randint(0, 9))
        return _team(name, draw.choice(["Launch", None]), **{role.replace("-", "_"): draw.choice([None, *(each.replace("-", "_") for each in held)]) for role in held})
    projects = [team(f"P{n}") for n in range(draw.randint(0, 2))]
    policy = _policy()
    closed = {role: (AgentRelation(caller=draw.choice(["main", *roles])),) for role in draw.sample(roles, 4)}
    policy = _policy(relations={**policy.relations, **closed}, paused_roles=tuple(draw.sample(roles, 2)))
    refusals = {role: asks(role, projects, policy=policy) for role in roles}

    def under(leader: str, role: str) -> bool:
        called = {agent["name"] for project in projects for agent in project["agents"] if agent["role_key"] == leader}
        return any(agent["role_key"] == role and agent["under"] in called for project in projects for agent in project["agents"])

    def done(leader: str, role: str, seen: frozenset[str] = frozenset()) -> bool:
        below = [each for each in roles if each not in seen and each not in policy.paused_roles and (policy.starts(leader, each) or under(leader, each))]
        return role in below or any(done(each, role, seen | {leader, each}) for each in below)
    for role, refused in refusals.items():
        if role in policy.paused_roles:
            assert "is paused" in refused
        elif refused is not None and NOT_IN_TEAM not in refused:
            named = refused.partition("--agent ")[2].partition(")")[0]
            assert refusals[named] is None and policy.answers(named, "main") and done(named, role), (role, named)


def test_a_role_paused_here_is_started_by_no_agent_whatever_names_it(asks):
    policy = _policy(paused_roles=("ux-critic",))
    entry = CommunityAgent.model_construct(kind="agent", member=None, role=None)
    main, manager = Asker(kind="run", run_id=ASKING, role="main"), Asker(kind="run", run_id=MANAGER_RUN, role="production-manager")
    for asker in (main, manager):
        assert "is paused" in asks("ux-critic", [], policy=policy, asker=asker)
        assert "is paused" in Spawn.entry_refusal(asker, "role:ux-critic", entry, True)
    assert Spawn.entry_refusal(Asker(kind="person"), "role:ux-critic", entry, True) is None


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


@pytest.mark.parametrize(("projects", "but", "roles"), [
    ([_team(finance_director=None, marketing_director=None, tester=None)], ("marketing-director",), ["finance-director"]),
    ([_team(tester=None)], (), ["production-manager", "marketing-director", "finance-director", "librarian", "desk-lead"]),
    ([], ("finance-director",), ["production-manager", "marketing-director", "librarian", "desk-lead"]),
], ids=["those drawn in the project", "none drawn: the company's", "no team read"])
def test_what_each_director_answers_for_is_its_own_first_sentence(projects, but, roles):
    """The main agent, 2026-12-29: « never a list written by hand ». One `head` may not start (the legal director here) is not offered."""
    lines = direction.subjects(_policy(), "main", [ProjectTeam.model_validate(each) for each in projects], but=but).splitlines()
    assert [line.split(":")[0] for line in lines] == [f"- {role}" for role in roles]
    said = {"finance-director": "MONEY is the ask, e.g. an invoice (v1.2)", "marketing-director": "a page is SHOWN outside"}
    assert all(line == f"- {role}: {said.get(role, f'Does the {role} work')}" for role, line in zip(roles, lines, strict=True))
