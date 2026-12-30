"""An agent acts only as its own run (2026-10-21: an agent sent as the person after clearing its run variables, from a
unit `systemd-run` started, then from one it named like galaius's own): the run a process acts as is read from the run
scopes of the process and its ancestors, never from its environment or a unit's name."""

import inspect
import subprocess
import sys
import uuid
from types import SimpleNamespace

import pytest

from galaius.account import caller as caller_module
from galaius.host import processes
from galaius.agents import messaging
from galaius.agents import registry as reg
from galaius.agents import spawn_line
from galaius.agents.policy import Policy
from galaius.agents.spawn_line import Spawn
from galaius.account.caller import Caller
from galaius.agents import outlive
from galaius.agents.limits.ceiling import is_run_scope
from galaius.cli.commands.agents.runs import agents_require_role
from tests.support import register_run

RUN = str(uuid.UUID(int=11 << 96))
SCOPE = f"galaius-run-{RUN}-0badc0de.scope"
ASKING = 4242


@pytest.mark.parametrize(("units", "transient", "environment", "sender"), [
    ([SCOPE], (), {}, RUN),                                                                      # `env -u`, `setsid`
    ([SCOPE], (), {"GALAIUS_RUN_ID": str(uuid.uuid4()), "GALAIUS_PARENT_RUN_ID": ""}, RUN),     # another run named
    (["galaius-task-mine.scope", "user@1000.service", SCOPE], (), {}, RUN),                     # `systemd-run --scope --unit=…`
    (["galaius-task-mine.service"], ("galaius-task-mine.service",), {}, None),                  # `systemd-run --unit=galaius-task-…`
    (["run-u3869.service"], ("run-u3869.service",), {}, None),                                  # `systemd-run --user …`
    (["app-gnome-code-922586.scope", "gnome-shell.service"], (), {}, reg.PERSON_SENDER),                 # his editor (a scope)
    (["galaius-machine.service"], (), {}, reg.PERSON_SENDER),                                    # the app's own service
])
def test_a_process_acts_as_the_run_whose_scope_holds_it_or_an_ancestor(monkeypatch, units, transient, environment, sender):
    """`units`: the unit of the asking process, then of each ancestor; `transient`: the units no unit file defines."""
    chain = {ASKING + depth: unit for depth, unit in enumerate(units)}
    monkeypatch.setattr(processes, "process_unit", chain.get)
    monkeypatch.setattr(processes, "process_ancestry", lambda pid: tuple((other, None) for other in chain if other > pid))
    monkeypatch.setattr(caller_module, "process_unit", chain.get)
    monkeypatch.setattr(caller_module, "run_of_process", processes.run_of_process)
    monkeypatch.setattr(caller_module, "transient_service", lambda unit: unit in transient and unit.endswith(".service"))
    with Caller(environment=environment, cwd=".", pid=ASKING).bound() as asking:
        if sender is None:
            assert asking.unowned() and messaging.send_refusal(RUN) == messaging.UNOWNED
            with pytest.raises(ValueError, match="systemd-run"):
                messaging.sender_id()
            with pytest.raises(ValueError, match="systemd-run"):
                Spawn.asked(task="review it", cwd=".", agent="code-reviewer", title="Title")
            return
        assert messaging.sender_id() == sender
        if sender == RUN:
            assert asking.environment["GALAIUS_PARENT_RUN_ID"] == RUN
            assert Spawn.asked(task="review it", cwd=".", agent="code-reviewer", title="Title").parent_run_id == RUN   # never outside its tree


OWN = str(uuid.UUID(int=12 << 96))
OWN_SCOPE = f"galaius-run-{OWN}-0badc0de.scope"
FORGED = f"galaius-run-{RUN}-f0f0f0f0.scope"


EARLIER = f"galaius-run-{RUN}-0ea71e55.scope"


