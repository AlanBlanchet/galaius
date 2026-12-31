"""The line agent runs wait in on this computer once as many work here as it allows (`Config.agent_runs_max`).

Agents fan out: three conversations each starting their own team put 20+ runs at work at once
(2026-10-13), the agents' shared memory cap (`galaius.agents.limits.ceiling`) was reached and the kernel
killed builds, browsers and whole runs. A spawn (`galaius agents spawn`, the `agent_spawn` tool) is
never refused: past the limit its run id is handed back at once and it waits, held by a detached waiter
(`main`) in a scope of its own, so it outlives the process that asked. A message to an ended run waits the
same way before its resumed turn starts (`agent_queue.dispatch`).

The line's order is the order it is stored in (every waiter, the native one too, starts its head); a place
goes in by rank (`SpawnLine._rank`): behind every place already waiting, so a spawn queued first keeps its turn
ahead of a message to a stopped run and a run's child queued after it. 2026-12-08: an urgent spawn (no parent run)
sat first in line for 14 min while 7 resumed turns and 2 children, each queued after it, were ranked ahead and
started. One exception among new asks (a spawn no run asked): a new ask passes the other conversations' new asks
queued after its own conversation's last one, never its own earlier ask (A1, B1, A2 queue as B1, A1, A2), nor a
resumed turn or a child; a new ask naming no conversation passes none, nor does one pass it (2026-12-01: his
newest ask behind another project's queue). A place waiting past `OVERTAKE_SECONDS` is passed by none. A run's
child whose parent waits on its agents still takes the place its parent gave back ahead of the line (`aside`).

Above that rank, the person's own priorities (`RunPriorities`, shared state `PRIORITY_STATE`, written by whoever keeps
them on this computer): the places waiting for a place whose lineage (`Place.lineage`) a priority names start first,
highest first, whatever conversation asked them, at every look of the line. 2026-12-01: the fix for his open complaint
sat 12th-13th in line (~3.5 h) behind other conversations' queued runs.

Above both, the projects `Config.agent_runs_last_projects` names give way (`SpawnLine._ordered`): a run of any other project waiting here
goes first, for a free place, for the one a run gave back while it waits, and when memory frees. Inside each group the order
above stands. A turn the person's own message opens never gives way, nor does a run past `Config.agent_runs_last_max_minutes`,
back at the rank its asking gave it. An order only: no run at work is stopped. No project named: one group. 2026-12-27: runs of
other projects waited up to two hours while places that freed went to runs of the one project everyone was building.

Ahead of every one of these, a place that has waited `Config.agent_wait_max_minutes`, the longest waiting first; a turn the person's own
message opens still goes before it. 2026-12-31: four runs of one project waited up to 6.7 h, asks repeated nine times passing them each time.

Ahead of the priorities, a conversation with no run at work and one of its runs waiting has that run start first (`SpawnLine._left_out`), one
place each, the longest waiting first; a project that goes last has no such turn. 2026-12-29: five runs of one conversation waited
close to three hours, none at work, while every place that freed went to two others whose asks ranked higher.

Never counted nor held: the owner's own conversations — his editor sessions (no galaius process),
the runs he starts from the web (capped there: `WebLimited`). Every other run counts, whatever its
role: measured that day, a browser-driving critic held ~0.75 GB, a code reviewer ~0.37 GB, a builder
0.4-0.6 GB. But a run served only tools that start no process and no browser (`LIGHT_TOOLS`: reading files, searching
the web and the conversations, messaging its agents) holds no more than its CLI (0.2-0.3 GB peak, 2026-11-18): it takes no
place (`takes_place`), the memory hold (`admission.SoftMemory`) alone holding it. That night 6 places were taken while
12-15 runs waited, read-only thinkers among the holders. One exception keeps a team from blocking on itself, as make's jobserver does: a run in a
place of its own and its first child at work share that place (one level only), so a lead waiting
for the critic it started never waits behind its own place; at most twice as many runs as places.

A run only waiting on its agents (`galaius agents wait`) takes no place meanwhile (`SpawnLine.aside`): 2026-10-17 every
place of 6 was held, half by runs each waiting on a child, a chain of hand-offs holding one per ancestor, while the
critic verdicts they waited for queued behind them. Its first child takes the place it gave back ahead of the line,
when that place is still free. Woken, it counts again at once, never waiting (a message for it is read at once): the
line is over the limit by the runs woken while it was full, and no spawn starts until it is below again.

A run whose agent wrote nothing for a minute while its tool call only sleeps (a poll loop, a timer: `SpawnLine._resting`)
gives its place back the same way, counting again the moment a command runs (2026-11-23: 4 of 8 holders slept in loops
for an hour while 17 starts waited).

A turn also waits while this computer may not start it (`admission`): its login's usage window shut until the reopening
it named, its login lost, the agents' memory past its soft limit. It starts once that clears, with no click, its line
saying why meanwhile. His « Continuer » during a usage pause goes through alone, as the one try asking the vendor again
(`_probe`): the others wait on its answer (2026-10-13: 12 runs resumed at once into the same refusal).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar, Literal, Self, TypeVar
from uuid import UUID

from galaius.account.caller import Caller
from galaius.account.holdings import WEB_SESSION, AccountHoldings
from galaius_core import AgentCallees, AgentRelation, AgentRevisionRef
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents.turns import call_title
from galaius.agents.turns import held_card, parking
from galaius.agents.turns.deciding import Host
from galaius.agents.spawn_wait import POLL_SECONDS, READY_TTL, YIELDED, published, verdict
from galaius.agents.catalog import relations
from galaius.agents.turns.critic_rounds import CriticRounds, turn_of
from galaius.agents.turns.subject import subject
from galaius.agents.limits import usage_asks, walk
from galaius.agents.limits.admission import Hold, Paused, SoftMemory, turn_hold
from galaius.agents.limits.ceiling import settled_config
from galaius.agents.limits.subscriptions import RunSubscription
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents import registry as reg
from galaius.agents.catalog.community import BUILTIN, CommunityAgent, gist, named
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.agents.policy import PAUSED_ROLES, TOOL_PREFIX, Policy, PolicyError, policy_path
from galaius.agents.providers import provider_for
from galaius.agents.catalog.vocabulary import TouchScope
from galaius.agents.gateway import own_chain
from galaius.agents.gateway import directors_thread
from galaius.agents.gateway.direction import Direction
from galaius.agents.gateway.directors_thread import Ask, HardToUndo
from galaius.agents.gateway.holder_asks import HolderAsks
from galaius.agents.run import ModelUnavailable, RunHandle, effective_permission_mode, launch_pin, load_policy, login_asked, refuse_model, resolve_role, run_agent, tools_of
from galaius.config.place_rules import PLACE_RULES
from galaius.config.settings import Config
from galaius.isolation.fence import FenceSpec
from galaius.machine.web_runs import WebRuns
from galaius.host.front import native_program
from galaius.host.paths import UserPaths
from galaius.host.processes import process_exited, process_started, share_malloc_arenas, sleeps_in_shell
from galaius.upgrade.store import Runtime, RuntimeStore, active_interpreter

#: Said of a run waiting when every place is held by a team with a run waiting in line (`SpawnLine._stuck`).
STUCK = "chaque place est tenue par une équipe dont une run attend ici ; si elles s'attendent, arrêtez-en une"
#: Said of a run set aside (`SpawnLine.aside`) whose place is free, where its activity line would be (`agents list`).
#: Whom a run waits on when its wait names none (a deploy's), in its run list line.
ITS_AGENTS = PLACE_RULES.its_agents
#: The runs a waiting run's line names at most, the rest counted (`Aside.said`): the line keeps its « depuis N min ».
WAITED_NAMED_MAX = PLACE_RULES.waited_named_max
ASIDE = PLACE_RULES.aside_said
#: How long after stepping aside a run's agent may still write (the call it waits in, flushed) and stay aside (`Aside.stands_aside`).
ASIDE_GRACE_SECONDS = PLACE_RULES.aside_grace_seconds
#: How long a run's agent writes nothing, its tool call only a `sleep`, before its place is given back (`SpawnLine._resting`).
REST_SECONDS = PLACE_RULES.rest_seconds
RESTING = PLACE_RULES.resting_said
#: How long a spawn that could not start stays readable (`agents list`, `agents events`) before it is forgotten.
FAILED_KEPT_SECONDS = 24 * 3600.0
#: How long, once its asker was told: whoever still waits on it reads why (`agents wait`).
TOLD_KEPT_SECONDS = 600.0
#: How much of a lost spawn's task its parent's message quotes (`SpawnLine.report_lost`).
LOST_TASK_CHARS = 200
#: How many times a spawn in line whose holder went away (a reboot, a killed service) is put back in its place and held again
#: (`SpawnLine._prune`, `revive`) before it is told lost: one whose start kills its own process each time must end somewhere.
REVIVALS_MAX = 3

#: The tools a run may be served and still take no place (`takes_place`), galaius's own among them: its conversation reads
#: and its connector tools (`ext__`: calls to the server).
LIGHT_TOOLS = frozenset(PLACE_RULES.light_tools) | {f"{TOOL_PREFIX}{name}" for name in PLACE_RULES.light_own_tools}
LIGHT_PREFIXES = tuple(f"{TOOL_PREFIX}{start}" for start in PLACE_RULES.light_own_prefixes)

#: The line's shared state (`Place`).
LINE_STATE = PLACE_RULES.line.state
#: The head's publication for the lean waiters (`SpawnLine._publish`, `spawn_wait.verdict`), shared state beside the line's.
READY_STATE = PLACE_RULES.line.ready_state
#: How long an unchanged publication stands before the head writes it again (under `spawn_wait.READY_TTL`).
READY_REFRESH_SECONDS = PLACE_RULES.line.ready_refresh_seconds
#: How long the probe for the lean waiter in the active runtime may take (`SpawnLine._waiter`).
PROBE_SECONDS = 10.0
#: The shared registry state naming the runs the person wants started first (`RunPriorities`); none written: the line
#: keeps its stored order.
PRIORITY_STATE = "run-priority"
#: How many runs up a place's lineage is read (`lineage`): its asker, the asker's asker, ...
LINEAGE_DEPTH = 8
#: How long a place may wait before no place of a higher rank goes in ahead of it (`SpawnLine._rank`): ranking never
#: starves a conversation's new ask.
OVERTAKE_SECONDS = 1800.0
#: What the id of a message asking a word beside its asker's work starts with (`Spawn.yields`).
BESIDE = "beside-"

logger = logging.getLogger(__name__)


def light(tools: Sequence[str] | None, denied: Sequence[str] = ()) -> bool:
    """Whether a run served `tools` (None: not limited) minus `denied` can start no process and no browser here."""
    return tools is not None and all(tool in LIGHT_TOOLS or tool.startswith(LIGHT_PREFIXES) or tool in denied for tool in tools)


def takes_place(run: reg.AgentRun) -> bool:
    """Whether `run`, at work here, takes a place: every run but a light one (`light`, from the tools its CLI serves it: `AgentRun.served_tools`) and
    one of a role that only gives work out (`PLACE_RULES.direction_roles`)."""
    return run.agent not in PLACE_RULES.direction_roles and not light(run.served_tools, run.denied_tools)


class Spawn(BaseModel):
    """What one spawn starts: `run_agent`'s arguments of the same names (`provider` by name, `session_id` the
    conversation it belongs to), kept while it waits."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    task: str
    cwd: str
    provider: str | None = None
    agent: str | None = None
    name: str | None = None
    model: str | None = None
    permission_mode: str | None = None
    profile: str | None = None
    image_paths: tuple[Path, ...] = ()
    agent_ref: AgentRevisionRef | None = None
    #: What the run it starts again says of that revision (`AgentRun.revision_chosen`); None: this ask is the start, which reads it.
    revision_chosen: bool | None = Field(default=None, exclude_if=lambda value: value is None)
    delegate: str | None = None
    parent_run_id: str | None = None
    session_id: str | None = None
    denied_tools: tuple[str, ...] = ()
    provider_modes: dict[str, str] = Field(default_factory=dict)
    quota_window: float | None = None
    fence: FenceSpec | None = None
    #: The run this spawn is for (`galaius agents spawn --for`): on the message handing it over, and in the
    #: `asked_by` of the run taking it, continued or new.
    for_run: str | None = None
    #: The run it takes over from (`galaius agents spawn --continues`: a hand-off), else the run of its role under its parent
    #: whose context filled (`_outgrown`): `relations.succeed`.
    continues: str | None = None
    #: A run of its parent's role that helps its parent rather than taking over from it (`galaius agents spawn --helper`):
    #: its parent outgrown, it is still the one this run reports to (`taking_over`).
    helper: bool = False
    #: One agent of its role in its conversation (`galaius agents spawn --single`): one at work is queued the task behind
    #: its turn rather than another started beside it, and every other one of the role is forgotten (`forget_peers`).
    single: bool = False
    #: Who asks it (`messaging.Asker.asking`), read once at its entry, judged there by `reach` and kept while it waits: its
    #: relation's caller. A relaunch calls as the run that started the run it replaces (`_parent_asker`).
    asker: messaging.Asker = Field(default_factory=lambda: messaging.Asker(kind="anonymous"))
    #: The words of `task` the person wrote himself, when its caller knows (a relaunch keeps its run's: `AgentRun.own_task`).
    own_task: str = ""
    #: A new run asked rather than one already there (`galaius agents spawn --fresh`): granted for a reason the records show
    #: (`_fresh_for`), else the one there takes the task; a role keeping one run never gets a second beside a live one (`relation_refusal`).
    fresh: bool = False
    #: Why no agent of its role already in the conversation took it (`StartNew.why`), kept on the record of the run it starts (`AgentRun.beside`).
    beside: str = ""
    #: What its caller called this work, for the person (`call_title.asked`), kept on the record of the run that takes it, started
    #: or continued (`AgentRun.title`); "": it gave none.
    title: str = ""
    #: The person at a terminal hands off across projects on purpose (`galaius agents spawn --cross-project`):
    #: `relations.foreign_project` is not asked.
    cross_project: bool = False
    #: The run whose brief it starts again (`relaunching`): its plan's limit refused it before its first turn did anything.
    #: Never on the model that refused (`run_agent`'s `passed_over`); each run records the other (`relaunched_from`,
    #: `replaced_by`).
    relaunches: reg.Relaunch | None = None
    #: The community entry it starts as its caller's child (`run_agent`'s `community`): it names no role, so it hands
    #: over to no peer and takes over from none.
    community: CommunityAgent | None = None
    #: Who started the run it starts again (`run_agent`'s `origin`); None: this ask is the start.
    origin: reg.RunOrigin | None = None
    #: A member's lent pin, kept by a run started again (`run_agent`'s `subscription`): it never runs on the owner's logins.
    subscription: RunSubscription | None = None
    #: The login its conversation was on as it first took its place (`run.login_asked`, None this PC's own): what it starts on once its
    #: parent's record is gone. While that record is there it is the word: a conversation moved meanwhile takes its waiting children
    #: along; but a guest's (`lent`) it starts on whatever that record says.
    asked_in: RunSubscription | None = Field(default=None, exclude_if=lambda value: value is None)
    #: The login a run started again was on (program, subscription; None its PC's own): its walk's own, every other one read
    #: under his shares before it is taken (`run_agent`'s `asked_on`). None: this ask is the start.
    asked_on: tuple[str, UUID | None] | None = None
    #: Its server named this role to the run asking: it has a connector that one lacks, or stands under it in the project's team
    #: (`HolderAsks`): called though its relations do not name that run's role, in a run of its own.
    holder: bool = False
    #: The ask of the directors' thread it gives the work of (`directors_thread.Ask`): those it concerns are asked their word once a run has it.
    ask: Ask | None = Field(default=None, exclude_if=lambda value: value is None)
    #: A word asked beside its caller's work (`directors_thread.Ask`), which goes first (`Place.yields`).
    yields: bool = Field(default=False, exclude_if=lambda value: not value)
    #: Its fields `start` passes to `run_agent` other than by their own names.
    NOT_RUN_ARGUMENTS: ClassVar[frozenset[str]] = frozenset({"task", "provider", "session_id", "for_run", "single", "continues", "helper",
                                                             "cross_project", "relaunches", "fresh", "asker", "holder", "asked_in", "ask", "yields"})

    @classmethod
    def relaunching(cls, run: reg.AgentRun) -> Spawn:
        """`run`'s brief as a new run of its role in its place (`registry.relaunch_owed`): its task, folder, parent,
        conversation, prompt revision, permission, denied tools, fence and images; ranked again (its provider and model
        unpinned), taking over its asks (`continues`)."""
        return cls(task=run.task, cwd=run.cwd or ".", agent=run.agent, name=run.name, permission_mode=run.permission_mode,
                   image_paths=tuple(reg.RunMedia.path(run.run_id, name) for name in run.media), agent_ref=run.agent_ref, revision_chosen=run.revision_chosen,
                   parent_run_id=run.parent_run_id, session_id=run.session_id, denied_tools=tuple(run.denied_tools), fence=run.fence,
                   continues=run.run_id, relaunches=reg.Relaunch.of(run), community=run.community, asker=cls._parent_asker(run),
                   origin=run.origin, subscription=run.subscription if run.subscription is not None and run.subscription.lent else None,
                   asked_on=(run.provider, run.subscription_id), own_task=run.own_task, title=run.title)

    @staticmethod
    def _parent_asker(run: reg.AgentRun) -> messaging.Asker:
        """Who asked `run` again, for its relaunch: the run that started it (its parent), else a run of no role."""
        parent = reg.get_run(run.parent_run_id) if run.parent_run_id is not None else None
        if parent is None:
            return messaging.Asker(kind="anonymous")
        return messaging.Asker(kind="run", run_id=parent.run_id, role=parent.agent if parent.community is None else None)

    @classmethod
    def asked(cls, *, parent_run_id: str | None = None, asker: messaging.Asker | None = None, ask: str | None = None, concerns: Sequence[str] = (),
              hard_to_undo: HardToUndo | None = None, project: str | None = None, title: str | None = None, **fields) -> Spawn:
        """A spawn as its caller asks it: its parent the run asking (`_parent`) unless one is named, its `asker` the one its
        entry read and `reach` judged (`messaging.Asker.asking`, read here when none is handed: a unit `systemd-run`
        started is refused, `ValueError`). A process of a run at work (`reg.ancestor_run`) never starts a run outside its
        tree: an empty parent, or the variable cleared from its environment, is refused (`ValueError`; 2026-10-17: 282 such
        spawns in 68 transcripts started runs nobody's report reached). The person's terminal, and a queue's process its
        run let go of, descend from no run. A community spawn names no role, no run to take over and no helper: it runs
        as its caller's child (`run.run_agent`). `ask`, `concerns`, `hard_to_undo`: what the directors' thread keeps of the work given to a director, and
        the others it touches (`Ask.given`), on `project` when the conversation is in several. `title`: what this call is for, in
        the person's words (`titled`)."""
        if fields.get("community") is not None and any(fields.get(name) for name in ("agent", "agent_ref", "delegate", "continues", "helper")):
            raise ValueError("a community spawn starts its entry as your child: name no agent, agent_ref, delegate, continues or helper with it")
        asker = asker if asker is not None else messaging.Asker.asking()
        parent = cls._parent(parent_run_id)
        if parent is None and (calling := reg.ancestor_run()) is not None:
            raise ValueError(f"run {calling.run_id} asks this spawn: an empty --parent-run-id or a cleared GALAIUS_PARENT_RUN_ID "
                             "would start a run outside its tree, its report reaching no one. Spawn it plainly: it reports "
                             f"to {calling.run_id[:8]}.")
        spawn = cls(parent_run_id=parent, asker=asker, title=cls.titled(title, asker, fields.get("continues")), **fields)._given(ask, concerns, hard_to_undo, project)
        if parent is None or parent != asker.run_id or (found := spawn.relation()) is None or found[1] is not None:
            return spawn
        told = HolderAsks.told(parent, found[0])   # read here once: never under the line's lock
        return spawn.model_copy(update={"holder": told, "fresh": spawn.fresh or told})   # the server knows it by the run that asked: its parent

    @staticmethod
    def titled(title: str | None, asker: messaging.Asker, continues: str | None = None) -> str:
        """The title a call of `asker` gives its task (`call_title.asked`: one that breaks its rule is refused, `ValueError`, with
        what to change). An agent owes one (a run, an agent's own conversation); the person at his terminal, and a program that is
        neither, may leave it out; an empty one is none, and never refused: a program starting an agent for a run gives it
        (`reviews.Ask`), and the tool for a call with none, its caller's list of tools perhaps older than titles. A run taking over from
        `continues` with none given keeps that run's."""
        if not (title or "").strip() and continues is not None and (taken := reg.get_run(continues)) is not None:
            return taken.title
        return call_title.asked(title, of_agent=asker.kind in ("run", "session"))

    def _given(self, ask: str | None, concerns: Sequence[str], hard_to_undo: HardToUndo | None, project: str | None) -> Spawn:
        """This start, its ask written in the directors' thread when it gives a director new work. One handing work on, a community entry's, or
        one about to be refused for a run it names writes none."""
        found = None if self.continues or self.community is not None else self._role()
        if found is None:
            if ask or concerns or hard_to_undo:
                raise ValueError("ask, concerns and hard_to_undo go with new work given to a director of the company: leave them out")
            return self
        if (ask or concerns or hard_to_undo or self.asker.role == self.asker.COORDINATOR) and self.naming_refusal() is not None:
            return self
        written, task = Ask.given(self.asker, found[0], found[1], self.task, ask, concerns, hard_to_undo, project=project)
        return self if written is None else self.model_copy(update={"ask": written, "task": task})

    def left_out(self, run_id: str, *, started: bool = True) -> str:
        """What the answer of a start that gave a director new work says when it named no other (`Ask.left_out`)."""
        return self.ask.left_out(run_id, started=started) if self.ask is not None else ""

    @staticmethod
    def named_run(argument: str, named: str | None) -> str | None:
        """The full id of the run of this computer a start names by `argument` (`for_run`, `continues`; the terminal's
        `--for`, `--continues`), typed in full or as the short id `agents list` prints (`reg.resolve_run_id`); None when
        it names none. One naming no stored run is refused (`ValueError`): a stored run of this computer is the only one
        a run can list as its asker or take over from. Read here for the tool and the terminal alike, so neither keeps a
        name of its own for the id (2026-12-22: both called it `asker`, the name of the one asking, and every start
        for a run was refused on its type)."""
        if named is None:
            return None
        if (run_id := reg.resolve_run_id(named)) is None or reg.get_run(run_id) is None:
            raise ValueError(f"{argument} names no agent run of this computer (full or unambiguous short id): {named!r}")
        return run_id

    @staticmethod
    def _parent(named: str | None) -> str | None:
        """The run a start is launched under, the one its role and revision resolve from (`run.resolve_role`): the one it
        names, else the run asking (`GALAIUS_PARENT_RUN_ID`, which a run's scope sets: `Caller`)."""
        return named or Caller.environ().get("GALAIUS_PARENT_RUN_ID") or None

    @staticmethod
    def reach(asker: messaging.Asker, community: str | None, machine: str | None, *, agent: str | None = None,
              agent_ref: AgentRevisionRef | None = None, delegate: str | None = None,
              parent_run_id: str | None = None, continues: str | None = None, project: str | None = None) -> tuple[bool, str | None]:
        """Whether the run asking (`asker`: `messaging.Asker.asking`, read once at the entry from the run scope its process
        lives in, which no variable set or cleared changes) may start any agent, and why this start is refused, None when
        it is not: the one rule every entry asks before anything is read, placed or started (`agent_spawn`, `galaius
        agents spawn`, `galaius agents run`). A role holding `agent_spawn` only as granted to every role
        (`COMMUNITY_TOOLS`) starts community agents and skills as its own child, and of the roles what this start
        RESOLVES to, never what it is named by: the role and exact revision its launch starts (`run.launch_pin`, the
        launch's own reading: `agent`, `agent_ref` and `delegate` each naming that one start, under the parent it is
        launched under, `parent_run_id` else the run asking), which is one of
        - the delegates its own revision declares (`Policy.among_delegates`: a lead's engineers, at the revision pinned);
        - a check any role may ask for, at its head (`Policy.open_to_all`: a role of an open department whose own
          relations hold `*`, `Policy.open_departments`: a review, a test, a search); a community entry's run, which is
          no role of the company, asks for none;
        - a role whose own relations name its role among their callers by name, at that role's head
          (`Policy.named_caller`: another lead; a parent pinning that role at an earlier revision starts the earlier
          one, refused);
        - its own role at its own revision or its head, on this PC (`_own_role`: a hand-off, a helper);
        - an agent its server names (`HolderAsks`: one with a connector it lacks, one under it in its project's team), at its role's head, as its own child.
        A start its launch could not resolve (namings that disagree, an unknown role, a revision the catalog cannot answer
        for) is refused with the launch's own reason. A community entry starts on this PC only (the peer path carries no
        entry), and another PC takes a role by its name alone and starts its own head of it: the role is named there as
        `agent`. An asking run with no record starts nothing (never read as unrestricted), and a unit `systemd-run` started
        is refused where the asker is read (`Asker.asking`: it is no one). The person at his own terminal starts any agent.
        `*` among the callers of a maker or a lead grants no start: there it says how many of its runs answer whoever may
        call it (`relation_refusal`); such a role is started by a declared delegate's holder or a caller named by name.
        A role paused on this PC (`Policy.paused_roles`) is started by no agent at all, whatever names it and whatever its
        asker may start: only by the person himself (`Policy.paused`).
        The agent heading a conversation (`_heads`) starts the directors of its project (`project`, the one this start names), each
        of whom starts its own people (`Direction`), whatever its own tools are; and it hands on (`continues`) an agent it started itself whose
        context is full. A start on another PC naming nobody takes that PC's default, a run of its own role (`peer.words.DEFAULT_ROLE`)."""
        if community is not None and machine is not None:
            return False, "a community entry starts on this PC only: name no machine with it"
        if asker.person:
            return True, None
        run = reg.get_run(asker.run_id) if asker.run_id is not None else None
        if asker.run_id is not None and run is None:
            return False, f"the asking run {asker.run_id[:8]} has no record on this PC: it starts no agent"
        try:
            policy = load_policy()
        except PolicyError:
            if run is None:   # an agent's session outside galaius's runs: its launch reads the policy and says why it cannot
                return True, None
            raise
        parent = Spawn._parent(parent_run_id)
        resolved, said = None, ""
        if community is None:
            try:
                resolved = launch_pin(policy, agent, reference=agent_ref, parent=parent, delegate=delegate)
            except (ModelUnavailable, ValueError) as error:   # the launch would refuse it the same
                said = f"this start cannot be resolved ({error}); "
            if (paused := policy.paused(resolved[0] if resolved is not None else agent)) is not None:
                return False, paused
            unnamed = machine is not None and agent is None and agent_ref is None and delegate is None
            if Spawn._heads(asker) and policy.catalog is not None and not unnamed:
                if resolved is None:   # never let through unjudged: read again a moment later, its launch might resolve it
                    return False, said.removesuffix("; ")
                if not Spawn._its_own(asker, continues, resolved[0]) \
                        and (refused := Spawn._direction(policy, asker, project).refusal(resolved[0])) is not None:
                    return False, refused
        # A director whose ask nobody can take back waits for a word, or for its own decision, starts nobody; handing its own work on is no start.
        if run is not None and run.community is None and (resolved is None or resolved[0] != run.agent) \
                and (waits := directors_thread.held(policy, asker)) is not None:
            return False, waits
        if run is None or (run.community is None and policy.spawns_freely(run.agent, run.agent_ref)):
            return True, None
        if community is not None:   # it runs as its parent's role, with that run's tools and permission (`run.run_agent`)
            if parent == asker.run_id:
                return False, None
            return False, "a community entry starts as your own child, with your role's tools and permission: name no other run as its parent"
        only = "community agents and skills only: pass community=<id> from community_search"
        elsewhere = "for another role, name it in your report for the agent that started you"
        caller = run.agent if run.community is None else None
        named = sorted({*policy.callable_by(caller), *(policy.open_roles() if caller is not None else ())})   # a community entry's run is no role
        calling = (f"the checks any role may ask for and the roles naming yours among their callers ({', '.join(named)}: "
                   "agent=<one of them>)") if named else ""
        own, unread = {}, None
        try:
            own = policy.own_delegates(run.agent, run.agent_ref) if run.community is None else {}
        except CatalogConnectionError as error:
            unread = error
        if resolved is not None:
            role, pin = resolved
            if machine is None and Spawn._own_role(policy, run, role, pin):
                return False, None
            placed = machine is None or agent is not None   # another PC takes a role by its name alone
            if placed and (policy.among_delegates(own, role, pin, by_name=machine is not None) or policy.named_caller(caller, role, pin)
                           or (caller is not None and policy.open_to_all(role, pin))):
                return False, None
            if machine is None and parent == asker.run_id and policy.at_head(role, pin) and HolderAsks.told(asker.run_id, role):
                return False, None
            if role in named and not policy.at_head(role, pin):
                said = f"this start resolves to {role} at another revision than its head (the one its parent run or agent_ref pins); "
        if unread is not None:
            return False, (f"{said}the revision your run ({run.agent}) started at cannot be read ({unread}): the delegates it declares are "
                           f"not known, so it starts {f'{calling} and ' if calling else ''}{only}; {elsewhere}")
        if own:
            return False, (f"{said}your role ({run.agent}) starts its own delegates ({', '.join(own)}){f', {calling}' if calling else ''} and {only}, "
                           f"or delegate=<one of them> (with agent or agent_ref, the same one; on another PC, agent=<its role>); {elsewhere}")
        return False, f"{said}your role ({run.agent}) starts {f'{calling} and ' if calling else ''}{only}; {elsewhere}"

    @staticmethod
    def _heads(asker: messaging.Asker) -> bool:
        """Whether the agent heading a conversation asks: a run of its role, or the session the person opened in his editor. Not galaius's
        own service, nor the person, naming that run by a variable (`Asker.outside`: a review the runtime asks for on its behalf)."""
        return asker.role == asker.COORDINATOR and asker.outside != "person"

    @staticmethod
    def _direction(policy: Policy, asker: messaging.Asker, project: str | None = None) -> Direction:
        return Direction(policy, asker.COORDINATOR, reg.conversation_of(asker.run_id) if asker.run_id is not None else None, project)

    @staticmethod
    def _its_own(asker: messaging.Asker, continues: str | None, role: str) -> bool:
        """Whether the run a start hands on (`continues`) is one of `role` that `asker` started itself, its context full
        (`relations.outgrown`): one with room takes no successor, its next task is new work for whoever directs it."""
        named_run = reg.resolve_run_id(continues) if continues is not None else None
        held = reg.get_run(named_run) if named_run is not None else None
        if held is None or not held.plays(role) or not relations.outgrown(held):
            return False
        if held.parent_run_id is not None:
            return asker.run_id is not None and relations.live(held.parent_run_id) == asker.run_id
        environment = Caller.environ()
        return asker.run_id is None and held.session_id is not None and held.session_id in {environment.get(name) for name in Caller.THREAD}

    @staticmethod
    def entry_refusal(asker: messaging.Asker, community: str, entry: CommunityAgent, free: bool) -> str | None:
        """Why the community entry read (`entry`, asked as `community`) is not its asker's to start. The agent heading a conversation
        starts no agent of the community, nor a role of ours it may not start by its name (a server's holder, `BUILTIN`); a skill it may.
        An MCP member's id starts the run holding that server, a role of the company, which only a run starting any agent (`reach`'s
        `free`) starts. A role of ours paused here is started by no agent, whatever id names it. None: it may."""
        if asker.person:
            return None
        ours = entry.role or (community.removeprefix(BUILTIN).partition("+")[0] if community.startswith(BUILTIN) else None)
        if ours is not None and (paused := load_policy().paused(ours)) is not None:
            return f"starts a role of ours: {paused}"
        if Spawn._heads(asker):
            direction = Spawn._direction(load_policy(), asker)
            if (refused := direction.refusal(ours) if ours else direction.agent_refusal() if entry.kind == "agent" else None) is not None:
                return refused if ours is None else f"starts a role of ours: {refused}"
        if entry.member is None or free:
            return None
        return ("is an MCP server's holder: your role starts community agents and skills only; "
                "name the server and the step needing it in your report for the agent that started you")

    @staticmethod
    def _own_role(policy: Policy, run: reg.AgentRun, role: str, pin: AgentRevisionRef | None) -> bool:
        """Whether a start resolved to `role` at `pin` (`run.launch_pin`) is a run of the role of `run`, the run asking, at
        its own revision or the role's head (never another revision of the role: an earlier one may list `agent_spawn`).
        A run of its own role reaches nothing its asker does not (a hand-off once its context filled, `continues` named
        or not, or a helper: `taking_over`); how many it runs is its relation's (`relation_refusal`). A community entry's
        run has no role."""
        if run.community is not None or run.agent is None or role != run.agent:
            return False
        return pin == run.agent_ref or policy.at_head(role, pin)

    def closed(self) -> bool:
        """Whether it would run for another account than the one this computer works for (`AccountHoldings.others`)."""
        before = [run.session_id for run_id in (self.parent_run_id, self.continues) if run_id is not None and (run := reg.get_run(run_id)) is not None]
        return any(map(AccountHoldings().others, (self.session_id, *before)))

    def _session(self) -> str | None:
        """The conversation its run is recorded under. One taking over from a run of the web that nobody above it names (an older
        galaius recorded that run under none, and named it since) is the web's as well."""
        if self.session_id is None and self.parent_run_id is None and self.continues is not None \
                and (before := reg.get_run(self.continues)) is not None and (before.session_id or "").startswith(WEB_SESSION):
            return before.session_id
        return self.session_id

    async def start(self, run_id: str, runner: Callable[..., Awaitable[RunHandle]] | None = None) -> RunHandle:
        """Start it as run `run_id` (the id its caller was given) through `runner` (`run_agent` when None), and give
        the child a moment to be alive before a caller about to exit lets go of it."""
        arguments = {name: getattr(self, name) for name in type(self).model_fields if name not in self.NOT_RUN_ARGUMENTS}
        predecessor = self.taking_over()
        if predecessor is not None and (foreign := self._foreign(predecessor.run_id)) is not None:
            raise relations.ForeignProject(foreign)  # before its run starts; `succeed` holds the same line
        inherited = relations.inherited(predecessor, parent=self.parent_run_id) if predecessor is not None else {}
        # Recorded as it starts, so the card it starts on names whom it works for (`run.run_agent`).
        asked_by = tuple(dict.fromkeys(asker for asker in (self.for_run, *inherited) if asker and asker != self.parent_run_id))
        arguments |= {"name": self.name or self.agent, "provider_modes": self.provider_modes or None,
                      "asked_by": asked_by, "inherited_asks": inherited}
        # A guest's start is a guest's, whatever run it names as its parent: that run's record, an owner's, is no word for it.
        if self.asked_in is not None and self.subscription is None and (self.asked_in.lent or self.parent_run_id is not None and reg.get_run(self.parent_run_id) is None):
            arguments["subscription"] = self.asked_in
        if self.asker.kind == "person":
            arguments["own_task"] = self.task   # he asks himself, at his terminal: a script, a test or an agent asking is no word of his
        if self.relaunches is not None:
            arguments["passed_over"] = self.relaunches.passed_over
        asker = self._asker()   # a critic's round, when it is one (`CriticRounds`): who asks, read while its process is still there
        role, turn, maker = self._role_name(), turn_of(asker), self._maker()
        rounds = CriticRounds.here()
        panel = rounds.open_panel(role, maker, asker=asker, turn=turn)   # read before it starts: it is at work once started
        with reg.session_context(self._session(), parent_run_id=self.parent_run_id):
            handle = await (runner or run_agent)(provider_for(self.provider) if self.provider is not None else None, self.task, run_id=run_id, **arguments)
        rounds.note(role, maker, run_id, asker=asker, turn=turn, panel=panel)
        if predecessor is not None:
            relations.succeed(predecessor.run_id, run_id, cross_project=self.cross_project)
        if self.relaunches is not None:
            reg.record_relaunch(self.relaunches, run_id)
        await asyncio.sleep(0.2)
        if self.ask is not None:
            await asyncio.to_thread(self.ask.gather, run_id, self.asker)
        return handle

    def naming_refusal(self) -> str | None:
        """Why a run it names (`continues`, `for_run`) is not its caller's to name; None when each is. A run asking
        (`parent_run_id`) hands off only its own work or that of an ended run of the role in its conversation, and spawns
        for a run of its conversation, one it works for or one working for it: an agent steered by a page or a file it
        read never routes another conversation's reports to a run of its choosing, nor starts under or hands off to another
        project's run (`_foreign`). The person at a terminal names any other."""
        for named in (self.parent_run_id, self.continues):
            if named is not None and (foreign := self._foreign(named)) is not None:
                return foreign
        if (elsewhere := self._foreign_folder()) is not None:
            return elsewhere
        if self.parent_run_id is None:
            return None
        asking = self.asker.run_id
        if asking is not None and self.parent_run_id != asking and reg.get_run(self.parent_run_id) is not None \
                and reg.conversation_of(self.parent_run_id) != reg.conversation_of(asking):
            # Refused, never sent to both: its report wakes the conversation named, and the session that briefed it hears nothing
            # (2026-10-16, 11-20, 11-24: silence 20:25 to 21:58 on the third).
            return (f"--parent-run-id {self.parent_run_id[:8]} is a run of another conversation than yours ({asking[:8]}): the "
                    f"report of this run would wake that conversation and none of yours. Spawn it without --parent-run-id: it reports to {asking[:8]}.")
        if (caller := reg.get_run(self.parent_run_id)) is None:
            return f"the run asking ({self.parent_run_id}) has no record on this computer" if self.continues or self.for_run else None
        if (nested := self._nested_coordinator()) is not None:
            return nested
        # A critic's round on a maker's work past the cap (`CriticRounds`): asked by an agent, refused.
        asker = self._asker()
        if (capped := CriticRounds.here().refusal(self._role_name(), self._maker(), asker=asker, turn=turn_of(asker), text=self.task,
                                                 named=self.for_run is not None)) is not None:
            return capped
        here = {run.run_id for run in reg.stored_tree(reg.conversation_of(caller.run_id))}
        if self.continues is not None and self.continues != caller.run_id:
            predecessor = reg.get_run(self.continues)
            role = self._role_name()
            if predecessor is None or predecessor.run_id not in here or not predecessor.plays(role) or self._busy(predecessor):
                return f"continues names {self.continues[:8]}: only your own run, or an ended {role or 'agent'} of your conversation, is yours to hand off"
            if (elsewhere := own_chain.not_shared(caller.run_id, predecessor)) is not None:
                return f"continues names {self.continues[:8]}, which {elsewhere}: start a new one without it"
        if self.for_run is not None and own_chain.route(caller.run_id, self.for_run) is not None:
            return f"for_run names {self.for_run[:8]}, which works for others too, and you are held to one folder: start it for your own work, without for_run"
        if self.for_run is not None and self.for_run not in here:
            target = reg.get_run(self.for_run)
            if target is None or (target.run_id not in caller.askers and caller.run_id not in target.askers):
                return f"for_run names {self.for_run[:8]}: outside your conversation, it neither asked you nor works for you"
        return None

    def _nested_coordinator(self) -> str | None:
        """Why a coordinator role (`agent_turn_reviews.coordinators`) an agent run asks for (`asker`) may not
        start inside that run's conversation: a coordinator heads a conversation, and one nested in it lists a second
        coordinator among its agents (owner 2026-10-27 « Why is there another Coordinator in your list of agents ? »: 25
        probe runs had joined conversations so). Taking over its own role's work (`taking_over`) and the person's own
        spawn pass; None then."""
        role = self._role_name()
        if role not in Config().agent_turn_reviews.coordinators or self.asker.run_id is None or self.taking_over() is not None:
            return None
        return (f"{role} heads a conversation of its own, never one inside yours: to try it as the person would, spawn it with "
                f"{UserPaths.AGENTS_OVERRIDE} set to a probe folder, which keeps it out of the person's runs; to hand your own work "
                "on, name the run it continues")

    def _maker(self) -> str | None:
        """Whose work a critic it starts judges (`CriticRounds.maker_of`): a maker's own critic children are rounds on its work
        (2026-12-09: an app-engineer's six critic children, one `--for` itself, read 1 of 3 and the deploy queue refused its at-cap
        fixes), a coordinator's naming no maker are its own."""
        return CriticRounds.here().maker_of(self._role_name(), for_run=self.for_run, asker=self._asker())

    def _asker(self) -> str | None:
        """The run asking this spawn: the one its entry read (`asker`, which no flag changes), else its parent when that
        is a run here; None for the person."""
        return self.asker.run_id or (self.parent_run_id if self.parent_run_id and reg.get_run(self.parent_run_id) else None)

    def _foreign(self, run_id: str) -> str | None:
        """Why run `run_id` (its parent, the run it continues) works for another project than the run asking this spawn
        (`asker`: never the parent it names, which a caller picks), else than its parent, else than its
        folder (`relations.foreign_project`); None when one project, or `cross_project` (the person's own act)."""
        if self.cross_project:
            return None
        return relations.foreign_project(self.asker.run_id or self.parent_run_id, run_id, here=relations.folder_project(self.cwd))

    def _foreign_folder(self) -> str | None:
        """Why its folder (`cwd`) is another project's than its conversation's (`relations.project`): one conversation
        works for one project, the repository its first coordinator started in (owner 2026-10-19); None when it is that
        project's, in no repository (a scratch folder), started by no run (a conversation of its own), or
        `cross_project` (the person's own act). A conversation whose first coordinator started in no repository (the
        home folder) works for none."""
        if self.cross_project or self.parent_run_id is None or relations.repository(Path(self.cwd).expanduser().resolve()) is None:
            return None
        here, there = relations.project(self.parent_run_id), relations.folder_project(self.cwd)
        if here is None or there is None or here == there or relations.repository(here) is None:   # a conversation started in no repository is no project's
            return None
        return (f"{self.cwd} is in project {there.name}, and this conversation works for project {here.name}: one conversation "
                f"works for one project; start {there.name}'s work from a conversation of {there.name}")

    def taking_over(self) -> reg.AgentRun | None:
        """The run it takes over from (`relations.succeed`): the one it `continues`, else an ended run of its role under
        its parent whose context filled (`_outgrown`), else its parent itself, of its role and outgrown
        (`relations.outgrown`): a compacted run hands off by spawning its role, `--continues` named or not. Decided
        here, once, and said to the caller (`takeover_sentence`); the records never flip it later."""
        if self.continues is not None:
            return reg.get_run(self.continues)
        if (peer := self._outgrown()) is not None or self.helper:
            return peer
        parent = reg.get_run(self.parent_run_id) if self.parent_run_id else None
        role = self._role_name()
        return parent if parent is not None and parent.plays(role) and parent.taken_by is None \
            and relations.outgrown(parent) else None

    def takeover_sentence(self, predecessor: reg.AgentRun | None, run_id: str) -> str:
        """What the caller is told when run `run_id` took over from `predecessor` (`taking_over`); "" when it took over nothing."""
        if predecessor is None or relations.live(predecessor.run_id) != run_id:
            return ""
        whose = "your work" if predecessor.run_id == self.parent_run_id else f"from {relations.tag(predecessor.run_id)}"
        keep = " (spawn it as a helper to keep it reporting to you)" if predecessor.run_id == self.parent_run_id else ""
        return (f"{relations.tag(run_id)} takes over {whose} (context outgrown){keep}: what is sent or handed back to "
                f"{relations.tag(predecessor.run_id)} now reaches it.")

    def _outgrown(self) -> reg.AgentRun | None:
        """The newest run of its role under its parent that outgrew its context (`relations.outgrown`), not at work and
        not taken over yet: the one it takes over from. One merely full is not handed the task (`_misfit`) yet keeps its
        asks: its CLI compacts it on its next turn."""
        role = self._role_name()
        return next((peer for peer in self._conversation(role)
                     if peer.parent_run_id == self.parent_run_id
                     and peer.taken_by is None and relations.outgrown(peer) and not self._busy(peer)), None)

    def _project(self) -> Path | None:
        """The project it works for: its conversation's (`relations.project`), else its folder's."""
        return relations.project(self.parent_run_id) if self.parent_run_id is not None else relations.folder_project(self.cwd)

    def relation(self) -> tuple[str, AgentRelation | None] | None:
        """Its role and the relation its call runs under (`Policy.relation`, from its `asker`), None for the relation when
        its asker may not call that role; None when it names no role."""
        if (resolved := self._role()) is None:
            return None
        policy, role, _ = resolved
        relation = policy.relation(role, self.asker.role, person=self.asker.person)
        if relation is None and self.holder:
            relation = policy.relations[role][0]
        return role, relation

    def taken_over(self) -> frozenset[str]:
        """The run it takes over (`taking_over`), read before the line's lock (it reads run records under their own
        lock): that run never counts against its relation."""
        return frozenset({predecessor.run_id}) if (predecessor := self.taking_over()) is not None else frozenset()

    def relation_refusal(self, places: Sequence[Place], gone: frozenset[str] = frozenset()) -> str | None:
        """Why the relation its call runs under (`relation`; owner 2026-11-08 « the deployer is unique, that, uh, only, it
        can only be called once. A bit like a database relationship ») refuses it, the other spawns in line being `places`:
        its asker's role is not among the role's callers; the role names its callers and a run of it is already above its
        caller (`_asked_back`); the role keeps one run (`AgentRelation.keeps_one`) and one is at
        work or in line, other than the run it takes over; its caller already has `max_live` runs of the role at work or in
        line, `gone` (`taken_over`) aside. Asked where it takes its place (`SpawnLine.enter`) and again when a waiting place
        starts (`SpawnLine._turn`), each time under the line's lock, reading no record under its own lock there
        (`_seen_busy`): two spawns asked together never both pass. None: it may start."""
        if (found := self.relation()) is None:
            return None
        role, relation = found
        if relation is None:
            resolved = self._role()
            callers = ", ".join(sorted(relation.caller for relation in resolved[0].relations.get(role, ()))) if resolved else ""
            return f"{self.asker.said()} may not call {role}: its callers are {callers or 'nobody'}; ask one of them to"
        if (asked_back := self._asked_back(role, relation, gone)) is not None:
            return asked_back
        lined = [place for place in places if place.spawn is not None and place.state != "failed" and place.role == role]
        if relation.keeps_one:
            here = self._project()
            live = {run.run_id for run in self._peers(role, relation.callees) if run.run_id not in gone and self._seen_busy(run)}
            live |= {place.run_id for place in lined if relation.callees == "one" or place.spawn._project() == here}
            if live:
                scope = "on this PC" if relation.callees == "one" else "per project"
                return (f"{role} keeps one run {scope} ({relation.kind}), and {', '.join(sorted(reg.short_id(run_id) for run_id in live))} "
                        f"is at work or waiting to start: a second never starts beside it; send it your task (agent_send) or wait for it")
        if relation.max_live is not None and self.parent_run_id is not None:
            mine = {run.run_id for run in self._conversation(role)
                    if run.parent_run_id == self.parent_run_id and run.run_id not in gone and self._seen_busy(run)}
            mine |= {place.run_id for place in lined if place.parent_run_id == self.parent_run_id}
            if len(mine) >= relation.max_live:
                return (f"{self.asker.said()} may run {relation.max_live} {role} at once ({relation.kind}), and "
                        f"{', '.join(sorted(reg.short_id(run_id) for run_id in mine))} are at work or waiting to start: send one "
                        "of them your task (agent_send) or wait for one to finish")
        return None

    def _asked_back(self, role: str, relation: AgentRelation, gone: frozenset[str]) -> str | None:
        """Why a role that names its callers is not started below a run of its own: two roles naming each other (directors
        asking each other) would call back and forth without end, a waiting run giving its place back. Its caller itself
        may be of that role (a helper); `gone` (`taken_over`) aside. None: none is above."""
        if relation.caller == AgentRelation.EVERY or self.parent_run_id is None:
            return None
        above = next((run_id for run_id in reg.ancestors(self.parent_run_id)[1:]
                      if run_id not in gone and (run := reg.get_run(run_id)) is not None and run.plays(role)), None)
        return None if above is None else (f"{role} already works above you ({reg.short_id(above)}): a second is never started below it; "
                                           "ask that run (agent_send), or say it in your report")

    def light(self, resolved: tuple[Policy, str, AgentRevisionRef | None] | None) -> bool:
        """Whether it would run light (`light`), its role `resolved` (`_role`): it then starts without a place. Its provider is
        ranked at start: one not serving exactly its tools records none (`AgentRun.served_tools`) and takes a place from then."""
        if resolved is None:
            return False
        if resolved[1] in PLACE_RULES.direction_roles:
            return True
        try:
            return light(tools_of(resolved[0], resolved[1], self.community is not None), self.denied_tools)
        except ModelUnavailable:
            return False

    def _role_name(self) -> str | None:
        """The role it would run as (`_role`), else the agent it names."""
        return resolved[1] if (resolved := self._role()) is not None else self.agent

    def _role(self) -> tuple[Policy, str, AgentRevisionRef | None] | None:
        """The policy, role and revision it would run as (`run.resolve_role`, as its start resolves them); None
        when it names no role or cannot be resolved (its start then refuses it itself)."""
        if self.agent is None and self.agent_ref is None and self.delegate is None:
            return None
        try:
            return resolve_role(load_policy(), self.agent, reference=self.agent_ref, parent=self.parent_run_id, delegate=self.delegate)
        except (ModelUnavailable, PolicyError, ValueError):
            return None

    def _misfit(self, run: reg.AgentRun, policy: Policy, revision: AgentRevisionRef | None) -> str | None:
        """Why `run` (a peer of its role, `_peers`: one run of the role at a time) cannot take this spawn's task as its
        next turn; None when it can. Busy (`_busy`), it fits, queued behind its turn whatever its revision or context;
        the wake finding it idle and unfit starts a fresh one.
        Its `name` and `model` are not compared: a label (the continued run keeps its own) and a request the role's
        policy overrides, at a start as at a continuation. Nor its role's revision: the turn handed to it runs on the
        spawn's (`agent_queue.MessageTurn.agent_ref`), within the permissions the run was started with.
        `queue_message(only_if_idle=True)` re-reads "is working" under the run's lock."""
        if reg.held(run):
            return "was stopped: only a person starts it again"
        busy = self._busy(run)
        if not busy and run.status not in relations.REUSABLE:
            return "is working"
        if (elsewhere := own_chain.not_shared(self.parent_run_id, run)) is not None:
            return elsewhere
        if run.replaced_by is not None:
            return f"was refused at launch, relaunched as {run.replaced_by.run_id[:8]}"
        if run.taken_by is not None:
            return f"was taken over by {run.taken_by[:8]}"
        if not busy and not reg.model_spoke_in(run.run_id):
            return "never got a first turn"
        if not busy and revision is not None and (run.agent_ref is None or run.agent_ref.id != revision.id):
            return "runs another agent of that name"
        if not busy and (full := relations.too_full_for_a_task(run)):
            return full
        if self.provider is not None and run.provider != self.provider:
            return f"runs on {run.provider}"
        # The run records the permission it got: never a wider run than this spawn would get, e.g. one a person started unrestricted.
        if run.permission_mode != effective_permission_mode(self.permission_mode, self.provider_modes, policy, run.provider):
            return f"was given {run.permission_mode or 'the default'} permissions"
        # Its session stays in its own folder: another one it reads, and writes there only when its permission reaches it.
        if not self._within(run) and provider_for(run.provider).touch_of(run.permission_mode) not in (TouchScope.READ_ONLY, TouchScope.FULL_ACCESS):
            return "works in another folder it may not write in"
        if set(self.denied_tools) != set(run.denied_tools or ()) or self.image_paths or self.profile or self.fence is not None:
            return "was started with other tools, images, profile or fence"
        return messaging.check_deliverable(run.run_id)[1]

    @staticmethod
    def _busy(run: reg.AgentRun) -> bool:
        """At work on a turn, or a turn queued for it."""
        return run.working() or any(item.state in {"pending", "running"} for item in agent_queue.items(run.run_id))

    @staticmethod
    def _seen_busy(run: reg.AgentRun) -> bool:
        """`_busy` read without the run's record lock (`agent_queue.items_seen`): under the line's lock, where a run's
        dispatcher holding its record lock waits for that line to start the queued turn (2026-11-08: a relation check
        taking the record lock there left both waiting)."""
        return run.working() or any(item.state in {"pending", "running"} for item in agent_queue.items_seen(run.run_id))

    def _peers(self, role: str, callees: AgentCallees = "many") -> list[reg.AgentRun]:
        """The runs of `role` its task may go to: every one on this PC (`one`), every one working for its project
        (`per_project`, `relations.project`), else its conversation's (`single`); never its caller or a run above it."""
        if callees == "many":
            return self._conversation(role)
        above = set(reg.ancestors(self.parent_run_id)) if self.parent_run_id is not None else set()
        runs = reg.current_runs(lambda run: run.plays(role) and run.run_id not in above)
        if callees == "one":
            return runs
        here = relations.project(self.parent_run_id) if self.parent_run_id is not None else relations.folder_project(self.cwd)
        return [] if here is None else [run for run in runs if relations.project(run.run_id) == here]

    def forget_peers(self, keep: str) -> list[str]:
        """`single`: every other run of its role in its conversation, none busy (`_busy`), forgotten (`reg.forget`); their ids."""
        if not self.single or (resolved := self._role()) is None:
            return []
        return [run.run_id for run in self._peers(resolved[1]) if run.run_id != keep and not self._busy(run)
                and own_chain.not_shared(self.parent_run_id, run) is None and reg.forget(run.run_id)]

    def _within(self, run: reg.AgentRun) -> bool:
        """Whether this spawn's folder is `run`'s own or inside it."""
        return Path(self.cwd).resolve().is_relative_to(Path(run.cwd or ".").resolve())

    def _conversation(self, role: str) -> list[reg.AgentRun]:
        """The runs of `role` in this spawn's conversation: its caller's launch tree (`reg.conversation_of`) — a PC's web
        conversations share one session id —, else its session's; never its caller or a run above it."""
        if self.parent_run_id is None:
            return reg.current_runs(lambda run: run.session_id == self.session_id and run.plays(role)) if self.session_id is not None else []
        above = reg.ancestors(self.parent_run_id)
        return [run for run in reg.trees(frozenset({above[-1]})) if run.plays(role) and run.run_id not in above]

    def _brief(self, run: reg.AgentRun) -> str:
        """The task as `run` takes it: a run of another folder is told this task's."""
        return self.task if Path(run.cwd or ".").resolve() == Path(self.cwd).resolve() else \
            f"Work in {self.cwd} for this task (your session started in {run.cwd}).\n\n{self.task}"

    def _above(self) -> tuple[str, ...]:
        """Its caller and the runs above it: a task names them without being about them."""
        return tuple(reg.ancestors(self.parent_run_id)) if self.parent_run_id is not None else ()

    def _about(self, *texts: str, but: Sequence[str] = (), notes: bool = False) -> frozenset[str]:
        return subject(texts, Path(self.cwd).resolve(), but=but, notes=notes)

    def _fresh_for(self, run: reg.AgentRun, about: frozenset[str], first_look: bool) -> tuple[str | None, str]:
        """Why an agent beside `run`, idle and with room, takes this task `about` something, None when `run` does; and, then, what says so.
        A check that has not read the work leaves it a first look; a maker that worked on other files leaves them alone. What `run` did: the
        tasks it was given, what its calls touched, and itself (a task on « your run <id> » is its own)."""
        given = [run.task, *(message.text for message in reg.read_messages(run.run_id) if message.to_run == run.run_id)]
        touched = [event.tool_input for event in reg.events_from(run.run_id, 0) if event.kind == "tool"] if about else []
        done = self._about(*given, notes=True) | self._about(*touched) | {run.run_id[:8]}
        if shared := about & done:
            return None, f"it has worked on {', '.join(sorted(shared)[:3])}"
        named = ", ".join(sorted(about)[:3])
        if first_look:
            return f"has not read this work ({named or 'none named'}): a first look is another agent's", ""
        return (f"worked on other files than this task's ({named})", "") if about else (None, "the task names no other work")

    def _continued(self, run: reg.AgentRun, delivery: messaging.Delivery, doubt: str = "", *, keeps_one: bool, not_fresh: str = "", word: str = "") -> "Continued":
        """`run` took this spawn's task as its next turn: its record says THAT task from now on, under this call's title
        (`registry.task_taken`) — a reader must never be shown the task it was first launched with. `word`: the id of the
        message that handed it."""
        if self.ask is not None:
            self.ask.gather(run.run_id, self.asker)
        return Continued(run=reg.task_taken(run.run_id, self.task, self.title, word) or run, delivery=delivery, doubt=doubt, keeps_one=keeps_one, not_fresh=not_fresh)

    def hand_over(self, *, sender: str | None = None) -> Continued | StartNew:
        """Where its task goes, by the relation its call runs under (`Policy.relation`; owner 2026-11-03 « we should be able
        to call as many "ingenieur backend" and other agents as we want », 2026-11-08 « one to many, many to one, et cetera,
        many to many », 2026-12-27 « we should re-use conversations as much as possible »): `N-1` gives it to
        the role's run on this PC / of its project (`_peers`), whatever conversation started it, as its next turn
        (`messaging.deliver_message`: its own session, everything it did still in context) — one at work first, the task
        queued behind its turn; `N-N`, and a `single` spawn, do so within its conversation; `1-N` within its conversation too, to an
        idle one: one at work is never waited for, a second starts beside it (2026-12-27, a day's 97 starts replayed: waiting spared one
        start and held work back 749 minutes in all), and a check (`Policy.is_check`) reads again only what it read: a first look is another
        agent's, and a verdict stays the last word of the run that gave it. Its caller's own child first,
        then the latest to finish; one whose turn would not start is passed over unless its agent may have read the task
        (then kept, the doubt said: never run twice). A run started on another revision of the role takes it on the spawn's
        revision. Every peer busy-and-unfit or unfit: start new, and why (a role keeping one run refuses that start at the
        line, `relation_refusal`). `continues`, a caller whose own context is full handing its work on (`taking_over`), a call its relation refuses, one its server named (`holder`: a run of its own) and the person's
        own `fresh` start new here; an agent's `fresh` does for a reason read here (`_fresh_for`). Blocks up to
        `messaging.wait_for_start`'s timeout per run tried. `sender`: the run the task is said to come from, its report going to it; None:
        the one asking."""
        if (resolved := self._role()) is None:
            return StartNew()
        policy, role, revision = resolved
        relation = policy.relation(role, self.asker.role, person=self.asker.person)
        if relation is None or self.continues or self.holder or (self.fresh and self.asker.person):
            return StartNew()
        if self.parent_run_id is not None and (full := self.taking_over()) is not None and full.run_id == self.parent_run_id:
            return StartNew()
        peers = self._peers(role, relation.callees)
        waits = (relation.callers == "many" or self.single) and not self.fresh
        first_look = policy.is_check(role) and (self.fresh or relation.callers == "one") and not self.single
        # The role's own run, picked by its relation rather than by an id the caller names: reached across conversations.
        across = relation.keeps_one
        misfits = {run.run_id: self._misfit(run, policy, revision) for run in peers}
        if not waits:
            misfits |= {run.run_id: "is at work" for run in peers if misfits[run.run_id] is None and self._busy(run)}
        known: dict[str, str] = {}
        if self.fresh or first_look:
            about = self._about(self.task, but=(*self._above(), self.session_id or ""), notes=True)
            for run in (run for run in peers if misfits[run.run_id] is None):
                misfits[run.run_id], known[run.run_id] = self._fresh_for(run, about, first_look)
        why = [f"{run_id[:8]} {said}" for run_id, said in misfits.items() if said]
        fit = [run for run in peers if misfits[run.run_id] is None]
        # A titled call names its message: its record keeps the title for it (`AgentRun.titles`).
        turn, word = agent_queue.MessageTurn(agent_ref=revision), f"{BESIDE}{uuid.uuid4().hex}" if self.yields else uuid.uuid4().hex if self.title else None
        # A fit one at work takes it as its next turn, never another started beside it.
        for run in sorted((run for run in fit if self._busy(run)), key=lambda run: run.started_at or 0, reverse=True):
            delivery = messaging.deliver_message(run.run_id, self._brief(run), only_if_idle=False, turn=turn, sender=sender, message_id=word,
                                                 for_run=self.for_run, across_conversations=across)
            if delivery.state != "error":
                return self._continued(run, delivery, keeps_one=relation.keeps_one, word=word or "")
            why.append(f"{run.run_id[:8]} {delivery.text.removeprefix('ERROR: ')}")
        fit = [run for run in fit if not self._busy(run)]
        for run in sorted(fit, key=lambda run: (run.parent_run_id == self.parent_run_id, run.finished_at or run.started_at), reverse=True):
            delivery = messaging.deliver_message(run.run_id, self._brief(run), only_if_idle=True, turn=turn, sender=sender, message_id=word,
                                                 for_run=self.for_run, across_conversations=across)
            refused = delivery.text if delivery.state == "error" else messaging.wait_for_start(delivery)
            if refused is None or messaging.read_by_agent(delivery):
                reg.take_over_refused(run, parent=self.parent_run_id, at=time.time())  # the launch of its role refused before it
                return self._continued(run, delivery, doubt=refused or "", keeps_one=relation.keeps_one, not_fresh=known.get(run.run_id, "") if self.fresh else "", word=word or "")
            why.append(f"{run.run_id[:8]} {refused.removeprefix('ERROR: ')}")
        return StartNew(why=f"{role} already here, not continued: {'; '.join(why)}" if peers else "")



