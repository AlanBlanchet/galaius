"""An agent acts only as its own run (2026-10-21: an agent sent as the person after clearing its run variables, from a
unit `systemd-run` started, then from one it named like galaius's own): the run a process acts as is read from the run
scopes of the process and its ancestors, never from its environment or a unit's name."""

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
                Spawn.asked(task="review it", cwd=".", agent="code-reviewer")
            return
        assert messaging.sender_id() == sender
        if sender == RUN:
            assert asking.environment["GALAIUS_PARENT_RUN_ID"] == RUN
            assert Spawn.asked(task="review it", cwd=".", agent="code-reviewer").parent_run_id == RUN   # never outside its tree


OWN = str(uuid.UUID(int=12 << 96))
OWN_SCOPE = f"galaius-run-{OWN}-0badc0de.scope"
FORGED = f"galaius-run-{RUN}-f0f0f0f0.scope"


EARLIER = f"galaius-run-{RUN}-0ea71e55.scope"


@pytest.mark.parametrize(("units", "live", "acts_as"), [
    ([SCOPE], {SCOPE: "a"}, RUN),
    ([EARLIER], {SCOPE: "a", EARLIER: "e"}, RUN),
    ([FORGED, OWN_SCOPE], {SCOPE: "a", FORGED: "f", OWN_SCOPE: "o"}, OWN),
    ([SCOPE, OWN_SCOPE], {SCOPE: "b", OWN_SCOPE: "o"}, OWN),
    ([FORGED], {SCOPE: "a", FORGED: "f"}, None),
    ([SCOPE], {}, None),
    (["run-u77.scope", FORGED], {SCOPE: "a", FORGED: "f"}, None),
], ids=["the scope the run was started in", "an earlier turn's scope still alive", "a scope named for a live run by another run's process",
        "a finished turn's scope name started again", "a scope named for a live run, its starter gone", "the user manager does not answer",
        "a scope of any name below a forged one"])
def test_a_scope_named_for_a_run_counts_only_when_that_run_was_started_in_it(monkeypatch, units, live, acts_as):
    """2026-12-22: a process in `systemd-run --user --scope --unit=galaius-run-<a live run's id>-<nonce>.scope` was read as
    that run and started what its role starts; then a scope nobody could vouch for was passed over and its process read as
    the person. `units`: the unit of the asking process, then of each ancestor; `live`: the InvocationID the user manager
    gives each unit now. The run named starts any agent, the asking one its own role's, no run's scope nothing."""
    chain = {ASKING + depth: unit for depth, unit in enumerate(units)}
    runs = {RUN: SimpleNamespace(agent=None, community=None, agent_ref=None), OWN: SimpleNamespace(agent="critic", community=None, agent_ref=None)}
    monkeypatch.setattr(processes, "process_unit", chain.get)
    monkeypatch.setattr(processes, "process_ancestry", lambda pid: tuple((other, None) for other in chain if other > pid))
    monkeypatch.setattr(processes, "scope_invocation", live.get)
    monkeypatch.setattr(processes, "_cgroup_inode", lambda pid: None)
    monkeypatch.setattr(processes.RunScope, "_started_in", {RUN: frozenset({"e", "a"}), OWN: frozenset({"o"})}.get)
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
        assert asking.unowned() == (acts_as is None)
    assert (free, refused is None) == (acts_as == RUN, acts_as == RUN)
    assert acts_as == RUN or ("your role (critic)" if acts_as == OWN else "systemd-run") in refused


@pytest.mark.parametrize(("environment", "asks_as"), [({"GALAIUS_RUN_ID": OWN, "GALAIUS_PARENT_RUN_ID": OWN}, (OWN, "critic")), ({}, (None, None))],
                         ids=["its variable names a recorded run", "no variable"])
def test_a_process_outside_every_run_asks_a_start_as_the_recorded_run_its_variable_names(monkeypatch, environment, asks_as):
    """A process its run let go of (in no run's scope or tree) stays held to what that run starts, never read as the person:
    who asks a start is read once (`Asker.asking`), for what it may start (`Spawn.reach`) and for its relation alike."""
    monkeypatch.setattr(messaging, "process_ancestry", lambda pid: ())
    monkeypatch.setattr(reg, "get_run", {OWN: SimpleNamespace(agent="critic", community=None, agent_ref=None)}.get)
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agent_tools={"critic": ["Read"]}))
    with Caller(environment=environment, cwd=".", pid=ASKING).bound():
        asker = messaging.Asker.asking()
        free, refused = Spawn.reach(asker, None, None, agent="backend-engineer")
        spawn = Spawn.asked(task="build it", cwd=".", agent="backend-engineer", asker=asker)
    assert (asker.run_id, asker.role) == asks_as == (spawn.asker.run_id, spawn.asker.role)
    assert (free, refused is None) == (asks_as[0] is None,) * 2 and (free or "your role (critic)" in refused)


@pytest.mark.parametrize("changed", [{"XDG_RUNTIME_DIR": "/nonexistent"}, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent"}, {"PATH": "{stub}"}],
                         ids=["another runtime folder", "another bus address", "a program named systemctl first on PATH"])
def test_the_user_manager_is_asked_at_its_own_address_whatever_the_caller_s_variables_say(monkeypatch, tmp_path, changed):
    """2026-12-22: `XDG_RUNTIME_DIR=/nonexistent` left a run's scope unverified, and a `systemctl` first on PATH would have
    answered for the manager."""
    if sys.platform != "linux":
        pytest.skip("units are a Linux user manager's")
    stub = tmp_path / "systemctl"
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