#: When the stand-in processes of a row started, and a process of run RUN's that is not above the asking one.
STARTED, ELSEWHERE = 7, 999


@pytest.mark.parametrize(("units", "live", "recorded", "acts_as", "said"), [
    ([SCOPE], {SCOPE: "a"}, None, RUN, None),
    ([EARLIER], {SCOPE: "a", EARLIER: "e"}, None, RUN, None),
    ([FORGED, OWN_SCOPE], {SCOPE: "a", FORGED: "f", OWN_SCOPE: "o"}, ELSEWHERE, OWN, "your role (critic)"),
    ([SCOPE, OWN_SCOPE], {SCOPE: "b", OWN_SCOPE: "o"}, None, OWN, "your role (critic)"),
    ([FORGED], {SCOPE: "a", FORGED: "f"}, ELSEWHERE, None, "systemd-run"),
    ([SCOPE, SCOPE], {}, ASKING + 1, RUN, None),
    ([SCOPE], {}, ELSEWHERE, None, "did not vouch"),
    ([SCOPE], {}, None, None, "did not vouch"),
    (["run-u77.scope", FORGED], {SCOPE: "a", FORGED: "f"}, None, None, "systemd-run"),
], ids=["the scope the run was started in", "an earlier turn's scope still alive", "a scope named for a live run by another run's process",
        "a finished turn's scope name started again", "a scope named for a live run, its starter gone",
        "the user manager silent, the process below the run's recorded one", "the user manager silent, the run's process elsewhere",
        "the user manager silent, the run's process gone", "a scope of any name below a forged one"])
def test_a_scope_named_for_a_run_counts_only_when_that_run_was_started_in_it(monkeypatch, units, live, recorded, acts_as, said):
    """2026-12-22: a process in `systemd-run --user --scope --unit=galaius-run-<a live run's id>-<nonce>.scope` was read as
    that run and started what its role starts; then a scope nobody could vouch for was passed over and its process read as
    the person; then a real run whose user manager was slow was refused with the sentence written for a `systemd-run`
    unit. `units`: the unit of the asking process, then of each ancestor; `live`: the InvocationID the user manager gives
    each unit now (none: it does not answer); `recorded`: the pid of run RUN's recorded process. The run named starts any
    agent, the asking one its own role's, no run's scope nothing, and is told why (`said`)."""
    chain = {ASKING + depth: unit for depth, unit in enumerate(units)}
    runs = {RUN: SimpleNamespace(run_id=RUN, agent=None, community=None, agent_ref=None),
            OWN: SimpleNamespace(run_id=OWN, agent="critic", community=None, agent_ref=None)}
    starts = {RUN: processes.RunStarts(invocations=frozenset({"e", "a"}), processes=frozenset() if recorded is None else {(recorded, STARTED)}),
              OWN: processes.RunStarts(invocations=frozenset({"o"}))}
    monkeypatch.setattr(processes, "process_unit", chain.get)
    monkeypatch.setattr(processes, "process_started", lambda pid: STARTED)
    monkeypatch.setattr(processes, "process_ancestry", lambda pid: tuple((other, STARTED) for other in chain if other > pid))
    monkeypatch.setattr(processes, "scope_invocation", live.get)
    monkeypatch.setattr(processes, "_cgroup_inode", lambda pid: None)
    monkeypatch.setattr(processes.RunScope, "_started_in", starts.get)
    monkeypatch.setattr(processes.RunScope, "_learn", lambda run: None)
    monkeypatch.setattr(processes.RunScope, "_unmade", {})
    monkeypatch.setattr(caller_module, "process_unit", chain.get)
    monkeypatch.setattr(caller_module, "run_of_process", processes.run_of_process)
    monkeypatch.setattr(caller_module, "transient_service", lambda unit: False)
    monkeypatch.setattr(reg, "get_run", runs.get)
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"]}))
    assert processes.run_of_process(ASKING) == acts_as
    with Caller(environment={"GALAIUS_RUN_ID": RUN} if acts_as is None else {}, cwd=".", pid=ASKING).bound() as asking:
        try:
            free, refused = Spawn.reach(messaging.Asker.asking(), None, None, agent="backend-engineer")
        except ValueError as no_one:
            free, refused = False, str(no_one)
        assert asking.unowned() == (acts_as is None) and asking.unvouched() == (said == "did not vouch")
    assert (free, refused is None) == (acts_as == RUN, acts_as == RUN)
    assert said is None or (said in refused and (said == "systemd-run") == ("systemd-run" in refused))