class RelationRefused(ValueError):
    """A spawn its relation refuses (`Spawn.relation_refusal`): the sentence says why and what to do instead."""


class Continued(BaseModel):
    """A spawn's task given to the agent of its conversation already holding the role (`Spawn.hand_over`)."""

    model_config = ConfigDict(frozen=True)

    run: reg.AgentRun
    delivery: messaging.Delivery
    #: Its turn did not start cleanly, yet its agent may have read the task (`messaging.read_by_agent`): said, never run twice.
    doubt: str = ""
    keeps_one: bool = False
    #: Why the `fresh` asked was not granted; "" when none was.
    not_fresh: str = ""

    def sentence(self) -> str:
        doubt = f" Its turn may not have gone through: {self.doubt}; agent_events tells, resend to it if not." if self.doubt else ""
        return (f"Continued [{self.run.name}] — run_id={self.run.run_id}: the {self.run.agent} already here{' (its role keeps one run at a time)' if self.keeps_one else ''} "
                f"takes the task as its next turn, with everything it did still in context ({self.delivery.text}).{doubt}"
                + (f" Not started fresh: it is idle, has room, and {self.not_fresh}." if self.not_fresh else ""))


class StartNew(BaseModel):
    """A spawn no agent of its conversation took (`Spawn.hand_over`): `why`, "" when none of its role was here."""

    model_config = ConfigDict(frozen=True)

    why: str = ""

    def note(self) -> str:
        """Said after the new run's own message: why the agents of its role here did not take it."""
        return f"\n{self.why}" if self.why else ""


