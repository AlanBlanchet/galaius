"""Every agent galaius starts shares one capped slice, so a swarm cannot take the desktop down, and
sits in its own capped scope, so one run's memory cannot end another."""

import os
import shutil
import subprocess
import sys

import pytest
from pydantic import ValidationError

from galaius.agents.limits import ceiling as ceiling_module
from galaius.agents.limits.ceiling import SLICE, Ceiling, contained, end_run_scope
from galaius.config.settings import Config

CEILING = Ceiling(memory_max_percent=45, run_memory_max_percent=20, oomd_pressure_percent=80, cpu_percent=75, cpu_weight=20)


def test_the_slice_has_a_hard_cap_and_no_throttle_below_it():
    """A throttle below the cap stalls every agent long before memory is short; oomd then kills a run."""
    assert CEILING.properties(cores=12) == {
        "MemoryHigh": "infinity",
        "MemoryMax": "45%",
        "MemorySwapMax": "0",
        "CPUQuota": "900%",
        "CPUWeight": "20",
        "ManagedOOMMemoryPressure": "kill",
        "ManagedOOMMemoryPressureLimit": "80%",
    }


def test_a_pc_naming_a_soft_limit_slows_its_agents_before_the_persons_apps():
    """The person's browser stalled (memory full avg60 far up) with the agents under their cap, a container
    stack outside them holding the compressed swap."""
    assert CEILING.model_copy(update={"memory_high_percent": 30}).properties(cores=12)["MemoryHigh"] == "30%"
    with pytest.raises(ValidationError):
        Ceiling(memory_max_percent=40, memory_high_percent=45, run_memory_max_percent=20, oomd_pressure_percent=80,
                cpu_percent=75, cpu_weight=20)


def test_one_run_cannot_exceed_all_agents_together():
    with pytest.raises(ValidationError):
        Ceiling(memory_max_percent=45, run_memory_max_percent=50, oomd_pressure_percent=80, cpu_percent=75, cpu_weight=20)


@pytest.mark.parametrize(("run_id", "adjust", "launched"), [
    ("r1", 500, ["/usr/bin/choom", "-n", "500", "--", "claude"]),
    ("r1", 0, ["claude"]),        # off: the launcher's own score
    # A scope naming no run starts at the agents' score too, whatever started it: one started by a shared process (score 100)
    # kept that score for an agent's work. A process every run depends on takes its own (`Ceiling.keep_shared`).
    (None, 500, ["/usr/bin/choom", "-n", "500", "--", "claude"]),
])
def test_a_run_goes_before_the_desktop_when_the_pc_is_out_of_memory(monkeypatch, run_id, adjust, launched):
    monkeypatch.setattr(ceiling_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ceiling_module.sys, "platform", "linux")
    monkeypatch.setattr(ceiling_module, "_prepare_slice", lambda systemctl, ceiling: None)
    argv = contained(["claude"], CEILING.model_copy(update={"oom_score_adjust": adjust}), run_id=run_id)
    assert argv[argv.index("--") + 1:] == launched


@pytest.mark.parametrize(("own", "shared", "switched_on", "kept"), [
    (500, 100, True, 100),    # 2026-12-21 15:47: started by an agent's relay, the biggest process at the agents' score: killed first
    (200, 100, True, 100),    # started by the editor or the PC's link
    (100, 100, True, 100),    # already there
    (0, 100, True, 0),        # never raised: a score under the shared one stays
    (500, 0, True, 500),      # 0: the score it was started with
    (500, 100, False, 500),   # the ceiling switched off: nothing of it applies
    (None, 100, True, None),  # its score cannot be read or set (no /proc, a refusal): it goes on as it was
])
def test_a_process_every_run_depends_on_is_never_the_one_memory_ends(monkeypatch, tmp_path, own, shared, switched_on, kept):
    """« why vscode extension didn't always work right » (2026-12-21): the agents' memory full, the kernel ended the PC's
    shared tool server before any agent's own process, and every editor and agent lost its tools."""
    score = tmp_path / "oom_score_adj"
    score.mkdir() if own is None else score.write_text(f"{own}\n")
    monkeypatch.setattr(Ceiling, "OOM_SCORE", score)
    monkeypatch.setattr(ceiling_module, "settled_config", lambda: Config(agent_shared_oom_score_adjust=shared, agent_ceiling=switched_on))
    Ceiling.keep_shared()
    assert (None if own is None else int(score.read_text())) == kept