class Processes:
    """Stand-in processes for a test of who a process acts as: the unit each lives in (and which start of that unit: its
    cgroup), when it started, its ancestors, and the InvocationID the user manager gives each unit, read by every module
    that asks."""

    def __init__(self, monkeypatch):
        self.unit, self.started, self.above, self.live, self.cgroup = {}, {}, {}, {}, {}
        for module in (processes, reg, caller_module):
            monkeypatch.setattr(module, "process_unit", self.unit.get)
        for module in (processes, reg):
            monkeypatch.setattr(module, "process_started", self.started.get)
        monkeypatch.setattr(processes, "process_ancestry", lambda pid: tuple((each, self.started.get(each)) for each in self.above.get(pid, ())))
        self.asked: list[str] = []                                      # each unit the user manager was asked about
        monkeypatch.setattr(processes, "scope_invocation", lambda unit: self.asked.append(unit) or self.live.get(unit))
        monkeypatch.setattr(processes, "_cgroup_inode", self.cgroup.get)
        for memo, empty in (("_unmade", {}), ("_made", set()), ("_taught", {})):
            monkeypatch.setattr(processes.RunScope, memo, empty)
        monkeypatch.setattr(caller_module, "run_of_process", processes.run_of_process)
        monkeypatch.setattr(caller_module, "transient_service", lambda unit: False)
        monkeypatch.setattr(messaging, "process_ancestry", lambda pid: ())

    def start(self, pid: int, unit: str, *above: int) -> int:
        self.unit[pid], self.started[pid], self.above[pid], self.cgroup[pid] = unit, STARTED, above, pid
        return pid

    def end(self, pid: int) -> None:
        for held in (self.unit, self.started, self.above, self.cgroup):
            held.pop(pid, None)
        for ancestors in list(self.above):
            self.above[ancestors] = tuple(each for each in self.above[ancestors] if each != pid)


def test_a_run_s_process_is_vouched_for_by_its_tree_before_the_user_manager_is_asked_anything(monkeypatch):
    """2026-12-22: with the user manager silent and the turn's scope not on the record yet, one reading of who asks waited
    for the manager 7 times, up to 5 s each, before the process tree answered. The tree answers first; the record is then
    taught its scope with one ask, not one per reading, and holds it once the manager answers."""
    world = Processes(monkeypatch)
    cli = world.start(4000, SCOPE)
    register_run(run_id=RUN, pid=cli, agent="deployer")
    asking = world.start(4100, SCOPE, cli)
    assert (_gate(asking, "deployer"), _gate(asking, "deployer"), world.asked) == (0, 0, [SCOPE]) and not reg.get_run(RUN).scopes
    world.live[SCOPE] = "a"
    monkeypatch.setattr(processes.RunScope, "_taught", {})                   # a later command: the manager answers now
    assert _gate(asking, "deployer") == 0 and [(scope.unit, scope.invocation) for scope in reg.get_run(RUN).scopes] == [(SCOPE, "a")]
    assert (_gate(asking, "deployer"), world.asked) == (0, [SCOPE, SCOPE])   # held: nothing more is asked


class Became(Exception):
    """The program a stand-in launcher process became."""