class Held(BaseModel):
    """An entry of a shared list (`_listed`) that lasts while the process holding it does."""

    model_config = ConfigDict(extra="ignore")

    #: The process holding it and when that process started: an entry whose holder is gone is nobody's.
    holder: int
    holder_started: int | None
    #: The entry as another build of galaius wrote it, when this one cannot read it: written back untouched (`stored`).
    raw: dict[str, object] | None = Field(default=None, exclude=True)

    def stored(self) -> dict[str, object]:
        return self.model_dump(mode="json") if self.raw is None else self.raw

    def held(self) -> bool:
        return self.holder_started is not None and process_started(self.holder) == self.holder_started and not process_exited(self.holder)

    @classmethod
    def read(cls, raw: object) -> Self | None:
        """One stored entry; one this build cannot read is `unreadable`'s."""
        try:
            return cls.model_validate(raw)
        except ValidationError as error:
            return cls.unreadable(raw, error)

    @classmethod
    def unreadable(cls, raw: object, error: Exception) -> Self | None:
        """What an entry this build cannot read becomes: dropped."""
        return None


H = TypeVar("H", bound=Held)


@contextmanager
def _listed(name: str, kind: type[H]) -> Iterator[list[H]]:
    """Shared state `name` (`registry.shared_state`), a list of `kind`, for the block to change in place; written back
    after it, all under its lock. Never refuses: unreadable state reads as an empty list (kept aside), an unreadable
    entry as `kind.read` says."""
    with reg.shared_state(name) as (raw, replace, keep_aside):
        try:
            listed = _entries(raw, kind)
        except ValueError as error:
            keep_aside()
            logger.warning("%s unreadable, kept aside and started over: %s", name, error)
            listed = []
        before = [entry.stored() for entry in listed]
        yield listed
        after = [entry.stored() for entry in listed]
        if after != before:
            replace(json.dumps(after, ensure_ascii=False).encode())


