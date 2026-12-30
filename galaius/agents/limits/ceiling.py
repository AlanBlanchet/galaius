"""One capped systemd slice for every agent galaius starts, one capped scope per run inside it.

Agents fan out: each can start MCP servers, browsers, parallel test workers and dev servers, and
several agents run at once. Uncapped, they share the editor's cgroup, so when memory runs out the
OOM killer takes the editor. Inside :data:`SLICE` they share one budget the desktop sits outside
of, and the desktop gets the CPU first.

How a memory shortage ends decides how many runs it costs. The slice has a hard ``MemoryMax``, no
swap (swapped pages escape ``MemoryMax`` and, on compressed-RAM swap, still take the desktop's RAM)
and no ``MemoryHigh`` throttle: a throttle below the cap makes the kernel reclaim the agents' own
pages long before the machine is short, every agent stalls on it, and systemd-oomd reads that stall
as pressure and kills a whole run scope with every child in it. At the cap the kernel instead kills
ONE process. Each run's scope carries its own ``MemoryMax`` (a runaway test suite or browser in one
run is killed inside that run) and ``OOMPolicy=continue`` (losing that process does not stop the
rest of the run; when the agent itself is the one lost, :func:`end_run_scope` ends what it left).
systemd-oomd stays as the last resort for a slice that truly thrashes, and it passes over run
scopes (``ManagedOOMPreference=avoid``) while anything else in the slice — a fixture server, a
build — can be ended instead.

Which process the kernel ends at a cap is the one with the highest score: its memory plus its
``oom_score_adj`` share of the cap. Everything started here starts at the agents' score
(:func:`run_launcher`); a process every run depends on (the shared tool server, the message
dispatcher) then takes a lower one itself (:meth:`Ceiling.keep_shared`) and is started in a scope
systemd-oomd never ends (``contained(shared=True)``), so a full slice costs an agent's own process,
never the one they share.

A PC whose other programs leave the agents less than their cap (a container stack holding the
compressed swap, the person's browser) may name a soft limit under it (``memory_high_percent``):
past it the agents, not the person's apps, are reclaimed and slowed. Off by default, for the stall
described above.

``systemd-run --scope`` registers its own pid in a new scope and then execs the command, so the
pid a caller records, signals and waits on is the agent's own.
"""

from __future__ import annotations

import logging
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from galaius.config.settings import Config
from galaius.host.paths import UserPaths
from galaius.host.processes import RUN_SCOPE_PREFIX

#: How a scope working for no one run is named (`task_scope_name`).
TASK_SCOPE_PREFIX = "galaius-task-"

SLICE = "galaius-agents.slice"
_SYSTEMCTL_TIMEOUT = 5

log = logging.getLogger(__name__)