def _launcher(monkeypatch, pid: int) -> None:
    """`galaius.agents.outlive` asked from process `pid`: what it would become is raised (`Became`), never started."""
    def become(program, argv):
        raise Became(argv)
    monkeypatch.setattr(outlive.os, "getpid", lambda: pid)
    monkeypatch.setattr(outlive, "system_program", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(outlive.shutil, "which", lambda program: f"/usr/bin/{program}")
    monkeypatch.setattr(outlive.os, "execv", become)


def _gate(pid: int, role: str, environment: dict | None = None) -> int:
    """The exit of `galaius agents require-role ROLE` asked from process `pid`."""
    with Caller(environment=environment or {}, cwd=".", pid=pid).bound():
        try:
            agents_require_role(role)
        except SystemExit as refused:
            return refused.code
    return 0


def test_a_job_a_run_starts_to_outlive_its_turn_acts_as_that_run_and_a_scope_named_like_it_by_anyone_else_as_no_one(monkeypatch, capsys):
    """2026-12-22: the deploy queue starts its pass in one more scope named for the deployer's run, so the pass lives on
    after the turn; the record held no trace of that scope, the pass read as no one, and `require-role deployer` refused
    the deployer's own pass. The launcher (`galaius.agents.outlive`) announces the scope on the record of the run its
    process is verified as, then moves into it: what runs there acts as the run once its turn is gone; the same name
    started by anyone else, and the launcher asked from outside the run, give nothing."""
    world = Processes(monkeypatch)
    cli = world.start(4000, SCOPE)
    other_cli = world.start(4050, OWN_SCOPE)
    world.live.update({SCOPE: "a", OWN_SCOPE: "o"})
    register_run(run_id=RUN, pid=cli, agent="deployer")
    register_run(run_id=OWN, pid=other_cli, agent="backend-engineer")
    job = world.start(4100, SCOPE, cli)
    assert Caller.scope_run(job) == RUN

    _launcher(monkeypatch, job)
    with pytest.raises(Became) as became:
        outlive.main_for(["--slice=app.slice", "--property=MemoryMax=4G", "--", "deploy", "pass"])
    argv = became.value.args[0]
    unit = next(word.partition("=")[2] for word in argv if word.startswith("--unit="))
    assert is_run_scope(unit, RUN) and unit != SCOPE and {"--scope", "--slice=app.slice", "--property=MemoryMax=4G"} <= set(argv)
    landing = argv[argv.index("--") + 1:]
    assert landing[-7:] == ["-m", "galaius.agents.outlive", outlive.Outlive.LANDING, RUN, "--", "deploy", "pass"]

    squatter = world.start(4400, unit)                                       # the announced name, started by someone else first
    world.live[unit] = "x"
    assert Caller.scope_run(squatter) is None and _gate(squatter, "deployer") == 3
    world.end(squatter)

    world.unit[job], world.cgroup[job], world.live[unit] = unit, -job, "j"   # systemd-run moved the launcher into its scope
    with pytest.raises(Became) as became:
        outlive.main_for(landing[landing.index(outlive.Outlive.LANDING):])
    assert became.value.args[0] == ["deploy", "pass"]

    world.end(cli)                                                           # the turn ends: its scope and its process are gone
    world.live.pop(SCOPE)
    step = world.start(4200, unit, job)
    world.cgroup[step] = world.cgroup[job]
    assert Caller.scope_run(step) == RUN
    assert (_gate(step, "deployer"), _gate(step, "backend-engineer")) == (0, 3)
    assert _gate(step, "deployer", {"GALAIUS_RUN_ID": OWN, "GALAIUS_PARENT_RUN_ID": OWN}) == 0     # its scope, never its variables
    silent = dict(world.live)
    world.live.clear()                                                       # the user manager under load answers nothing
    processes.RunScope._made.clear()                                         # each command is a new process: nothing remembered
    assert Caller.scope_run(step) == RUN and _gate(step, "deployer") == 0    # below the job's own process: the kernel says so
    left_in_it = world.start(4210, unit)                                     # in the job's scope, the job's tree left
    assert Caller.scope_run(left_in_it) is None and _gate(left_in_it, "deployer") == 3 and messaging.UNVOUCHED in capsys.readouterr().err
    world.end(left_in_it)
    world.live.update(silent)
    processes.RunScope._unmade.clear()

    forged = f"galaius-run-{RUN}-f0f0f0f0.scope"
    world.live[forged] = "f"
    below_its_run = world.start(4300, forged, other_cli)
    let_go = world.start(4310, forged)
    capsys.readouterr()
    assert Caller.scope_run(below_its_run) == OWN and _gate(below_its_run, "deployer") == 3
    assert "(backend-engineer) asks" in capsys.readouterr().err
    assert Caller.scope_run(let_go) is None and _gate(let_go, "deployer", {"GALAIUS_RUN_ID": RUN}) == 3
    assert messaging.UNOWNED in capsys.readouterr().err

    _launcher(monkeypatch, below_its_run)                                    # the launcher names the scope after who asks, never after a run named
    with pytest.raises(Became) as became:
        outlive.main_for(["--", "deploy", "pass"])
    assert is_run_scope(next(word.partition("=")[2] for word in became.value.args[0] if word.startswith("--unit=")), OWN)
    held = reg.get_run(RUN).scopes                                           # a process announces for the run it is: none is named to it
    assert not inspect.signature(reg.announce_scope).parameters and is_run_scope(reg.announce_scope(), OWN) and reg.get_run(RUN).scopes == held
    named = f"galaius-run-{RUN}-0a0a0a0a.scope"                              # ... and moved into a scope named for the deployer's run
    world.unit[below_its_run], world.cgroup[below_its_run], world.live[named] = named, -below_its_run, "g"
    assert Caller.scope_run(below_its_run) == OWN and _gate(below_its_run, "deployer") == 3
    _launcher(monkeypatch, world.start(4500, "app-gnome-terminal-1.scope"))
    before = reg._run_starts(RUN)
    with pytest.raises(SystemExit) as refused:
        outlive.main_for(["--", "deploy", "pass"])
    assert refused.value.code == outlive.REFUSED and "REFUSED" in capsys.readouterr().err and reg._run_starts(RUN) == before
    ready = {}
    for there in ("/usr/bin/systemd-run", None):                            # asked first by a script that has another way
        monkeypatch.setattr(outlive, "system_program", lambda program, found=there: found)
        ready[there] = pytest.raises(SystemExit, outlive.main_for, [outlive.Outlive.READY]).value.code
    assert ready == {"/usr/bin/systemd-run": 0, None: 1}


@pytest.mark.parametrize(("environment", "asks_as", "passes"), [
    ({"GALAIUS_RUN_ID": OWN, "GALAIUS_PARENT_RUN_ID": OWN}, (OWN, "critic"), {"critic": 0, "deployer": 3}),
    ({"GALAIUS_RUN_ID": OWN, Caller.THREAD[-1]: "conversation"}, (OWN, "critic"), {"critic": 3, "deployer": 3}),
    ({}, (None, None), {"critic": 0, "deployer": 0}),
], ids=["its variable names a recorded run", "an agent conversation's shell naming a recorded run", "no variable"])
def test_a_process_outside_every_run_asks_as_the_recorded_run_its_variable_names_in_every_gate(monkeypatch, environment, asks_as, passes):
    """A process its run let go of (in no run's scope or tree) stays held to what that run does, never read as the person:
    who asks is read once (`Asker.asking`), for what it may start (`Spawn.reach`), for its relation, and for an act
    reserved to a role (`galaius agents require-role`: the run's role passes, another's does not). The variable never
    makes an agent's own process a run where being it grants an act."""
    monkeypatch.setattr(messaging, "process_ancestry", lambda pid: ())
    monkeypatch.setattr(reg, "get_run", {OWN: SimpleNamespace(agent="critic", community=None, agent_ref=None)}.get)
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"]}))
    with Caller(environment=environment, cwd=".", pid=ASKING).bound():
        asker = messaging.Asker.asking()
        free, refused = Spawn.reach(asker, None, None, agent="backend-engineer")
        spawn = Spawn.asked(task="build it", cwd=".", agent="backend-engineer", asker=asker, title="Title")
    assert (asker.run_id, asker.role) == asks_as == (spawn.asker.run_id, spawn.asker.role)
    assert (free, refused is None) == (asks_as[0] is None,) * 2 and (free or "your role (critic)" in refused)
    assert {role: _gate(ASKING, role, environment) for role in passes} == passes


@pytest.mark.parametrize("changed", [{"XDG_RUNTIME_DIR": "/nonexistent"}, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent"}, {"PATH": "{stub}"}],
                         ids=["another runtime folder", "another bus address", "a program named systemctl first on PATH"])
def test_the_user_manager_is_asked_at_its_own_address_whatever_the_caller_s_variables_say(monkeypatch, tmp_path, changed):
    """2026-12-22: `XDG_RUNTIME_DIR=/nonexistent` left a run's scope unverified, and a `systemctl` first on PATH would have
    answered for the manager."""
    if sys.platform != "linux":
        pytest.skip("units are a Linux user manager's")
    for program in ("systemctl", "systemd-run"):
        stub = tmp_path / program
        stub.write_text("#!/bin/sh\necho forged\n")
        stub.chmod(0o755)
    for name, value in changed.items():
        monkeypatch.setenv(name, value.format(stub=f"{tmp_path}:{processes.os.defpath}"))
    asked = {}

    def run(argv, **options):
        asked.update(argv=argv, env=options["env"])
        return SimpleNamespace(stdout="1f\n")
    monkeypatch.setattr(processes.subprocess, "run", run)
    assert processes.scope_invocation(SCOPE) == "1f"
    runtime = f"/run/user/{processes.os.getuid()}"
    assert not asked["argv"][0].startswith(str(tmp_path)) and asked["argv"][0].rpartition("/")[0] in processes._SYSTEM_PROGRAMS.split(":")
    assert asked["env"] == {"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus", "PATH": processes._SYSTEM_PROGRAMS}
    starter = outlive.Outlive.systemd_run()                                  # the launcher starts its scope through the system's own too
    assert starter is None or starter.rpartition("/")[0] in processes._SYSTEM_PROGRAMS.split(":")


def test_the_dispatcher_acts_as_no_run_though_a_run_started_it(monkeypatch):
    """The PC's dispatcher serves every run: started by a run's `galaius agents send`, that run's process stays its parent
    while it waits (`Caller.serve_none`)."""
    chain = {ASKING: "galaius-task-1a2b3c.scope", ASKING + 1: SCOPE}
    monkeypatch.setattr(processes, "process_unit", chain.get)
    monkeypatch.setattr(processes, "process_ancestry", lambda pid: tuple((other, None) for other in chain if other > pid))
    monkeypatch.setattr(caller_module, "run_of_process", processes.run_of_process)
    Caller.serve_none()
    with Caller(environment={"GALAIUS_RUN_ID": RUN}, cwd=".", pid=ASKING).bound() as dispatcher:
        assert messaging.asking_run() is None and "GALAIUS_RUN_ID" not in dispatcher.environment and not dispatcher.unowned()


def test_a_test_child_process_is_in_no_run_scope():
    """Whatever unit runs the suite (an agent's run scope, a `systemd-run` service), the Python process a test starts is no run
    and not unowned, as on GitHub's runners (`tests/support/child_site`)."""
    probe = "from galaius.account.caller import Caller; caller = Caller.here(); print(caller.unowned(), Caller.scope_run(caller.pid))"
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["False", "None"], done.stderr