@pytest.mark.parametrize(("run_id", "shared", "preference"), [
    ("r1", False, "avoid"),    # a run: passed over while anything else in the slice can go
    (None, False, "avoid"),    # a waiter, an agent's app server
    (None, True, "omit"),      # the shared tool server, the dispatcher: never ended by systemd-oomd
])
def test_systemd_oomd_never_ends_the_scope_of_a_process_every_run_depends_on(monkeypatch, run_id, shared, preference):
    """Named when the scope is created: changed later, systemd keeps the mark oomd reads as it was (read live 2026-12-22)."""
    monkeypatch.setattr(ceiling_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ceiling_module.sys, "platform", "linux")
    monkeypatch.setattr(ceiling_module, "_prepare_slice", lambda systemctl, ceiling: None)
    argv = contained(["server"], CEILING, run_id=run_id, shared=shared)
    assert [part for part in argv if part.startswith("--property=ManagedOOMPreference=")] == [f"--property=ManagedOOMPreference={preference}"]


@pytest.mark.parametrize("missing", ["systemd-run", "systemctl"])
def test_without_user_systemd_the_agent_runs_unchanged(monkeypatch, missing):
    real = shutil.which
    monkeypatch.setattr(ceiling_module.shutil, "which", lambda name: None if name == missing else real(name))
    assert contained(["claude", "-p", "x"], CEILING) == ["claude", "-p", "x"]