class Ceiling(BaseModel):
    """The shares of the machine all agents together, and each run alone, may use."""

    model_config = ConfigDict(frozen=True)

    memory_max_percent: int = Field(ge=1, le=100)
    run_memory_max_percent: int = Field(ge=1, le=100)
    #: The agents' soft limit, a share of the PC's RAM (`MemoryHigh`); 0: none.
    memory_high_percent: int = Field(default=0, ge=0, le=100)
    oomd_pressure_percent: int = Field(ge=1, le=100)
    cpu_percent: int = Field(ge=1, le=100)
    cpu_weight: int = Field(ge=1, le=10000)
    #: Each run's processes' `oom_score_adj` (0: the launcher's own), so a PC out of memory as a whole loses an agent's
    #: test server or build before the person's browser or editor (`run_launcher`).
    oom_score_adjust: int = Field(default=0, ge=0, le=1000)
    #: The `oom_score_adj` a process every run depends on takes for itself (0: the one it was started with; `keep_shared`).
    shared_oom_score_adjust: int = Field(default=0, ge=0, le=1000)
    #: Where a process reads and sets its own `oom_score_adj`.
    OOM_SCORE: ClassVar[Path] = Path("/proc/self/oom_score_adj")

    @model_validator(mode="after")
    def _run_fits_in_slice(self) -> "Ceiling":
        if self.run_memory_max_percent > self.memory_max_percent:
            raise ValueError("one run's memory cap must not exceed all agents' cap")
        if self.memory_high_percent > self.memory_max_percent:
            raise ValueError("the agents' soft memory limit must not exceed their cap")
        return self

    @classmethod
    def from_config(cls, config: Config) -> "Ceiling":
        return cls(
            memory_max_percent=config.agent_memory_max_percent,
            run_memory_max_percent=config.agent_run_memory_max_percent,
            memory_high_percent=config.agent_memory_high_percent,
            oomd_pressure_percent=config.agent_oomd_pressure_percent,
            cpu_percent=config.agent_cpu_percent,
            cpu_weight=config.agent_cpu_weight,
            oom_score_adjust=config.agent_oom_score_adjust,
            shared_oom_score_adjust=config.agent_shared_oom_score_adjust,
        )

    @classmethod
    def keep_shared(cls) -> None:
        """This process is one every run of the PC depends on (the shared tool server, the message dispatcher): from now
        on memory running out ends an agent's own process, never it. At the agents' cap the kernel ends the process with
        the highest score, and at the agents' own score the biggest of them was the tool server: every editor and agent
        lost its tools (2026-12-21 15:47). It takes the shared score (`shared_oom_score_adjust`; never a higher one than it
        has); its launch says the other half, systemd-oomd leaving its scope alone (`contained(shared=True)`). What it
        starts inherits the score: a run or a scope started through :func:`contained` goes back to the agents'. Nothing
        where the ceiling is off; a score that cannot be read or set (no `/proc`, a refusal) stays."""
        if (score := cls.shared_score()) is None:
            return
        try:
            if int(cls.OOM_SCORE.read_text()) > score:
                cls.OOM_SCORE.write_text(str(score))
        except (OSError, ValueError) as error:
            log.warning("this process keeps the memory score it was started with (%s)", error)

    @classmethod
    def shared_score(cls) -> int | None:
        """The score such a process takes; None where it keeps its own."""
        config = settled_config()
        return (cls.from_config(config).shared_oom_score_adjust or None) if config.agent_ceiling else None

    def properties(self, cores: int) -> dict[str, str]:
        """systemd resource-control properties for :data:`SLICE`. ``MemoryHigh`` is always named, so no
        soft limit clears what an earlier ceiling set on this boot."""
        return {
            "MemoryHigh": f"{self.memory_high_percent}%" if self.memory_high_percent else "infinity",
            "MemoryMax": f"{self.memory_max_percent}%",
            "MemorySwapMax": "0",
            "CPUQuota": f"{max(1, cores) * self.cpu_percent}%",
            "CPUWeight": str(self.cpu_weight),
            "ManagedOOMMemoryPressure": "kill",
            "ManagedOOMMemoryPressureLimit": f"{self.oomd_pressure_percent}%",
        }

    def run_properties(self, shared: bool = False) -> dict[str, str]:
        """systemd properties for one run's own scope; `shared`: for the scope of a process every run depends on, which
        systemd-oomd never ends (`omit`), where a run's is only passed over while something else can go (`avoid`). Named
        at the scope's creation: systemd leaves the mark oomd reads as it was when the property changes later."""
        return {
            "MemoryMax": f"{self.run_memory_max_percent}%",
            "OOMPolicy": "continue",
            "ManagedOOMPreference": "omit" if shared else "avoid",
        }