def _entries(raw: bytes | None, kind: type[H]) -> list[H]:
    """State bytes as a list of `kind`, an entry it cannot read as `kind.read` says; ValueError when not JSON."""
    entries = json.loads(raw) if raw else []
    return [read for entry in (entries if isinstance(entries, list) else []) if (read := kind.read(entry)) is not None]


def _seen(name: str, kind: type[H]) -> list[H]:
    """Shared state `name` as `_listed` reads it, without its lock and never written back (`reg.shared_state_seen`)."""
    try:
        return _entries(reg.shared_state_seen(name), kind)
    except ValueError:
        return []


class Place(Held):
    """One run in the line. `starting`: admitted, its process not on record yet; `waiting`: held by its waiter;
    `failed`: it will not start (`said` why). A resumed turn (`spawn` None) is only ever `starting`. Its holder: the
    process that asked, then its waiter; a resume's dispatcher (`SpawnLine._prune`)."""

    run_id: str
    asked_at: float
    state: Literal["starting", "waiting", "failed"]
    parent_run_id: str | None = None
    spawn: Spawn | None = None
    #: The role its spawn runs as (`Spawn._role_name`), read once as it takes its place, outside the line's lock.
    role: str | None = None
    #: `failed`: why. `waiting`: why it may not start now (`Hold.line`), "" when it only waits for a place.
    said: str = ""
    #: A spawn held at launch (`admission.Paused`): every login it could run on, each paused; it waits until one lifts.
    holds: tuple[Hold, ...] = ()
    #: `failed` because its holder went away (`SpawnLine._prune`): nobody was told, the asking run reads it from
    #: `SpawnLine.report_lost`; `told`: it did, once.
    lost: bool = False
    told: bool = False
    #: Its asker was told it has waited past `Config.agent_pause_notice_minutes` (`SpawnLine.report_slow`), once.
    warned: bool = False
    #: The person whose conversation it is was told of the wait (`SpawnLine.tell_held`), or had been shortly before.
    owner_told: bool = Field(default=False, exclude_if=lambda value: not value)
    #: How many times its holder went away and it was put back in line, in its place, for `SpawnLine.revive` to hold again.
    revivals: int = 0
    #: The runs up its asking chain (`lineage`), read once as it takes its place, outside the line's lock: a priority
    #: naming any of them puts it ahead (`RunPriorities`), so a critic or a deployer serving a run he wants first goes too.
    lineage: tuple[str, ...] = ()
    #: Nothing but a word asked beside its caller's work (`Spawn.yields`, or a run every message waiting of which is one: `BESIDE`): everything
    #: else goes ahead of it for `OVERTAKE_SECONDS`, and it leaves that work the place its caller shares. Read again at every look: work given
    #: meanwhile ends it.
    yields: bool = Field(default=False, exclude_if=lambda value: not value)
    #: A resumed turn's folder (a spawn's is its own): which project it works for (`works_for`).
    folder: str = Field(default="", exclude_if=lambda value: not value)
    #: Of a project that goes last here, as of the last look (`SpawnLine._gives_way`): every place that does not starts before it.
    gives_way: bool = Field(default=False, exclude_if=lambda value: not value)

    #: Its holder knows that a conversation left out goes first (`SpawnLine._left_out`): one held by an older galaius keeps its rank. It
    #: would wait on another head, which waits on it: 2026-12-29, an update under a full line, no start for six minutes, three places free.
    knows_turns: bool = Field(default=False, exclude_if=lambda value: not value)
    #: Its holder knows that a place past the bound goes first (`SpawnLine._overdue`), for the same reason; set at its holder's own look.
    knows_bound: bool = Field(default=False, exclude_if=lambda value: not value)
    #: When its asker was told it will not start; 0: not yet.
    told_at: float = Field(default=0.0, exclude_if=lambda value: not value)

    def works_for(self, projects: frozenset[str]) -> bool:
        """Whether its folder has one of these names or is inside a folder that has (a worktree kept under its project's)."""
        return not projects.isdisjoint(Path(self.spawn.cwd if self.spawn is not None else self.folder).parts)

    def held_for_memory(self) -> bool:
        """Held by the agents' memory alone."""
        return self.state == "waiting" and bool(self.holds) and all(hold.reason == "memory" for hold in self.holds)

    def behind(self, places: Sequence[Place]) -> bool:
        """Whether it gives way to a place of `places` waiting for a place."""
        return self.gives_way and any(other.queued() and not other.gives_way for other in places)

    def shared_with(self) -> str | None:
        """The run whose place it may share, or take back while that run waits; None: a free one, at its turn."""
        return None if self.yields else self.parent_run_id

    def queued(self) -> bool:
        """Waiting for a place only: one held (`said`) waits on its cause, never ahead of the line."""
        return self.state == "waiting" and not self.said

    def asked(self) -> bool:
        """A spawn someone asked for (every place but a resumed turn's): one `agents list` shows until it starts."""
        return self.spawn is not None or self.state == "failed"

    def label(self) -> str:
        return (self.spawn.name or self.spawn.agent or "-") if self.spawn is not None else "-"

    @property
    def ref(self) -> str:
        """What names it while it has no record (`overflow.Unstarted`): the id its run will have."""
        return self.run_id

    def awaited(self) -> str:
        """It, as the run waiting on it reads it in a card, a list or a refusal."""
        return f"{reg.short_id(self.run_id)} {self.label()}, in line"

    def served(self) -> tuple[str, ...]:
        """The runs a priority of whose puts this place ahead: its own, the run that asked it, the run it is for, the run
        it takes over from, and those up their chain (`lineage`)."""
        spawn = self.spawn
        runs = (self.run_id, self.parent_run_id, *((spawn.for_run, spawn.continues) if spawn is not None else ()), *self.lineage)
        return tuple(dict.fromkeys(run for run in runs if run))

    def under_way(self) -> bool:
        """Work already under way: a resumed turn, or a spawn a run asked (its own child) rather than a new ask."""
        return self.spawn is None or self.parent_run_id is not None

    def overtakes(self, other: Place, now: float) -> bool:
        """Whether this place goes in ahead of `other`, queued (`SpawnLine._rank`): only a new ask ahead of another
        conversation's new ask, and anything ahead of a word that `yields`; never ahead of one waiting past `OVERTAKE_SECONDS`. Work under way (a resumed turn, a
        run's child) passes nothing queued before it, nor is it passed. Between one that gives way and one that does not, that alone decides."""
        if self.gives_way != other.gives_way:
            return other.gives_way
        if now - other.asked_at >= OVERTAKE_SECONDS or self.yields:
            return False
        if other.yields:
            return True
        if other.under_way() or self.under_way():
            return False
        mine, theirs = (self.spawn.session_id if self.spawn else None), (other.spawn.session_id if other.spawn else None)
        return mine is not None and theirs is not None and mine != theirs

    @classmethod
    def unreadable(cls, raw: object, error: Exception) -> Place | None:
        """Shown as failed under its run id (None: it has none), and written back as it was (`raw`): another build, before or
        after an update, holds it and reads it (2026-12-21: two spawns lost to waiters of the build before)."""
        run_id = raw.get("run_id") if isinstance(raw, dict) else None
        if not isinstance(run_id, str):
            return None
        asked, holder, holder_started = raw.get("asked_at"), raw.get("holder"), raw.get("holder_started")
        return cls(run_id=run_id, asked_at=asked if isinstance(asked, (int, float)) else time.time(), state="failed", raw=raw,
                   holder=holder if isinstance(holder, int) else 0, holder_started=holder_started if isinstance(holder_started, int) else None,
                   said=f"its place in line is unreadable by this galaius ({type(error).__name__}); spawn it again")