@pytest.mark.parametrize("failure, scoped", [
    pytest.param(subprocess.TimeoutExpired("systemctl", 5), True, id="slow_manager_still_scopes"),
    pytest.param(subprocess.CalledProcessError(1, "systemctl"), False, id="no_manager_runs_uncapped"),
])
def test_a_slice_that_cannot_be_prepared(monkeypatch, failure, scoped):
    """Slow: the run still gets its own scope (unscoped, it would die with its launcher's). No
    reachable user manager: systemd-run would fail too, so the run starts uncapped."""
    monkeypatch.setattr(ceiling_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(ceiling_module.sys, "platform", "linux")

    def _refuse(*args, **kwargs):
        raise failure

    monkeypatch.setattr(ceiling_module.subprocess, "run", _refuse)
    argv = contained(["claude"], CEILING)
    if scoped:
        assert argv[:3] == ["/usr/bin/systemd-run", "--user", "--scope"] and argv[-2:] == ["--", "claude"]
        assert "--property=OOMPolicy=continue" in argv and "--property=MemoryMax=20%" in argv
    else:
        assert argv == ["claude"]


@pytest.mark.parametrize("unit, stopped", [
    pytest.param("galaius-run-run-1-0a1b2c3d.scope", True, id="own_scope"),
    pytest.param("galaius-run-parent-9-0a1b2c3d.scope", False, id="launchers_scope"),
    pytest.param("galaius-run-run-10-0a1b2c3d.scope", False, id="longer_id_sharing_a_prefix"),
    pytest.param("app-com.microsoft.VSCode-1.scope", False, id="editor_scope"),
    pytest.param(None, False, id="no_unit"),
])
def test_an_ended_run_stops_only_its_own_scope(monkeypatch, unit, stopped):
    """What the agent left running is ended; the editor or a parent run holding it never is."""
    monkeypatch.setattr(ceiling_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls: list[list[str]] = []
    monkeypatch.setattr(ceiling_module.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    assert end_run_scope(unit, "run-1") is stopped
    assert calls == ([["/usr/bin/systemctl", "--user", "stop", unit]] if stopped else [])


def _user_manager() -> bool:
    if not sys.platform.startswith("linux") or shutil.which("systemd-run") is None:
        return False
    probe = subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True, text=True)
    return probe.stdout.strip() in {"running", "degraded"}


@pytest.mark.skipif(not _user_manager(), reason="needs a systemd user manager")
def test_a_contained_agent_keeps_its_pid_and_lands_in_its_own_capped_scope(monkeypatch):
    """Its pid is the one recorded, and the PC short of memory loses it before a browser tab (`run_launcher`). The
    slice's limits stay this PC's own: a test's numbers applied there cut every agent running here (55 -> 45 %,
    2026-11-09)."""
    monkeypatch.setattr(ceiling_module, "_prepare_slice", lambda systemctl, ceiling: None)
    probe = "import os; print(os.getpid()); print(open('/proc/self/oom_score_adj').read().strip()); print(open('/proc/self/cgroup').read())"
    process = subprocess.Popen(
        contained([sys.executable, "-c", probe], CEILING.model_copy(update={"oom_score_adjust": 500}), run_id="probe-1"),
        stdout=subprocess.PIPE, text=True,
    )
    out, _ = process.communicate(timeout=30)
    pid, adjust, cgroup = out.split("\n", 2)
    assert int(pid) == process.pid
    assert int(adjust) == 500 or shutil.which("choom") is None
    assert f"/{SLICE}/galaius-run-probe-1-" in cgroup


@pytest.mark.asyncio
async def test_every_launched_agent_goes_through_the_ceiling(tmp_path, monkeypatch):
    """The one thing that must never regress: a spawn path that bypasses the slice."""
    import asyncio

    from galaius.agents import run as run_module
    from tests.support.agents import install_provider, use_policy
    from tests.support.agents import StreamProvider

    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    install_provider(monkeypatch, StreamProvider())
    wrapped: list[list[str]] = []
    monkeypatch.setattr(run_module, "contained", lambda argv, **named: wrapped.append(list(argv)) or list(argv))
    run = await run_module.run_agent(StreamProvider(), "t", agent="tester", name="w", cwd=str(tmp_path))
    await asyncio.wait_for(run.wait(), timeout=30)

    assert wrapped and wrapped[0][0] == sys.executable


@pytest.mark.parametrize(("probe_registry", "limits_set"), [(None, True), ("/tmp/probe-agents", False)])
def test_a_probe_registry_never_rewrites_the_persons_slice_limits(monkeypatch, probe_registry, limits_set):
    """A test PC's launch applied its own defaults over the limits the person had set
    while their agents ran. A process in a probe registry starts the slice and sets none of its limits."""
    pwd = pytest.importorskip("pwd")   # Unix password database; Windows has none

    calls = []
    monkeypatch.setattr(ceiling_module.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)   # the person's own home: only the registry decides
    if probe_registry is None:
        monkeypatch.delenv("GALAIUS_AGENTS_DIR", raising=False)
    else:
        monkeypatch.setenv("GALAIUS_AGENTS_DIR", probe_registry)

    ceiling_module._prepare_slice("/usr/bin/systemctl", CEILING)

    assert any("start" in call for call in calls)
    assert any("set-property" in call for call in calls) is limits_set


def test_a_launch_settles_its_ceiling_on_the_persons_config_file_over_an_inherited_variable(monkeypatch, tmp_path):
    """2026-12-08 00:53: the message dispatcher (no GALAIUS_AGENT_* in its environment, config.env never applied) resumed a
    turn and re-applied the product defaults (45 % memory, 75 % CPU) to the shared slice over the PC's 40 % / 50 %."""
    from galaius.config.user import UserConfig

    settings = tmp_path / "config.env"
    settings.write_text("GALAIUS_AGENT_MEMORY_MAX_PERCENT=40\nGALAIUS_AGENT_CPU_PERCENT=50\n")
    monkeypatch.setattr(UserConfig, "PATH", settings)
    monkeypatch.setattr(UserConfig, "server", classmethod(lambda cls: None))
    for name in ("GALAIUS_AGENT_MEMORY_MAX_PERCENT", "GALAIUS_AGENT_CPU_PERCENT"):
        monkeypatch.delenv(name, raising=False)
    settled = Ceiling.from_config(ceiling_module.settled_config())
    assert (settled.memory_max_percent, settled.cpu_percent) == (40, 50)
    # « I want it to run efficiently, to go fast »: the share raised in the file came back down at each launch, every
    # process at work still carrying the value it had been started with.
    monkeypatch.setenv("GALAIUS_AGENT_CPU_PERCENT", "33")
    monkeypatch.setenv("GALAIUS_AGENT_CPU_WEIGHT", "44")          # a limit the file does not name is the environment's
    settled = Ceiling.from_config(ceiling_module.settled_config())
    assert (settled.memory_max_percent, settled.cpu_percent, settled.cpu_weight) == (40, 50, 44)
    settings.write_text("GALAIUS_AGENT_CPU_PERCENT=a lot\n")       # a hand edit never stops a launch
    assert ceiling_module.settled_config().agent_cpu_percent == 33


@pytest.mark.parametrize(("home_is_own", "limits_set"), [(True, True), (False, False)])
def test_a_process_whose_home_is_not_its_users_never_rewrites_the_slice_limits(monkeypatch, tmp_path, home_is_own, limits_set):
    """A test's server with HOME in a temporary folder reads none of the person's settings: it starts the slice, sets none of its limits."""
    pwd = pytest.importorskip("pwd")   # Unix password database; Windows has none

    calls = []
    monkeypatch.setattr(ceiling_module.subprocess, "run", lambda argv, **kwargs: calls.append(argv))
    monkeypatch.delenv("GALAIUS_AGENTS_DIR", raising=False)
    monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir if home_is_own else str(tmp_path))

    ceiling_module._prepare_slice("/usr/bin/systemctl", CEILING)

    assert any("start" in call for call in calls)
    assert any("set-property" in call for call in calls) is limits_set