def contained(argv: Sequence[str], ceiling: Ceiling | None = None, *, run_id: str | None = None, shared: bool = False) -> list[str]:
    """``argv`` run in its own capped scope inside the agent slice, or unchanged where no user
    systemd exists or ``GALAIUS_AGENT_CEILING`` is off. An explicit ``ceiling`` always applies.
    A ``run_id`` names the scope after the run (:func:`run_scope_name`), so :func:`end_run_scope`
    can find it; a process serving several runs (a shared app server) passes none and gets a task scope
    (:func:`task_scope_name`). Either starts at the agents' score (:func:`run_launcher`), whatever started it.
    ``shared``: ``argv`` is a process every run depends on (it calls :meth:`Ceiling.keep_shared` itself): systemd-oomd
    never ends its scope.

    A slice whose limits cannot be applied in time (systemctl timing out under load) still gets the
    run its own scope: unscoped, it would live and die inside its launcher's scope. Any other
    failure means no reachable user manager, where ``systemd-run`` would fail too: the run goes
    uncapped."""
    if ceiling is None:
        config = settled_config()
        if not config.agent_ceiling:
            return list(argv)
        ceiling = Ceiling.from_config(config)
    systemd_run = shutil.which("systemd-run")
    systemctl = shutil.which("systemctl")
    if not sys.platform.startswith("linux") or systemd_run is None or systemctl is None:
        return list(argv)
    try:
        _prepare_slice(systemctl, ceiling)
    except subprocess.TimeoutExpired as error:
        log.warning("%s limits not applied this time (%s); the run still gets its own scope", SLICE, error)
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("agent runs uncapped: %s could not be prepared (%s)", SLICE, error)
        return list(argv)
    scope = [f"--property={key}={value}" for key, value in ceiling.run_properties(shared).items()]
    scope.append(f"--unit={run_scope_name(run_id) if run_id is not None else task_scope_name()}")
    return [systemd_run, "--user", "--scope", "--quiet", "--collect", f"--slice={SLICE}", *scope, "--", *run_launcher(ceiling), *argv]


def settled_config() -> Config:
    """This process's settings, every agent limit the person's ``config.env`` names read from it now: the file is their one
    owner. An environment holds them as they were when some process above this one started, and every run hands its own
    on, so each launch put the old share of the processor back on the slice all runs share, minutes after the person had
    changed it. A limit the file does not name is the environment's, else the default; a file that cannot be read, or that
    says a value refused, leaves them all to the environment (a launch never fails on a hand edit)."""
    from galaius.config.user import UserConfig  # the config package imports this module's callers

    try:
        fields = {name.removeprefix("GALAIUS_").lower(): value for name, value in UserConfig.read_local().items()
                  if name.startswith("GALAIUS_AGENT_")}
        return Config(**{name: value for name, value in fields.items() if name in Config.model_fields})
    except (OSError, ValueError) as error:   # ValidationError and UnicodeDecodeError are ValueErrors
        log.warning("config.env's agent limits unread, those of this process's environment kept: %s", error)
        return Config()


def run_launcher(ceiling: Ceiling) -> list[str]:
    """What execs a run's command at its `oom_score_adj`: the kernel's OOM killer, short of memory for the whole PC,
    takes the process with the highest score, and a browser tab (300) went before an agent's 1.1 GB test fixture (200,
    inherited from the user manager): the person's browser was killed on 2026-11-09 14:24. A scope takes no
    `OOMScoreAdjust`, so `choom` sets it and execs the command in the same pid; its children inherit it. A scope naming
    no run starts at it too: left to its launcher's, a waiter or an agent's app server started by a shared process kept
    that process's low score, and the shared server started by an agent's relay kept the agents' (`Ceiling.keep_shared`
    is how it leaves it). No `choom`: none."""
    choom = shutil.which("choom") if ceiling.oom_score_adjust else None
    return [choom, "-n", str(ceiling.oom_score_adjust), "--"] if choom is not None else []


def slice_cgroup(root: Path = Path("/sys/fs/cgroup")) -> Path | None:
    """:data:`SLICE`'s cgroup folder under this user's manager (a dashed slice nests in its prefixes:
    ``galaius.slice/galaius-agents.slice``); None where it does not exist (no user manager, never started)."""
    if sys.platform != "linux":
        return None
    uid = os.getuid()
    parts = SLICE.removesuffix(".slice").split("-")
    folder = root / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service"
    folder = folder.joinpath(*(f"{'-'.join(parts[:depth])}.slice" for depth in range(1, len(parts) + 1)))
    return folder if folder.is_dir() else None