def lineage(*runs: str | None) -> tuple[str, ...]:
    """`runs` and the runs that asked them, up to `LINEAGE_DEPTH` each (`AgentRun.parent_run_id`, `asked_by`), read
    from their records."""
    found: dict[str, None] = {}
    frontier = [run for run in runs if run]
    for _ in range(LINEAGE_DEPTH):
        frontier = [run for run in frontier if run not in found]
        if not frontier:
            break
        found.update(dict.fromkeys(frontier))
        records = [reg.get_run(run) for run in frontier]
        frontier = [up for record in records if record is not None for up in (record.parent_run_id, *record.asked_by) if up]
    return tuple(found)


class RunPriority(BaseModel):
    """One run the person wants started first: `rank` compared highest first, number by number; `why` in its place's line."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    rank: tuple[float, ...] = Field(min_length=1, max_length=8)
    why: str = Field(default="", max_length=300)


class RunPriorities(BaseModel):
    """`PRIORITY_STATE`: run id, or its first 8 characters, -> its `RunPriority`, written whole by whoever keeps the
    person's priorities (an asks ledger naming the runs working on his asks). A place waiting for a place takes the
    highest one of the runs it serves (`Place.served`); unreadable or absent: none, the stored order stands."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    runs: dict[str, RunPriority] = Field(default_factory=dict)

    @classmethod
    def seen(cls) -> RunPriorities:
        raw = reg.shared_state_seen(PRIORITY_STATE)
        try:
            return cls.model_validate_json(raw) if raw else cls()
        except ValueError as error:
            logger.warning("%s unreadable, no priority taken: %s", PRIORITY_STATE, error)
            return cls()

    def of(self, place: Place) -> RunPriority | None:
        given = (self.runs.get(run) or self.runs.get(run[:8]) for run in place.served())
        return max((priority for priority in given if priority is not None), key=lambda priority: priority.rank, default=None)

    def order(self, places: list[Place], first: Sequence[str] = ()) -> list[Place]:
        """`places`, those waiting for a place (`Place.queued`) re-sorted among their own slots: the runs `first` names, in its order,
        the ones that give way last, and among each a prioritized one first, highest rank first; equal ranks, and the places no
        priority names, keep their stored order. Every other place stays where it stands."""
        if not first and not self.runs and not any(place.gives_way for place in places):
            return places
        slots = [index for index, place in enumerate(places) if place.queued()]

        def key(place: Place) -> tuple[bool, int, int, tuple[float, ...]]:
            turn = first.index(place.run_id) if place.run_id in first else len(first)
            priority = self.of(place)
            return (place.gives_way, turn, 1, ()) if priority is None else (place.gives_way, turn, 0, tuple(-number for number in priority.rank))

        ordered = list(places)
        for slot, place in zip(slots, sorted((places[slot] for slot in slots), key=key), strict=True):
            ordered[slot] = place
        return ordered


class Aside(Held):
    """Run `run_id` at work here, its place given back while it only waits on its agents (`SpawnLine.aside`), held by
    the process waiting."""

    run_id: str
    since: float
    #: The runs it waits on (`agents wait`); empty: a wait naming none (a deploy's).
    waits_on: list[str] = Field(default_factory=list)
    #: When its run began waiting: `since`, or an earlier wait's start when this one followed it within
    #: `SpawnLine.waiting_gap_seconds` (a loop of `agents wait` calls is one wait). None: an entry of an older galaius.
    waiting_since: float | None = None
    #: When its wait ended; None while it lasts. Kept `SpawnLine.waiting_gap_seconds` for a next wait to carry on.
    left_at: float | None = None

    def stands_aside(self, run: reg.AgentRun) -> bool:
        """Still aside: held, and its agent wrote nothing since (past `ASIDE_GRACE_SECONDS`): one that writes waits in the
        background and is at work. Its CLI saying the call it waits in still runs is not the agent writing (`reg.agent_wrote_at`)."""
        return self.left_at is None and self.held() and (reg.agent_wrote_at(run) or 0.0) <= self.since + ASIDE_GRACE_SECONDS

    def waited(self, now: float) -> float:
        """Seconds its run has waited, back-to-back waits counted as one."""
        return now - (self.waiting_since or self.since)

    def said(self, now: float) -> str:
        """Its run list line once flagged (`SpawnLine.waiting_said`): « attend 83da9bab depuis 14 min », naming the runs
        it waits on still to end (one not on record yet is still in line)."""
        pending = [reg.short_id(run_id) for run_id in self.waits_on if (run := reg.get_run(run_id)) is None or run.finished_at is None]
        more = f" +{len(pending) - WAITED_NAMED_MAX}" if len(pending) > WAITED_NAMED_MAX else ""
        return f"attend {', '.join(pending[:WAITED_NAMED_MAX]) + more or ITS_AGENTS} depuis {self.waited(now) / 60:.0f} min"


class Load(BaseModel):
    """What works here against the limit: runs, the places they take (`AtWork.load`), and the places the runs set aside gave back."""

    model_config = ConfigDict(frozen=True)

    runs: int
    places: int
    limit: int
    aside: int = 0

    @property
    def full(self) -> bool:
        return self.places >= self.limit


class Admission(BaseModel):
    """A spawn's answer: its run id, and how many wait before it (None: it starts now)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    ahead: int | None
    load: Load
    #: Why it may not start now beyond a place (`Hold.line`); "" when it only waits for one.
    held: str = ""

    def sentence(self) -> str:
        """« en file : 2 avant elle (8 agents au travail sur ce PC, 6 places prises sur 6) »; "" when it starts now."""
        if self.ahead is None:
            return ""
        if self.held:
            return self.held
        aside = f", {self.load.aside} rendue{'s' if self.load.aside > 1 else ''} par des runs qui attendent leurs agents" if self.load.aside else ""
        return (f"en file : {self.ahead} avant elle ({self.load.runs} agents au travail sur ce PC, "
                f"{self.load.places} places prises sur {self.load.limit}{aside})")


def _places_taken(taken: dict[str, str | None]) -> int:
    """The places `taken` (run id -> its parent) take: one per run, but a run in a place of its own (its parent not at
    work here) with a child at work shares that place with one of them."""
    return len(taken) - len({parent for parent in taken.values() if parent in taken and taken[parent] not in taken})


class AtWork(BaseModel):
    """One look at who takes a place here (`SpawnLine._at_work`): every run at work and every run starting (run id -> its
    parent), the owner's own runs and the runs set aside left out; and the runs set aside (run id -> its parent)."""

    model_config = ConfigDict(frozen=True)

    taken: dict[str, str | None]
    aside: dict[str, str | None] = Field(default_factory=dict)
    #: The entry each run set aside stands under (`Aside.stands_aside`).
    entries: dict[str, Aside] = Field(default_factory=dict)
    #: The runs in `aside` that wait on a timer, not on their agents (`SpawnLine._resting`).
    resting: frozenset[str] = frozenset()

    def giving(self) -> frozenset[str]:
        """The runs set aside whose place is free: each one back at work alone would take a place. One whose child works
        frees none (the child takes it over), nor one sharing its parent's place."""
        places = _places_taken(self.taken)
        return frozenset(run_id for run_id, parent in self.aside.items() if _places_taken(self.taken | {run_id: parent}) > places)

    def load(self, limit: int) -> Load:
        places = _places_taken(self.taken)
        return Load(runs=len(self.taken), places=places, limit=limit, aside=_places_taken(self.taken | self.aside) - places)

    def shares(self, parent: str | None) -> bool:
        """Whether a child of `parent` takes no place of its own: `parent` works here in a place of its own, no child yet."""
        return parent in self.taken and self.taken[parent] not in self.taken and parent not in self.taken.values()


class LineGates(BaseModel):
    """What the native waiter's gates read, as the process starting it reads them (`rust/front`, `waiter::Gates`): the
    places limit, the agents' soft memory limits, and the files that say who takes a place."""

    model_config = ConfigDict(frozen=True)

    limit: int
    memory: SoftMemory | None
    #: The registry folder (`registry.agents_dir`).
    agents: Path
    #: The runs the owner started from the web, never counted (`WebRuns`).
    web_runs: Path


class TakenOver(RuntimeError):
    """A run about to be taken over already was, by run `taker` (`SpawnLine._take_over`)."""

    def __init__(self, taker: str) -> None:
        super().__init__(f"run {taker[:8]} already took over")
        self.taker = taker