def run_scope_name(run_id: str) -> str:
    """The scope one turn of run ``run_id`` runs in: the run's id, then a nonce, since a resumed
    turn may start while the scope of an earlier one is still being torn down."""
    return f"{RUN_SCOPE_PREFIX}{run_id}-{secrets.token_hex(4)}.scope"


def task_scope_name() -> str:
    """The scope of a process working for no one run (a shared server, a dispatcher, a delivery of the person's message),
    named for galaius in the user manager's lists. Its name proves nothing: who a process acts as is read from the run
    scopes above it (`processes.run_of_process`)."""
    return f"{TASK_SCOPE_PREFIX}{secrets.token_hex(6)}.scope"


def leave_for_own_scope() -> None:
    """This process moved into a task scope of its own in the agents' slice, so stopping the scope it was started in (its
    caller's run ending) never ends it; where no user systemd answers it stays where it is."""
    busctl = shutil.which("busctl")
    if not Config().agent_ceiling or not sys.platform.startswith("linux") or busctl is None:
        return
    properties = ("3", "PIDs", "au", "1", str(os.getpid()), "Slice", "s", SLICE, "CollectMode", "s", "inactive-or-failed")
    try:
        subprocess.run([busctl, "--user", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
                        "StartTransientUnit", "ssa(sv)a(sa(sv))", task_scope_name(), "fail", *properties, "0"],
                       capture_output=True, timeout=_SYSTEMCTL_TIMEOUT, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("this start stays in its caller's scope (%s)", error)


def is_run_scope(unit: str | None, run_id: str) -> bool:
    """Whether ``unit`` is a scope :func:`contained` made for run ``run_id``: never its launcher's unit (the
    editor, the machine runner, a parent run's scope), which a pid sits in until ``systemd-run`` moves it."""
    return bool(unit) and unit.startswith(f"{RUN_SCOPE_PREFIX}{run_id}-") and unit.endswith(".scope")


def _own_home() -> bool:
    """Whether this process's home is its user's own (the password database's): a process given another one (a test's
    temporary home, a sandbox) reads none of the person's settings, so it never sets the slice's limits. True where it
    cannot be told."""
    try:
        import pwd
    except ImportError:
        return True
    try:
        return Path.home().resolve() == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
    except (KeyError, OSError, RuntimeError):
        return True


def _prepare_slice(systemctl: str, ceiling: Ceiling) -> None:
    """Start the slice and apply the ceiling for this boot only; nothing is written to disk. A process working in a probe
    registry (`UserPaths.AGENTS_OVERRIDE`: a test PC, a harness, a load run) starts the slice and leaves its limits alone:
    it carries none of the person's settings, and its defaults would replace the limits the person set, while their
    agents are running. So does a process whose home is not its user's (`_own_home`)."""
    run = dict(check=True, capture_output=True, timeout=_SYSTEMCTL_TIMEOUT)
    subprocess.run([systemctl, "--user", "start", SLICE], **run)
    if os.environ.get(UserPaths.AGENTS_OVERRIDE) or not _own_home():
        return
    assignments = [f"{key}={value}" for key, value in ceiling.properties(os.cpu_count() or 1).items()]
    subprocess.run([systemctl, "--user", "set-property", "--runtime", SLICE, *assignments], **run)


def end_run_scope(unit: str | None, run_id: str) -> bool:
    """Stop the scope :func:`contained` made for run ``run_id`` once its agent is gone without an
    ending: under ``OOMPolicy=continue`` the MCP servers, browsers and dev servers it started would
    keep running and holding memory. Only a scope named for this run (:func:`run_scope_name`) is
    stopped; a run without a scope of its own shares its launcher's unit, which is never touched.
    True when a stop was sent."""
    systemctl = shutil.which("systemctl")
    if not is_run_scope(unit, run_id) or systemctl is None:
        return False
    try:
        subprocess.run([systemctl, "--user", "stop", unit], capture_output=True, timeout=_SYSTEMCTL_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as error:
        log.warning("could not stop %s left by run %s (%s)", unit, run_id, error)
        return False
    return True