class SpawnLine(BaseModel):
    """This computer's line (`registry.shared_state("spawn-line")`)."""

    model_config = ConfigDict(frozen=True)

    limit: int = Field(ge=1)
    #: Minutes a run waits on its agents before the run list says which and since when (`waiting_said`).
    waiting_flag_minutes: float = Field(gt=0)
    #: Seconds between two waits of a run within which the second carries on the first (`Aside.waiting_since`).
    waiting_gap_seconds: float = Field(ge=0)
    #: The agents' soft memory limit: past it no turn starts here (`admission.SoftMemory`); None: none.
    memory: SoftMemory | None = None
    #: Roles neither a place nor the memory holds (`Config.agent_runs_unqueued_roles`): the deployer frees places by
    #: shipping what makers wait on, so it starts ahead of every place in line (2026-12-09: a deployer spawn waited in line
    #: behind 10 taken places and the memory pause while 3 ready slices said « no drain runs »).
    unqueued_roles: frozenset[str] = frozenset()
    #: The projects whose runs go last (`Config.agent_runs_last_projects`), and how long one waits before it takes its rank back.
    last_projects: frozenset[str] = frozenset()
    last_max_minutes: float = Field(default=120.0, gt=0)
    #: How long a place waits before it goes ahead of every rank (`Config.agent_wait_max_minutes`).
    wait_max_minutes: float = Field(default=45.0, gt=0)
    #: Built from this computer's settings (`here`): a waiter reads them again at each look (`wait`).
    live: bool = False

    @classmethod
    def here(cls) -> SpawnLine:
        """This computer's line, its settings as `config.env` says them now, whatever this process was launched with (`settled_config`):
        places raised there otherwise stay unseen by every run already started and each waiter it put in line. As this process was
        launched when the file's values refuse each other (a waiter never dies of a hand edit)."""
        try:
            return cls._of(settled_config())
        except ValueError as error:
            logger.warning("config.env's line settings refused, the launch values kept: %s", error)
            return cls._of(Config())

    @classmethod
    def _of(cls, config: Config) -> SpawnLine:
        return cls(limit=config.agent_runs_max, waiting_flag_minutes=config.agent_waiting_flag_minutes,
                   waiting_gap_seconds=config.agent_waiting_gap_seconds, memory=SoftMemory.here(config),
                   unqueued_roles=frozenset(config.agent_runs_unqueued_roles), last_projects=frozenset(config.agent_runs_last_projects),
                   last_max_minutes=config.agent_runs_last_max_minutes, wait_max_minutes=config.agent_wait_max_minutes, live=True)

    def _memory_hold(self, *, small: bool = False) -> Hold | None:
        """The agents' memory hold, for a turn that takes no place when `small` (`SoftMemory.hold`)."""
        return self.memory.hold(small=small) if self.memory is not None else None

    @staticmethod
    def waiting() -> dict[str, list[Place]]:
        """Every run still in line, by the run that asked it, from one read of the line without its lock: a spawn has no
        record yet, so no reader of the records sees it (2026-11-08: a child held 21 min, its parent told « no own child
        pending » 23 s after spawning it). The line as stored: nothing is pruned here (that reads other runs and removes
        files, the watcher's look does it), and neither this computer's settings nor the line's order are read; it is asked
        at every end of a run (`handback._resume`) and under an ending run's lock (`handback.owed_at_end`). A resumed turn's
        place is no spawn: its run has a record, whose queue says its turn is to come."""
        asked: dict[str, list[Place]] = {}
        for place in _seen(LINE_STATE, Place):
            if place.spawn is not None and place.parent_run_id is not None and place.state != "failed":
                asked.setdefault(place.parent_run_id, []).append(place)
        return asked

    @contextmanager
    def _places(self) -> Iterator[list[Place]]:
        """The line, pruned (`_listed`). Taken before `_asides` whenever both are."""
        with _listed(LINE_STATE, Place) as places:
            places[:] = self._ordered(self._prune(places))
            yield places

    def _ordered(self, places: list[Place]) -> list[Place]:
        """`places` as they start: those of a project that goes last (`_gives_way`) after every other one, the person's priorities
        (`RunPriorities`) and the stored order inside each group. One that no longer gives way goes back among the others where its
        asking puts it. The memory free again, the others it alone held wait for their place from now on, ahead of those: each reads
        the memory by itself, every half minute, and a run giving way that looked first took what had freed."""
        if self.last_projects or any(place.gives_way for place in places):
            now, line, back = time.time(), [], []
            for place in places:
                gives_way = self._gives_way(place, now)
                (back if place.gives_way and not gives_way and place.state == "waiting" else line).append(
                    place if place.gives_way == gives_way else place.model_copy(update={"gives_way": gives_way}))
            for place in sorted(back, key=lambda place: place.asked_at):
                line.insert(next((index for index, other in enumerate(line) if other.state == "waiting" and not other.gives_way
                                  and other.asked_at > place.asked_at), len(line)), place)
            held = [index for index, place in enumerate(line) if place.held_for_memory() and not place.gives_way]
            if held and any(place.gives_way for place in line) and self._memory_hold() is None:
                for index in held:
                    line[index] = line[index].model_copy(update={"said": "", "holds": ()})
            places = line
        priorities = RunPriorities.seen()
        places = priorities.order(places)
        first = [*self._overdue(places, time.time()), *self._left_out(places)]
        return priorities.order(places, first) if first else places

    def _overdue(self, places: list[Place], now: float) -> list[str]:
        """The runs waiting for a place past `wait_max_minutes`, the longest waiting first, behind the turns the person's own message opens."""
        waiting = [place for place in places if place.queued() and place.knows_bound]
        late = sorted((place for place in waiting if self._late(place, now)), key=lambda place: place.asked_at)
        return [place.run_id for place in (*(place for place in waiting if self._his(place)), *late)] if late else []

    def _late(self, place: Place, now: float) -> bool:
        return now - place.asked_at >= self.wait_max_minutes * 60

    @staticmethod
    def _his(place: Place) -> bool:
        """Whether `place` is a turn the person's own message opens (read at each look: he may write to a run already in line)."""
        return place.spawn is None and any(item.state == "pending" and item.sender == reg.PERSON_SENDER for item in agent_queue.items_seen(place.run_id))

    def _left_out(self, places: list[Place]) -> list[str]:
        """The next run of each conversation that has none at work here, the longest waiting first: a run waiting for a place, asked by
        another, no word that `yields`, of no project that goes last. A top run counted here (never the person's own, `_owners`) is one at
        work, waiting on its agents or not. Read without the asides' lock: a reader orders the line too."""
        waiting = [place for place in places
                   if place.queued() and place.parent_run_id is not None and not place.yields and not place.works_for(self.last_projects)]
        if not waiting:
            return []
        tops: dict[str, str] = {}

        def top(run_id: str) -> str:
            chain = [run_id]
            while chain[-1] not in tops and (run := reg.get_run(chain[-1])) is not None:
                if (up := run.parent_run_id or run.root_run_id) is None or up in chain:
                    break
                chain.append(up)
            found = tops.get(chain[-1], chain[-1])
            tops.update(dict.fromkeys(chain, found))
            return found

        asked: dict[str, list[Place]] = {}
        for place in waiting:
            if reg.get_run(top(place.parent_run_id)) is not None:   # else whose conversation it is, nobody knows
                asked.setdefault(top(place.parent_run_id), []).append(place)
        if not asked:
            return []
        at_work = self._at_work(places, self._live(_seen(PLACE_RULES.aside_state, Aside)))
        working = {top(run_id) for run_id in at_work.taken} | set(at_work.aside)
        left = sorted((own for run_id, own in asked.items() if run_id not in working), key=lambda own: min(place.asked_at for place in own))
        return [own[0].run_id for own in left if own[0].knows_turns]

    def _gives_way(self, place: Place, now: float) -> bool:
        """Whether `place`, waiting, is of a project that goes last here: never past `last_max_minutes` nor the bound of every place, nor a
        turn the person's own message opens."""
        if place.state != "waiting" or not place.works_for(self.last_projects) or now - place.asked_at >= self.last_max_minutes * 60:
            return False
        return not self._late(place, now) and not self._his(place)

    def revive(self) -> list[str]:
        """Hold again every spawn in line whose holder went away (`_prune` keeps it waiting, in its place: a reboot, the machine
        service restarted, a killed waiter), so it starts when a place frees: a queued spawn is never lost to a restart
        (2026-11-21: six vanished at a reboot, no run record left). Called at every look of the machine service (`EndWatch`).
        A waiter that cannot start (its folder gone) leaves the spawn failed and lost, its asker told (`report_lost`). The run ids held."""
        self.withdraw_closed()
        me = os.getpid()
        with self._places() as places:   # claimed under the lock, so a second look finds them held and starts no second waiter
            orphans = [(place.run_id, place.spawn) for place in places if place.state == "waiting" and place.spawn is not None and place.holder_started is None]
            places[:] = [place.model_copy(update={"holder": me, "holder_started": process_started(me)})
                         if place.state == "waiting" and place.spawn is not None and place.holder_started is None else place for place in places]
        revived, pending = [], [run_id for run_id, _ in orphans]
        try:
            for run_id, spawn in orphans:
                try:
                    self._hold(run_id, spawn, me)
                except OSError:
                    pending.remove(run_id)
                    with self._places() as places:
                        places[:] = [place.model_copy(update={"lost": True}) if place.run_id == run_id and place.state == "failed" else place for place in places]
                    continue
                pending.remove(run_id)
                revived.append(run_id)
        finally:   # an error that stops the look leaves no spawn claimed by this process with no waiter: the next look holds it
            if pending:
                with self._places() as places:
                    places[:] = [place.model_copy(update={"holder": 0, "holder_started": None})
                                 if place.run_id in pending and place.state == "waiting" and place.holder == me else place for place in places]
        return revived

    def withdraw_closed(self) -> list[str]:
        """Every spawn waiting for an account this computer no longer works for (`Spawn.closed`) out of the line, as its web
        runs were stopped with it: no place starts it for the next one. Their run ids."""
        closed = [place.run_id for place in self._places_seen() if place.state == "waiting" and place.spawn is not None and place.spawn.closed()]
        return [run_id for run_id in closed if self.cancel(run_id) is not None]

    def report_lost(self) -> list[messaging.Delivery]:
        """Tell the run that asked each spawn whose holder went away (`Place.lost`) that it will not start, once: its parent
        when it is at work, else the conversation's coordinator (the run at the top of its tree), else the parent's record
        alone; role, task and why. A spawn nobody asked for by a run (the person's terminal) has none to tell. Read without
        the line's lock, like `_places_seen`, which would show the same entry again at every look: one message id per
        place makes a message sent twice one message, and `told` (written under the lock once it went through) stops the
        next look. A message that could not be delivered is tried again at the next look."""
        deliveries, sent = [], []
        for place in self._places_seen():
            recipient = self._asker_of(place) if place.lost and not place.told and place.spawn is not None else None
            if recipient is None:
                continue
            delivery = messaging.deliver_message(
                recipient, self._lost_sentence(place), sender=reg.SPAWN_LOST_SENDER, message_id=f"spawn-lost-{place.run_id}",
                turn=agent_queue.MessageTurn(fyi=True))
            deliveries.append(delivery)
            if delivery.state != "error":
                sent.append(place.run_id)
        if sent:
            with self._places() as places:
                places[:] = [place.model_copy(update={"told": True, "told_at": time.time()}) if place.run_id in sent else place for place in places]
        return deliveries

    def report_slow(self, *, now: float | None = None) -> list[messaging.Delivery]:
        """Tell the run that asked each run held in line past `Config.agent_pause_notice_minutes` that it waits and why, once:
        the line `agents list` shows (« en pause : mémoire des agents à 103 % de leur plafond (dont … : 2.9 Go, hors agents) »),
        so who holds what is named where the asker reads, not only on a screen (2026-11-24: 3 spawns held 2.1 h and 4 resumed
        runs « en pause », nothing reached their parents). Recipient and delivery as `report_lost`, a working asker only (`_asker_of`); `warned` written once it went through."""
        minutes = Config().agent_pause_notice_minutes
        moment = time.time() if now is None else now
        deliveries, sent = [], []
        for place in self._places_seen():
            if place.state != "waiting" or not place.said or place.warned or moment - place.asked_at < minutes * 60:
                continue
            for recipient in self._waiting_on(place):
                delivery = messaging.deliver_message(   # one id is one message: a later wait of the same run is told too
                    recipient, self._slow_sentence(place, moment), sender=reg.SPAWN_LOST_SENDER, message_id=f"spawn-slow-{place.run_id}-{place.asked_at:.0f}",
                    turn=agent_queue.MessageTurn(fyi=True))
                deliveries.append(delivery)
                if delivery.state != "error":
                    sent.append(place.run_id)
        if sent:
            with self._places() as places:
                places[:] = [place.model_copy(update={"warned": True}) if place.run_id in sent else place for place in places]
        return deliveries

    def tell_held(self, *, now: float | None = None) -> list[str]:
        """Tell the person, once per conversation of theirs, that its agents have waited here past `Config.owner_pause_notice_minutes`, and
        why (`held_card`): posted by this computer, no agent's turn needed, since a turn would wait in this same line. A card whose agents
        all went on leaves first. A wait he can do nothing about gets none (`held_card.TOLD`). The runs whose conversation got its card. A wait for a login he must sign in again has its own notice; a
        word asked beside someone's work (`Place.yields`), or a note of Galaius's own to an agent, holds no work of his."""
        moment, after = time.time() if now is None else now, Config().owner_pause_notice_minutes * 60
        waiting = {place.run_id: place for place in self._places_seen() if place.state == "waiting"}
        held_card.leave(lambda run_id: run_id in waiting or self._still_owed(run_id))
        late = {run_id: (place, cause) for run_id, place in waiting.items()
                if after and not place.yields and (cause := self._held_by(place)) in held_card.TOLD and self._held_long(place, cause, moment, after)}
        if all(place.owner_told for place, _cause in late.values()):
            return []
        held: dict[str, tuple[reg.AgentRun, dict[str, held_card.Cause]]] = {}
        told, seen = [], set()
        for place, cause in late.values():
            spawn = place.spawn
            if spawn is None and not self._has_work(place.run_id):
                continue
            if (top := held_card.carrier(place.run_id if spawn is None else place.parent_run_id, spawn.session_id if spawn is not None else None)) is None:
                seen.add(place.run_id)   # no conversation of his shows it: never looked up again
                continue
            held.setdefault(top.run_id, (top, {}))[1][place.run_id] = cause
        for top, causes in held.values():
            if all(waiting[run_id].owner_told for run_id in causes):
                continue
            try:
                if held_card.tell(top, causes):
                    told.append(top.run_id)
            except reg.QuestionRefused:   # its record took nothing: tried again at the next look
                continue
            seen |= causes.keys()
        if seen:
            with self._places() as line:
                line[:] = [place.model_copy(update={"owner_told": True}) if place.run_id in seen else place for place in line]
        return told

    @staticmethod
    def _held_long(place: Place, cause: held_card.Cause, now: float, after: float) -> bool:
        """Whether `place` waited `after` seconds, or his usage limit is known to hold it at least that long from `now`: said at once."""
        reopen = [hold.cause.until for hold in place.holds if hold.reason == "usage_limit"] if cause == "usage_limit" else []
        return now - place.asked_at >= after or bool(reopen) and all(until is not None and until - now >= after for until in reopen)

    @classmethod
    def _still_owed(cls, run_id: str) -> bool:
        """Whether run `run_id`, in no line just now, still has work to go on with and no turn: its dispatcher starting again, or trying again."""
        run = reg.get_run(run_id)
        return run is not None and not run.working() and cls._has_work(run_id)

    @staticmethod
    def _held_by(place: Place) -> held_card.Cause | None:
        """What keeps `place` waiting, as the person is told it; None: nothing he is told here."""
        reasons = {hold.reason for hold in place.holds}
        return "memory" if "memory" in reasons else "usage_limit" if "usage_limit" in reasons else "place" if place.queued() else None

    @staticmethod
    def _has_work(run_id: str) -> bool:
        """Whether what `run_id`'s next turn waits to read is more than Galaius's own notes to it."""
        return any(item.state == "pending" and item.sender not in (reg.SPAWN_LOST_SENDER, reg.SILENCE_SENDER, reg.UNDELIVERED_SENDER)
                   for item in agent_queue.items_seen(run_id))

    @staticmethod
    def _slow_sentence(place: Place, now: float) -> str:
        what = (f"{named(place.spawn.agent, place.spawn.community, place.spawn.name)}, task « {gist(place.spawn.task, LOST_TASK_CHARS)} »"
                if place.spawn is not None else "a resumed turn")
        return (f"Run {place.run_id[:8]} ({what}) has waited {(now - place.asked_at) / 60:.0f} min to start: {place.said}. "
                "It starts by itself once that clears; whoever holds the memory named there can free it sooner.")

    @classmethod
    def _waiting_on(cls, place: Place) -> list[str]:
        """The runs at work told that `place` waits: those whose message its resumed turn would read, else the run it is for (`_asker_of`)."""
        senders = dict.fromkeys(item.sender for item in agent_queue.items_seen(place.run_id) if item.state == "pending") if place.spawn is None else ()
        working = [sender for sender in senders if sender != place.run_id and (run := reg.get_run(sender)) is not None and run.working()]
        return working or [asker for asker in (cls._asker_of(place, only_working=True),) if asker is not None]

    @staticmethod
    def _asker_of(place: Place, *, only_working: bool = False) -> str | None:
        """The run `place`'s loss or delay is told to: its parent while at work, else the top of its tree (its coordinator), else
        the parent when only its record is left; None when it has none. `only_working`: the note is a courtesy that never starts
        an ended run (`deliver_message` wakes one), so an asker not at work is none: nothing is written and the place stays untold
        until one works again (`handback.SilenceWatch` keeps the same rule). A spawn LOST is told to an ended asker all the same: it
        reads that the work it waited on will not come, on resuming."""
        if place.parent_run_id is None:
            return None
        chain = reg.ancestors(place.parent_run_id)
        runs = [run for run_id in dict.fromkeys((place.parent_run_id, chain[-1])) if (run := reg.get_run(run_id)) is not None]
        if only_working:
            return next((run.run_id for run in runs if run.working()), None)
        return next((run.run_id for run in runs if run.working()), runs[-1].run_id if runs else None)

    @staticmethod
    def _lost_sentence(place: Place) -> str:
        assert place.spawn is not None
        return (f"A spawn you asked did not start: {named(place.spawn.agent, place.spawn.community, place.spawn.name)}, "
                f"task « {gist(place.spawn.task, LOST_TASK_CHARS)} ». {place.said[:1].upper()}{place.said[1:]}. It never ran and holds no place: spawn it "
                "again (`agent_spawn`, `galaius agents spawn`) if its work is still wanted.")

    @contextmanager
    def _asides(self) -> Iterator[list[Aside]]:
        """The runs set aside, those whose holder is gone dropped, and the waits ended within `waiting_gap_seconds`. Its
        own state: a waiter of an older galaius rewrites the line, and would turn an entry it cannot read there into a
        failed spawn."""
        with _listed(PLACE_RULES.aside_state, Aside) as asides:
            asides[:] = self._live(asides)
            yield asides

    def _live(self, asides: list[Aside]) -> list[Aside]:
        now = time.time()
        return [aside for aside in asides if (now - aside.left_at <= self.waiting_gap_seconds if aside.left_at is not None else aside.held())]

    def _places_seen(self) -> list[Place]:
        """The line as `_places` gives it, read without its lock and never written back (`_seen`): what a reader shows
        (`agents list`, `agents events`) never waits behind a spawn holding the line (2026-11-16)."""
        return self._ordered(self._prune(_seen(LINE_STATE, Place)))

    def standing(self) -> tuple[Load, list[Place]]:
        """What works here against the limit now, and the spawns still waiting (a run held, or only for a place), read without
        the line's lock like `session`: what `galaius conversation stats --live` shows."""
        places = self._places_seen()
        return self.load(places), [place for place in places if place.asked() and place.state != "starting"]

    @staticmethod
    def _prune(places: list[Place]) -> list[Place]:
        """A place whose holder is gone: `starting` — dropped once its run is on record, else failed (its start was
        cut off); `waiting` — failed, quoting what its waiter wrote. A failed one is forgotten `TOLD_KEPT_SECONDS` after its asker was told (`report_lost`), after
        `FAILED_KEPT_SECONDS` when it has none: a spawn never ends with neither a run record nor a notice."""
        now, kept = time.time(), []
        for place in places:
            if place.state == "failed":
                if place.raw is not None and place.held():
                    kept.append(place)
                elif (now - place.told_at < TOLD_KEPT_SECONDS if place.told else now - place.asked_at < FAILED_KEPT_SECONDS
                      or (place.lost and SpawnLine._asker_of(place) is not None)):
                    kept.append(place)
                elif reg.get_run(place.run_id) is None:
                    reg.stderr_path(place.run_id).unlink(missing_ok=True)
            elif place.held():
                kept.append(place)
            elif place.spawn is not None and reg.get_run(place.run_id) is None:
                if place.holder_started is None:   # already without a holder: waiting for `revive`
                    kept.append(place)
                elif place.revivals < REVIVALS_MAX:   # a queued spawn is a durable record: its place in line stays, its holder is held again
                    kept.append(place.model_copy(update={"state": "waiting", "holder": 0, "holder_started": None, "revivals": place.revivals + 1,
                                                         "said": place.said if place.state == "waiting" else ""}))
                else:
                    said = reg.read_stderr(place.run_id, 300).strip()
                    gone = "the process holding its place in line went away" if place.state == "waiting" else "its start was cut off"
                    kept.append(place.model_copy(update={"state": "failed", "lost": True,
                                                         "said": f"{gone}{': ' + said if said else ''}; spawn it again"}))
        return kept

    @staticmethod
    def _owners() -> frozenset[str]:
        """The runs the owner started himself from the web (`WebRuns`): never counted."""
        try:
            return frozenset(str(run.run_id) for run in WebRuns.in_folder(UserPaths.config()).read())
        except (OSError, ValueError):
            return frozenset()

    def _at_work(self, places: list[Place], asides: list[Aside] | None = None) -> AtWork:
        """Who takes a place now, `places` (the line, read under its lock) adding the runs starting; `asides` as a reader
        saw them (`_seen`), else read under their lock."""
        owners = self._owners()
        runs = [run for run in reg.running_runs() if run.kind == "process" and not run.foreign and run.run_id not in owners and takes_place(run)]
        if asides is None:
            with self._asides() as held:
                asides = list(held)
        listed = asides
        entries = {run.run_id: entry for run in runs for entry in listed if entry.run_id == run.run_id and entry.stands_aside(run)}
        aside = {run.run_id: run.parent_run_id for run in runs if run.run_id in entries}
        resting = self._resting([run for run in runs if run.run_id not in aside])
        aside |= {run.run_id: run.parent_run_id for run in runs if run.run_id in resting}
        taken = {run.run_id: run.parent_run_id for run in runs if run.run_id not in aside}
        return AtWork(taken=taken | {place.run_id: place.parent_run_id for place in places if place.state == "starting"}, aside=aside, entries=entries,
                      resting=resting)

    @staticmethod
    def _resting(runs: list[reg.AgentRun]) -> frozenset[str]:
        """The runs whose agent wrote nothing for `REST_SECONDS` (`reg.agent_wrote_at`: its CLI saying the call still runs is not
        the agent writing) and whose tool call only sleeps (`sleeps_in_shell`: a poll loop
        or a timer): their place is free like a run waiting on its agents', and counts again the moment a command runs.
        2026-11-23: 4 of the 8 runs holding the 6 places sat in a `sleep` loop for an hour while 17 starts waited."""
        now = time.time()
        return frozenset(run.run_id for run in runs
                         if now - (reg.agent_wrote_at(run) or run.started_at) >= REST_SECONDS and run.pid and sleeps_in_shell(run.pid))

    def set_aside(self) -> frozenset[str]:
        """The runs at work here whose place is free while they wait on their agents (`aside`, `AtWork.giving`)."""
        return self._at_work([]).giving()

    def load(self, places: list[Place]) -> Load:
        return self._at_work(places).load(self.limit)

    def waiting_said(self) -> dict[str, str]:
        """What the run list says of each run waiting on its agents, in place of its last activity: past
        `waiting_flag_minutes`, which runs and since when (`Aside.said`, 2026-10-17 « still wasting time / inference /
        usage on stupid things »); before, `ASIDE` while its place is free."""
        at_work, now, flag = self._at_work([], self._live(_seen(PLACE_RULES.aside_state, Aside))), time.time(), self.waiting_flag_minutes * 60
        giving = at_work.giving()
        # a resumed turn held (`resuming`): why, in place of its last activity
        held = {place.run_id: place.said for place in self._places_seen() if place.spawn is None and place.state == "waiting" and place.said}
        return held | {run_id: RESTING for run_id in at_work.resting if run_id in giving} | {
            run_id: entry.said(now) if entry.waited(now) >= flag else ASIDE
            for run_id, entry in at_work.entries.items() if run_id in giving or entry.waited(now) >= flag}

    def _admits(self, places: list[Place], parent: str | None, *, first: bool, behind: bool = False) -> bool:
        """Whether a run of `parent` starts now: it shares its parent's place, or a place is free and it is `first` in line
        or its parent is set aside, its place given back (`AtWork.giving`): the child takes it ahead of the line, unless it
        gives way to one waiting there (`Place.behind`)."""
        if self._memory_hold() is not None:   # past the soft memory limit: no turn starts, a shared place's neither
            return False
        return self._fits(self._at_work(places), parent, first=first, behind=behind)

    def _fits(self, at_work: AtWork, parent: str | None, *, first: bool, behind: bool) -> bool:
        return at_work.shares(parent) or ((first or not behind and parent in at_work.giving()) and not at_work.load(self.limit).full)

    def _judged(self, places: list[Place], place: Place, *, first: bool) -> bool:
        """`_admits`, for the run whose `place` this is: at the head and not starting, it says from the same look which of the
        runs behind it may (`_publish`)."""
        at_work = None if self._memory_hold() is not None else self._at_work(places)
        if at_work is not None and self._fits(at_work, place.shared_with(), first=first, behind=place.behind(places)):
            return True
        if first:
            self._publish(places, at_work)
        return False

    def _publish(self, places: list[Place], at_work: AtWork | None) -> None:
        """The head's look (`at_work`; None: past the soft memory limit, nothing starts), for the lean waiters (`spawn_wait`)
        of the runs behind it: which of them start ahead of the line (`_admits` with `first` False). Written when it changes,
        and every few seconds while it does not (their `READY_TTL`)."""
        ids = [] if at_work is None else [
            place.run_id for place in places if place.queued() and self._fits(at_work, place.shared_with(), first=False, behind=place.behind(places))]
        now = time.time()
        with reg.shared_state(READY_STATE) as (raw, replace, _):
            at, before = published(raw)
            if frozenset(ids) != before or now - at > READY_REFRESH_SECONDS:
                replace(json.dumps({"at": now, "ids": ids}).encode())

    @contextmanager
    def aside(self, run_id: str | None, waits_on: Sequence[str] = ()) -> Iterator[None]:
        """Run `run_id` (the run asking, `GALAIUS_RUN_ID`) only waits on its agents `waits_on` for the block (`agents wait`): its
        place is free meanwhile, a hand-off chain holding none per waiting ancestor. Leaving, it counts again at once,
        every entry of its own ended (a second wait of the same run included); a next wait within `waiting_gap_seconds`
        carries on its start. A run not at work here, or never counted (`_exempt`), takes the block as it is."""
        run = reg.get_run(run_id) if run_id else None
        if run is None or self._exempt(run) or not run.process_running():
            yield
            return
        me = Caller.current().pid  # the caller waiting: its place counts again once it is gone
        now = time.time()
        with self._asides() as asides:
            earlier = [aside.waiting_since or aside.since for aside in asides if aside.run_id == run.run_id and aside.left_at is not None]
            asides[:] = [aside for aside in asides if aside.run_id != run.run_id or aside.left_at is None]
            asides.append(Aside(run_id=run.run_id, since=now, waits_on=list(waits_on), waiting_since=min(earlier, default=now),
                                holder=me, holder_started=process_started(me)))
        with self.leaving(run.run_id):
            yield

    @contextmanager
    def leaving(self, run_id: str) -> Iterator[None]:
        """Run `run_id`, set aside, counts again as the block ends: every entry of its own still open is ended. The way out
        of `aside`, and of a wait whose place the native front (`rust/front`) gave back before handing it over."""
        try:
            yield
        finally:
            with self._asides() as asides:
                left = time.time()
                asides[:] = [aside.model_copy(update={"left_at": left}) if aside.run_id == run_id and aside.left_at is None else aside
                             for aside in asides]

    def enter(self, spawn: Spawn, *, since: float | None = None) -> Admission:
        """Take a place for `spawn`: `starting` when it may start now (the caller starts it, then `leave`s), else
        `waiting` at its rank in line (`_rank`; `since`: the instant the run it takes over from had its place, kept: ahead of every
        place asked after it), held by a waiter started here. Its relation refusing it
        (`Spawn.relation_refusal`): `RelationRefused`, no place taken; nor is one for a model its role's rule does not rank
        (`run.refuse_model`: `ModelUnavailable`), nor for what its conversation's login cannot start (`run.login_asked`: `SubscriptionRefused`)."""
        if spawn.asked_in is None:   # one put back in line keeps what it noted as it first took its place: the process putting it back is not its asker
            spawn = spawn.model_copy(update={"asked_in": login_asked(spawn.provider, parent_run_id=spawn.parent_run_id, subscription=spawn.subscription)})
        refuse_model(spawn.model, provider=provider_for(spawn.provider) if spawn.provider is not None else None, agent=spawn.agent,
                     agent_ref=spawn.agent_ref, delegate=spawn.delegate, parent_run_id=spawn.parent_run_id, community=spawn.community)
        run_id, me = str(uuid.uuid4()), Caller.current().pid  # the caller asking: a client gone frees its place
        resolved, gone = spawn._role(), spawn.taken_over()
        role = resolved[1] if resolved is not None else spawn.agent
        served = lineage(spawn.parent_run_id, spawn.for_run, spawn.continues)
        with self._places() as places:
            if (refused := spawn.relation_refusal(places, gone)) is not None:
                raise RelationRefused(refused)
            place = Place(run_id=run_id, asked_at=time.time() if since is None else since, state="waiting", knows_turns=True, knows_bound=True, holder=me,
                          holder_started=process_started(me), parent_run_id=spawn.parent_run_id, spawn=spawn, role=role, lineage=served, yields=spawn.yields)
            place, index = self._put(places, place, keeps_turn=since is not None)
            ahead = sum(other.queued() for other in places[:index])
            others = [other for other in places if other is not place]
            load, small = self.load(others), spawn.light(resolved)
            starts = (True if role in self.unqueued_roles else self._memory_hold(small=True) is None if small
                      else self._admits(others, place.shared_with(), first=ahead == 0, behind=place.behind(others)))
            if starts:
                places[index] = place.model_copy(update={"state": "starting"})
        if not starts:
            self._hold(run_id, spawn, me)
        held = self._memory_hold(small=small) if not starts else None
        return Admission(run_id=run_id, ahead=None if starts else ahead, load=load, held=held.line() if held is not None else "")

    @staticmethod
    def _rank(places: list[Place], place: Place) -> int:
        """Where `place` goes in `places`: right after the last place waiting that it does not overtake (`Place.overtakes`),
        so it starts after those and before the rest; first of them when it overtakes them all. A place held (`said`: the
        agents' memory past its soft limit, a login paused) is ranked like one waiting for a place: it is back in line at its
        position when its hold lifts (2026-12-01, memory at 86 %: a run's child queued behind three new asks held while it went in)."""
        now, queued = time.time(), [index for index, other in enumerate(places) if other.state == "waiting"]
        kept = [index for index in queued if not place.overtakes(places[index], now)]
        if kept:
            return kept[-1] + 1
        return queued[0] if queued else len(places)

    def asked_apart(self, spawn: Spawn) -> str:
        """`spawn` asked for the run it is a child of (`directors_thread.Ask.gather`), whatever becomes of this process: given to the role's run
        already here, else in line, started by a waiter of its own. The run id."""
        handover = spawn.hand_over(sender=spawn.parent_run_id)
        if isinstance(handover, Continued):
            return handover.run.run_id
        spawn = spawn.model_copy(update={"beside": handover.why})
        admission = self.enter(spawn)
        if admission.ahead is None:
            self._defer(admission.run_id, spawn, (), asker=os.getpid())
        return admission.run_id

    async def launch(self, admission: Admission, spawn: Spawn, runner: Callable[..., Awaitable[RunHandle]] | None = None) -> RunHandle | Admission:
        """Start `spawn`, admitted now (`enter`), then free its place. Held at launch (`admission.Paused`: every login it
        could run on paused) it waits in line instead, its waiter started, the `Admission` returned saying why."""
        try:
            handle = await spawn.start(admission.run_id, runner)
        except Paused as held:
            return self._defer(admission.run_id, spawn, held.holds, asker=os.getpid())
        except BaseException:
            self.leave(admission.run_id)
            raise
        self.leave(admission.run_id)
        return handle

    async def relaunch(self, run: reg.AgentRun, runner: Callable[..., Awaitable[RunHandle]] | None = None) -> str:
        """`run`'s brief started again as a new run of its role (`Spawn.relaunching`), its plan's limit having refused it
        before its first turn did anything (`registry.relaunch_owed`): in line like any spawn, on any model but the
        refused one, through `runner` (`run_agent` when None): held while every login it could run on is paused, it starts
        once one reopens. The run that takes `run` over, this one or the one that already had (`_take_over`)."""
        try:
            return await self._take_over(run, Spawn.relaunching(run), runner)
        except TakenOver as taken:
            return taken.taker

    async def hand_on(self, run: reg.AgentRun, task: str, runner: Callable[..., Awaitable[RunHandle]] | None = None,
                      relaunches: reg.Relaunch | None = None) -> str:
        """`run`'s conversation continued as a new run of its role with `task`, on the provider the ranked walk picks (its own
        passed over, `limits.fallback`): in line like any spawn. Asked as `run`'s own parent would ask (`Spawn.relaunching`).
        `relaunches`: the record each run keeps of the other (`registry.record_relaunch`), none for a hand-off across providers.
        Its run id; `TakenOver` when another run already has (`task` is not its to carry: its caller gives it, `agent_queue`)."""
        return await self._take_over(run, Spawn.relaunching(run).model_copy(update={"task": task, "relaunches": relaunches}), runner)

    async def _take_over(self, run: reg.AgentRun, spawn: Spawn, runner: Callable[..., Awaitable[RunHandle]] | None) -> str:
        """`spawn` started as the ONE run taking over from `run`; its run id, `TakenOver` when another already has. `run` is claimed
        for it (`relations.succeed`, under `run`'s record lock) before anything starts, so what is sent or handed back to `run` reaches
        it and two hand-offs never both start; one that could not start lets `run` go again (`relations.release`)."""
        admission = self.enter(spawn, since=run.started_at)   # it had its place and lost it to a limit: a start that waited once does not wait again
        try:
            if not relations.succeed(run.run_id, admission.run_id) and (taker := relations.live(run.run_id)) != run.run_id:
                raise TakenOver(taker)
        except BaseException:
            self.leave(admission.run_id)
            raise
        if admission.ahead is not None:
            return admission.run_id
        try:
            return (await self.launch(admission, spawn, runner)).run_id
        except BaseException:
            relations.release(run.run_id, admission.run_id)
            raise

    def add_to_brief(self, run_id: str, text: str) -> bool:
        """`text`, sent to a run whose work spawn `run_id` takes over, added to its brief while it still waits in line (it has no
        record to be messaged on yet); False when it does not wait there."""
        with self._places() as places:
            for index, place in enumerate(places):
                if place.run_id == run_id and place.state == "waiting" and place.spawn is not None:
                    if text not in place.spawn.task:
                        given = place.spawn.model_copy(update={"task": f"{place.spawn.task}\n\n{text}", "yields": False})
                        places[index] = place = place.model_copy(update={"spawn": given})
                        self._yielding(places, place, given.yields)
                    return True
        return False

    def _put(self, places: list[Place], place: Place, *, keeps_turn: bool = False) -> tuple[Place, int]:
        """`place` put in `places` at its rank (`_rank`; `keeps_turn`: before every one waiting that was asked after it), and the line in
        order (`_ordered`): it as it stands there, and where."""
        place = place.model_copy(update={"gives_way": self._gives_way(place, time.time())})
        later = next((index for index, other in enumerate(places) if other.state == "waiting" and other.asked_at > place.asked_at), None) if keeps_turn else None
        places.insert(self._rank(places, place) if later is None else later, place)
        places[:] = self._ordered(places)
        return self._standing(places, place.run_id)

    @staticmethod
    def _standing(places: list[Place], run_id: str) -> tuple[Place, int]:
        return next((place, index) for index, place in enumerate(places) if place.run_id == run_id)

    def _again(self, places: list[Place], run_id: str) -> tuple[Place, int]:
        """`run_id`'s place, just held or let go by its hold, and where it stands: one no longer held stands where it waited, ahead
        of what it gives way to or behind what gives way to it, until the line is put in order again."""
        if any(place.gives_way for place in places):
            places[:] = self._ordered(places)
        return self._standing(places, run_id)

    def _yielding(self, places: list[Place], place: Place, yields: bool) -> Place:
        """`place`, waiting in `places`, as one that `yields` or no more: ranked again when that changed."""
        if place.yields == yields:
            return place
        places.remove(place)
        return self._put(places, place.model_copy(update={"yields": yields}))[0]

    def _defer(self, run_id: str, spawn: Spawn, holds: tuple[Hold, ...], *, asker: int | None) -> Admission:
        """`run_id`'s place back to `waiting`, behind every spawn waiting, until one of `holds` lifts (`_turn`; none: until its turn comes); its
        waiter started when `asker` (the process that tried it) holds it, else the waiter itself does."""
        said = Hold.said(holds) if holds else ""
        with self._places() as places:
            place = next((place for place in places if place.run_id == run_id), None)
            if place is not None:
                places.remove(place)
            ahead = sum(other.queued() for other in places)
            me = os.getpid()
            places.append(Place(run_id=run_id, asked_at=place.asked_at if place is not None else time.time(), state="waiting", knows_turns=True, knows_bound=True, holder=me,
                                holder_started=process_started(me), parent_run_id=spawn.parent_run_id, spawn=spawn, said=said, holds=holds,
                                role=place.role if place is not None else spawn._role_name(),
                                lineage=place.lineage if place is not None else (), yields=spawn.yields))
            load = self.load(places)
        # The candidates its walk tried and the vendor refused are no run of its own: a record left behind reads as a cut run, which
        # is resumed, messaged and handed on beside the place that waits (`reg.in_line`).
        self._forget_tries(run_id)
        if asker is not None:
            self._hold(run_id, spawn, asker)
        return Admission(run_id=run_id, ahead=ahead, load=load, held=said)

    @staticmethod
    def _done_elsewhere(run_id: str, spawn: Spawn) -> bool:
        """Whether another run does the work of the start `run_id` that waits: its own record, left by an older galaius after a refused
        try (`_defer`), was resumed and handed on; or it takes over (`Spawn.relaunching`) from a run whose recorded successor is another
        one, waiting or at work. 2026-12-21: one refused brief had left five starts in line, each about to do the whole job again."""
        if (stale := reg.get_run(run_id)) is not None and stale.taken_by is not None and relations.exists(stale.taken_by):
            return True
        taker, before, climbed = run_id, spawn.continues if spawn.asked_on is not None else None, set()
        while before is not None and before not in climbed and (run := reg.get_run(before)) is not None:
            climbed.add(before)
            if run.taken_by not in (None, taker):
                last = relations.live(run.run_id)
                if last != run_id and (reg.in_line(last) or ((other := reg.get_run(last)) is not None and other.working())):
                    return True
            taker, before = before, run.relaunched_from.run_id if run.relaunched_from is not None else None
        return False

    def let_through(self) -> list[str]:
        """Each start held at launch one of whose holds no longer stands (`Hold.holding`: its login answers again, or was only held for
        one family of its models) waits for its place alone from now on, so its waiter wakes: a lean one reads a usage hold at its named
        reopening only (`spawn_wait.verdict`). Looked at by the PC's runner (`handback.EndWatch`). 2026-12-21: the deploy owner stood
        paused for nine hours with six finished fixes behind it, another model of the same login open. The run ids."""
        if not any(place.holds and place.state == "waiting" and place.spawn is not None for place in self._places_seen()):
            return []
        through = []
        with self._places() as places:
            for index, place in enumerate(places):
                if place.holds and place.state == "waiting" and place.spawn is not None and not all(hold.holding(self.memory) for hold in place.holds):
                    places[index] = place.model_copy(update={"holds": (), "said": ""})
                    through.append(place.run_id)
        return through

    @staticmethod
    def _forget_tries(run_id: str) -> None:
        """The record spawn `run_id`, which did not start, holds of a candidate the vendor refused, when there is one."""
        if reg.get_run(run_id) is not None:
            reg.forget(run_id)

    def _hold(self, run_id: str, spawn: Spawn, asker: int) -> None:
        """Start the waiter holding `run_id`'s place (the native one where the active runtime holds it, `_native_waiter`),
        writing to the run's own stderr file (`_prune` quotes it)."""
        try:
            with reg.open_stderr(run_id, append=True) as stderr:
                native = self._native_waiter(run_id)
                process = (reg.start_detached(native, cwd=spawn.cwd, contain=True, stderr=stderr) if native is not None
                           else reg.start_participant(*self._waiter(run_id), cwd=spawn.cwd, contain=True, stderr=stderr))
        except OSError as error:
            self._settle(run_id, f"its waiter could not start: {error}")
            raise
        with self._places() as places:  # unless the waiter already took it over itself (`_turn`)
            for index, place in enumerate(places):
                if place.run_id == run_id and place.state == "waiting" and place.holder == asker:
                    places[index] = place.model_copy(update={"holder": process.pid, "holder_started": process_started(process.pid)})

    def _native_waiter(self, run_id: str) -> list[str] | None:
        """The command of `run_id`'s native waiter (`rust/front`, `line wait`): a program of a few MB at most that asks the
        line's gates itself and starts the full waiter only once they let the run start. None without the program."""
        program = native_program()
        return None if program is None else [program, "line", "wait", run_id, self.gates().model_dump_json(), active_interpreter()]

    def keeper(self, program: str, kept: parking.Kept) -> list[str]:
        """The command a dispatcher parked with `kept` becomes (`rust/front`, `hub park`)."""
        return [program, "hub", "park", kept.model_dump_json(), self.gates().model_dump_json(), active_interpreter()]

    def still_waits(self, run_id: str) -> bool:
        """Whether `run_id`'s resumed turn, found waiting only for a place (`waits_only_for_a_place`), waits for one still: the
        line's own look, without what the turn would run on (`agent_queue.dispatch` asks that whole again before any start).
        False as well when its place is no longer that: the whole look says what it is. At the head it publishes, as `resuming`; behind it,
        what the head just published answers, as for a spawn's waiter: each one judging the line by itself, twelve of them held three quarters
        of a core (2026-12-30)."""
        seen = [place for place in _seen(LINE_STATE, Place) if place.queued()]
        if any(place.run_id == run_id and place.spawn is None and not place.yields for place in seen[1:]):
            at, ready = published(reg.shared_state_seen(READY_STATE))
            if run_id not in ready and time.time() - at <= READY_TTL:
                return True
        with reg.pinned_registry(), self._places() as places:
            place = next((place for place in places if place.run_id == run_id), None)
            if place is None or place.spawn is not None or not place.queued():
                return False
            if place.yields and not self._beside(agent_queue.items_seen(run_id)):
                return False
            head = next(other for other in places if other.queued())
            return not self._judged(places, place, first=head is place)

    def waits_in_line(self, run_id: str) -> bool:
        """Whether `run_id`'s resumed turn waits here, for a place or held (`Place.said`): it starts by itself once that clears."""
        return any(place.run_id == run_id and place.spawn is None and place.state == "waiting" for place in self._places_seen())

    def waits_only_for_a_place(self, run_id: str) -> bool:
        """Whether `run_id`'s resumed turn waits in line for a place and nothing else: the line's gates alone decide it."""
        place = next((place for place in self._places_seen() if place.run_id == run_id), None)
        return place is not None and place.spawn is None and place.queued()

    def gates(self) -> LineGates:
        return LineGates(limit=self.limit, memory=self.memory, agents=reg.agents_dir(), web_runs=WebRuns.in_folder(UserPaths.config()).path)

    @staticmethod
    def _waiter(run_id: str) -> tuple[str, ...]:
        """The module and arguments of `run_id`'s waiter: the lean one, or the full one alone when the active runtime (the
        waiter's, `participant_argv`) is another build than this one and holds no `spawn_wait` (a rollback, a checkout)."""
        lean = ("galaius.agents.spawn_wait", run_id, str(reg.shared_state_path(LINE_STATE)), str(reg.shared_state_path(READY_STATE)))
        interpreter = active_interpreter()
        if interpreter == sys.executable:
            return lean
        try:
            probe = subprocess.run([interpreter, "-P", "-c", "import importlib.util as u, sys; sys.exit(0 if u.find_spec('galaius.agents.spawn_wait') else 1)"],
                                   capture_output=True, timeout=PROBE_SECONDS, check=False,
                                   env={name: value for name, value in os.environ.items() if name != "PYTHONPATH"})
        except (OSError, subprocess.SubprocessError):
            return ("galaius.agents.spawn_line", run_id)
        return lean if probe.returncode == 0 else ("galaius.agents.spawn_line", run_id)

    def claim(self, run_id: str) -> None:
        """`run_id`'s starting place held by this process from now on: the one that took it is returning (`Detached`)."""
        me = os.getpid()
        with self._places() as places:
            for index, place in enumerate(places):
                if place.run_id == run_id and place.state == "starting":
                    places[index] = place.model_copy(update={"holder": me, "holder_started": process_started(me)})

    def leave(self, run_id: str) -> None:
        """Its run is on record (counted from there) or never started: the place is free."""
        with self._places() as places:
            places[:] = [place for place in places if place.run_id != run_id]

    def let_go(self, run_id: str) -> None:
        """Run `run_id`'s resumed turn no longer waits: its queue is drained (`agent_queue.dispatch`), so its place, when
        it holds one for a resumed turn (`spawn` None), goes. Its holder is the PC's dispatcher, which lives on: never left
        to `_prune`, such a place would stay first in line, every resumed turn waiting behind it."""
        with self._places() as places:
            places[:] = [place for place in places if place.run_id != run_id or place.spawn is not None]

    def _settle(self, run_id: str, said: str) -> None:
        """`run_id`'s place failed, `said` why; lost (its asker told, `report_lost`) when it is a spawn whose run is not on record
        (2026-12-07: a queued spawn refused as it started stayed failed in the line, its asker never told)."""
        lost = reg.get_run(run_id) is None
        with self._places() as places:
            for index, place in enumerate(places):
                if place.run_id == run_id:
                    places[index] = place.model_copy(update={"state": "failed", "said": said[:500], "lost": lost and place.spawn is not None})

    def _exempt(self, run: reg.AgentRun) -> bool:
        """The owner's own runs and what is not a galaius process here (`_uncounted`), a light run (`takes_place`) and a run
        of an unqueued role: never held for a place."""
        return self._uncounted(run) or not takes_place(run) or run.agent in self.unqueued_roles

    def _uncounted(self, run: reg.AgentRun) -> bool:
        """The owner's own runs (`_owners`) and what is not a galaius process here: never held, the memory neither."""
        return run.kind != "process" or run.foreign or run.run_id in self._owners()

    def _unheld(self, run: reg.AgentRun) -> bool:
        """Never held, the memory neither: `_uncounted`, and a run of an unqueued role (`unqueued_roles`)."""
        return self._uncounted(run) or run.agent in self.unqueued_roles

    @contextmanager
    def resuming(self, run: reg.AgentRun) -> Iterator[bool]:
        """Whether `run`'s next turn may start now (`agent_queue.dispatch`, which asks again every `POLL_SECONDS` until it
        may). Its place waits in line like a spawn's, held by the dispatcher asking, and starts in the same order (or at
        once when it shares its parent's place); while the block starts the turn, the place is taken. A light run, never held
        for a place, is held by the agents' memory as its spawns are (`enter`): 2026-12-08, the memory pause held a queued
        spawn while such resumed turns started. A run of an unqueued role is held by neither (`_unheld`)."""
        exempt = self._exempt(run)
        if exempt and self._rule_hold(run) is None and (self._unheld(run) or self._memory_hold(small=True) is None):
            yield True
            return
        me = Host.holder()
        with reg.pinned_registry(), self._places() as places:
            # One never held for a place still never spends a login at his share (his own turn asks all the same), nor starts
            # past the memory's soft limit.
            hold = (self._turn_hold(run, places) if not exempt else self._rule_hold(run) if not self._probe(run, places) else None) \
                or (self._memory_hold(small=True) if exempt and not self._unheld(run) else None)
            place = next((place for place in places if place.run_id == run.run_id), None)
            if place is None or place.state == "failed":
                if place is not None:
                    places.remove(place)
                place = Place(run_id=run.run_id, asked_at=time.time(), state="waiting", knows_turns=True, knows_bound=True, holder=me,
                              holder_started=process_started(me), parent_run_id=run.parent_run_id, lineage=lineage(run.parent_run_id, *run.asked_by), folder=run.cwd,
                              yields=self._beside(agent_queue.items_locked(run.run_id)))
                place, _ = self._put(places, place)
            elif place.state == "waiting":
                place = self._yielding(places, place, self._beside(agent_queue.items_locked(run.run_id)))
                if not place.knows_bound:   # put in line by an older galaius
                    places[places.index(place)] = place = place.model_copy(update={"knows_bound": True})
            index = places.index(place)
            holds = self._every_login(run, hold) if hold is not None else ()   # what the native dispatcher waits on (`rust/front`, `Place::recheck`)
            said = Hold.said(holds) if holds else ""
            if place.state == "waiting" and (place.said, place.holds) != (said, holds):
                places[index] = place.model_copy(update={"said": said, "holds": holds})
                place, index = self._again(places, run.run_id)
            head = next((other for other in places if other.queued()), None)
            # At the head, it publishes as a full waiter does: with a resumed turn first in line and silent, every lean
            # waiter read the line as headless and started its 300 MB full waiter every 30 s (2026-11-26, ten of them
            # held two cores).
            admitted = hold is None and place.state == "waiting" and (exempt or self._judged(places, place, first=head is place))
            if admitted:
                starter = os.getpid()   # gone before the turn is on record, its place goes with it
                places[index] = place.model_copy(update={"state": "starting", "holder": starter, "holder_started": process_started(starter)})
        try:
            yield admitted
        finally:
            if admitted:
                self.leave(run.run_id)

    def _turn_hold(self, run: reg.AgentRun, places: list[Place]) -> Hold | None:
        """Why `run`'s next turn may not start now (`admission.turn_hold`); asked under its record lock (`agent_queue.dispatch`)
        and the line's (`places`). His own turn passes a login's pause alone (`_probe`)."""
        hold = turn_hold(run.provider, run.subscription_id, self.memory) or self._rule_hold(run)
        return None if hold is not None and hold.reason != "memory" and self._probe(run, places) else hold

    @staticmethod
    def _rule_hold(run: reg.AgentRun) -> Hold | None:
        """`run`'s login at a share of his switch rule where this PC steers it, the walk having moved it nowhere
        (`agent_queue.dispatch`): its turn waits, never spends it."""
        if run.origin != "pc":
            return None
        return Hold.switch_rule(run.provider, run.subscription_id, SwitchPolicy.current(online=False), walked=False)

    @staticmethod
    def _every_login(run: reg.AgentRun, hold: Hold) -> tuple[Hold, ...]:
        """`hold` and, for a usage limit, the ones on every other login `run`'s next turn could take (`walk.logins_of`): the line
        names each with its reopening (the turn moves to the first that opens, `agent_queue.dispatch`)."""
        if hold.reason != "usage_limit":
            return (hold,)
        rule = SwitchPolicy.current(online=False)
        others = (Hold.usage(run.provider, login) or Hold.switch_rule(run.provider, login, rule, walked=login != run.subscription_id)
                  for login in walk.logins_of(run, run.provider))
        return (hold, *(other for other in others if other is not None))

    @staticmethod
    def _beside(items: Sequence[agent_queue.QueueItem]) -> bool:
        """Whether a run of these queued `items` has nothing to do but say words asked beside someone's work (`Place.yields`)."""
        pending = [item for item in items if item.state == "pending"]
        return bool(pending) and all(item.message_id.startswith(BESIDE) for item in pending)

    @staticmethod
    def _probe(run: reg.AgentRun, places: list[Place]) -> bool:
        """`run`'s next turn is the person's own (his « Continuer », a message he typed: `PERSON_SENDER`) and no run of its
        login works or is starting here now: it asks the vendor again. A usage window reopens before the instant it named
        (« resets 1:40pm » heard, the login answering well before); a login he signed in again answers.
        Answered, the pause lifts for every run (`quota.lifted_after`, `quota.login_back`); refused, its new refusal pauses
        them again. Read under its record lock and the line's, so two of his turns never both pass."""
        pending = next((item for item in agent_queue.items_locked(run.run_id) if item.state == "pending"), None)
        if pending is None or pending.sender != reg.PERSON_SENDER:
            return False
        starting = [reg.get_run(place.run_id) for place in places if place.state == "starting" and place.run_id != run.run_id]
        working = [other for other in reg.running_runs() if other.run_id != run.run_id and other.working()]
        return not any(other is not None and other.provider == run.provider and other.subscription_id == run.subscription_id
                       for other in (*working, *starting))

    def waits(self, run_id: str) -> str | None:
        """Where `run_id`'s next turn stands when it waits (`agents send`): its place's line, or, its dispatcher not having
        asked yet, the one it is about to join, at the rank `resuming` gives it (`_rank`, then the person's priorities); None
        when it starts now (or the run is at work: what is sent reaches its turn running)."""
        run = reg.get_run(run_id)
        if run is None or self._unheld(run) or run.working():
            return None
        if self._exempt(run):
            return memory.line() if (memory := self._memory_hold(small=True)) is not None else None
        with self._places() as places:
            if (place := next((place for place in places if place.run_id == run_id), None)) is not None:
                return None if place.state == "starting" else self._said(places, place)
            if (memory := self._memory_hold()) is not None:   # past it no turn starts, whatever the line
                return memory.line()
            joining = Place(run_id=run_id, asked_at=time.time(), state="waiting", knows_turns=True, knows_bound=True, holder=0, holder_started=None,
                            parent_run_id=run.parent_run_id, lineage=lineage(run.parent_run_id, *run.asked_by), folder=run.cwd)
            line = list(places)
            joining, index = self._put(line, joining)
            ahead = sum(other.queued() for other in line[:index])
            if self._admits(places, run.parent_run_id, first=ahead == 0, behind=joining.behind(places)):
                return None
            return Admission(run_id=run_id, ahead=ahead, load=self.load(places)).sentence()

    @staticmethod
    def _match(places: list[Place], prefix: str) -> Place | None:
        """The one spawn not started whose run id starts with `prefix` (`agents list` prints 8 characters); None when none or several."""
        found = [place for place in places if prefix and place.asked() and place.run_id.startswith(prefix)]
        return found[0] if len(found) == 1 else None

    def _said(self, places: list[Place], place: Place) -> str:
        if place.state == "failed":
            return f"not started: {place.said}"
        if place.state == "starting":
            return "starting"
        if place.said:
            return place.said
        if (memory := self._memory_hold(small=place.role in PLACE_RULES.direction_roles)) is not None:
            return memory.line()
        ahead = [other.run_id for other in places if other.queued()].index(place.run_id)
        said = Admission(run_id=place.run_id, ahead=ahead, load=self.load(places)).sentence()
        if (priority := RunPriorities.seen().of(place)) is not None:
            said = f"{said}, devant les autres : {priority.why or 'priorité ' + ' / '.join(f'{number:g}' for number in priority.rank)}"
        return f"{said} — {STUCK}" if self._stuck(places) else said

    def _stuck(self, places: list[Place]) -> bool:
        """Every place is held by a team one of whose runs waits in line: should each wait for that run, none frees."""
        at_work = self._at_work(places)
        taken = at_work.taken

        def team(run_id: str) -> str:
            """The run in a place of its own whose team `run_id` is in (up its parents while they work here)."""
            seen = set()
            while (parent := taken.get(run_id)) in taken and run_id not in seen:
                seen.add(run_id)
                run_id = parent
            return run_id

        holders = {team(run_id) for run_id in taken}
        waiting = {team(place.parent_run_id) for place in places if place.queued() and place.parent_run_id in taken}
        return at_work.load(self.limit).full and bool(holders) and holders <= waiting

    def cancel(self, prefix: str, *, within: frozenset[str] | None = None) -> str | None:
        """Take a spawn not started out of the line (`agents stop`): its run id, None when none matches (or its parent
        is not in `within`, the asking team, when given)."""
        with self._places() as places:
            found = self._match(places, prefix)
            if found is None or found.state == "starting" or (within is not None and found.parent_run_id not in within):
                return None
            places.remove(found)
        return found.run_id

    def describe(self, prefix: str, *, within: frozenset[str] | None = None) -> str | None:
        """One line on a spawn not started (`agents events` / `agent_events`), None when none matches (or its parent is
        not in `within`, the asking team, when given)."""
        places = self._places_seen()
        found = self._match(places, prefix)
        if found is None or (within is not None and found.parent_run_id not in within):
            return None
        return self._said(places, found)

    def session(self, session_id: str | None) -> list[tuple[Place, str]]:
        """The spawns not started of conversation `session_id` (every one when None), each with its line (`describe`)."""
        places = self._places_seen()
        return [(place, self._said(places, place)) for place in places if place.asked() and place.state != "starting"
                and (session_id is None or (place.spawn is not None and place.spawn.session_id == session_id))]

    @staticmethod
    def _read_waited(run_id: str) -> None:
        """The logins spawn `run_id` waits on whose reading may be missing or past telling (never read; at a share naming no
        reset), read once more when their try is due (`usage_asks`): a start waits on a reading no runner may bring. Outside
        the line's lock."""
        place = next((place for place in _seen("spawn-line", Place) if place.run_id == run_id), None)
        if place is not None and (unread := [(hold.provider, hold.subscription) for hold in place.holds
                                             if hold.switch is not None and (hold.switch == "unread" or hold.until is None)]):
            usage_asks.read_now(unread, dict(Caller.environ()), SwitchPolicy.current(online=False))

    def _turn(self, run_id: str) -> Place | Literal["wait", "gone"]:
        """The waiter's look: `run_id`'s place, marked `starting`, when it may start now; else whether it waits or is gone
        (cancelled). The waiter holds the place from its first look on."""
        me = os.getpid()
        self._read_waited(run_id)
        with self._places() as listed:   # the run it takes over, read outside the lock below (`Spawn.taken_over`)
            asked = next((place.spawn for place in listed if place.run_id == run_id), None)
        gone = asked.taken_over() if asked is not None else frozenset()
        taken = asked is not None and (asked.closed() or self._done_elsewhere(run_id, asked))
        with self._places() as places:
            place = next((place for place in places if place.run_id == run_id), None)
            if place is None or place.state != "waiting" or place.spawn is None:
                return "gone"
            if taken:
                places.remove(place)
                return "gone"
            index = places.index(place)
            if place.holder != me or not place.knows_bound:
                places[index] = place = place.model_copy(update={"holder": me, "holder_started": process_started(me), "knows_bound": True})
            directs = place.role in PLACE_RULES.direction_roles
            if place.holds:   # held at launch: tried again once one of its logins may take a turn
                if all(hold.holding(self.memory, small=directs) for hold in place.holds):
                    return "wait"
                places[index] = place.model_copy(update={"holds": (), "said": ""})
                place, index = self._again(places, run_id)
            head = next(other for other in places if other.queued())
            free = place.role in self.unqueued_roles or directs and self._memory_hold(small=True) is None
            if not free and not self._judged(places, place, first=head.run_id == run_id):
                return "wait"
            # Its relation asked again as it starts: a run of a role keeping one may have started meanwhile.
            if (refused := place.spawn.relation_refusal([other for other in places if other.run_id != run_id], gone)) is not None:
                places[index] = place.model_copy(update={"state": "failed", "said": refused[:500], "lost": True})
                return "gone"
            places[index] = place = place.model_copy(update={"state": "starting"})
            return place

    def wait(self, run_id: str, *, lean: int | None = None, once: bool = False, command: tuple[str, ...] = ()) -> bool:
        """The waiter: once `run_id` may start, start it, then free its place; ends when the place is gone. `lean` (the pid of
        the lean or native waiter this is the child of): True, the place handed back to it, when the run may not start yet and
        `spawn_wait.verdict` says it need not be looked at every `POLL_SECONDS`, or at once when `once` (the native waiter, which
        judges the head's turn itself). `command`: this process's own arguments, when it is a waiter an update may replace
        (`_go_on_in_active`)."""
        line = self
        while True:
            _go_on_in_active(command)
            while (turn := line._turn(run_id)) == "wait":
                if lean is not None and os.getppid() == lean and (once or verdict(
                        reg.shared_state_seen(LINE_STATE), reg.shared_state_seen(READY_STATE), run_id, now=time.time(), since=time.time()) == "sleep"):
                    if self._hand_back(run_id, lean):
                        return True
                time.sleep(POLL_SECONDS)
                _go_on_in_active(command)
                line = SpawnLine.here() if self.live else self
            if turn == "gone":
                return False
            assert turn.spawn is not None
            try:
                asyncio.run(turn.spawn.start(run_id))
            except Paused as held:   # its logins paused meanwhile: back in line until one lifts
                self._defer(run_id, turn.spawn, held.holds, asker=None)
                time.sleep(POLL_SECONDS)   # never started again at once, whatever its holds read
                continue
            except Exception as error:  # every way a start fails: the place says why, the run id resolves to it
                self._settle(run_id, str(error) or type(error).__name__)
                return False
            self.leave(run_id)
            return False

    def _hand_back(self, run_id: str, parent: int) -> bool:
        """`run_id`'s place held by its lean waiter `parent` again, this process ending: False when `parent` is gone, the
        place staying this process's (handed to a dead pid it would be pruned, its run failed)."""
        if (started := process_started(parent)) is None or process_exited(parent):
            return False
        with self._places() as places:
            for index, place in enumerate(places):
                if place.run_id == run_id and place.state == "waiting":
                    places[index] = place.model_copy(update={"holder": parent, "holder_started": started})
        return True


def _go_on_in_active(command: tuple[str, ...]) -> None:
    """This waiter, started with `command`, becomes the active version's when an update came since: a start in line is launched by
    the version installed when its turn comes (2026-12-21: starts in line across an update went out on the exhausted model the
    version before still offered). In place on POSIX (same pid, still the holder of its place), as a child on Windows. Never one
    running from a checkout or another store."""
    if not command:
        return
    store, own = RuntimeStore.default(), Runtime.own()
    if own.path.parent != store.root:
        return
    try:
        active = store.active()
    except (OSError, ValueError):   # the pointer cannot be read: this version launches it
        return
    if active.path == own.path:
        return
    successor = [str(active.python), "-P", "-m", "galaius.agents.spawn_line", *command]
    if sys.platform == "win32":
        raise SystemExit(subprocess.run(successor, check=False).returncode)
    os.execv(successor[0], successor)


def main() -> None:
    arguments = sys.argv[1:]
    once = arguments[-1:] == ["--once"]
    arguments = arguments[:-1] if once else arguments
    lean = int(arguments[2]) if len(arguments) == 3 and arguments[1] == "--yields" and arguments[2].isdigit() else None
    if len(arguments) != 1 and lean is None or once and lean is None:
        raise SystemExit("usage: python -m galaius.agents.spawn_line RUN_ID [--yields WAITER_PID [--once]]")
    Caller.serve_none()   # started from whichever process asked or held its place: its run's login and parent are the records', never its own (`run_agent`)
    share_malloc_arenas()  # one waiter per spawn in line, 12 threads each: ~120 of its 252 MB sat in their arenas (2026-11-09)
    RuntimeStore.default().register(Runtime.own(), os.getpid())  # its runtime stays until it ends
    raise SystemExit(YIELDED if SpawnLine.here().wait(arguments[0], lean=lean, once=once, command=tuple(sys.argv[1:])) else 0)


if __name__ == "__main__":
    # Through the module every other one imports (`agent_queue`, the same).
    from galaius.agents.spawn_line import main as served
    served()
