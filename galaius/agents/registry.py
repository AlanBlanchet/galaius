"""On-disk record of every agent run: what is running, who started it, what it cost.

Cross-process by design — the CLI spawns, the VS Code extension reads, another shell stops. The
default is ``~/.galaius/out/agents``; disposable test and harness processes set
``UserPaths.AGENTS_OVERRIDE``, and every participant a process starts gets its registry
(``participant_environment``), so they share an isolated one. It is never
``debug_dir``-relative: two processes disagreeing about where to look is exactly how metering
broke before (0ef5fa4), and ``server_registry`` pins its own path for the same reason.

Status is DERIVED from the pid on every read. A record cannot assert it is still running — a
killed agent reports as interrupted instead of spinning forever in the UI.
"""

import faulthandler
import functools
import gc
import hashlib
import inspect
import json
import logging
import math
import os
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from pathlib import Path, PurePosixPath
from types import EllipsisType
from typing import TYPE_CHECKING, Any, BinaryIO, ClassVar, Literal, NamedTuple, Self, Unpack
from uuid import UUID

from pydantic import ConfigDict, BaseModel, Field, PrivateAttr, TypeAdapter, ValidationError, ValidationInfo, field_validator
from galaius.agents.limits import walk
from galaius.agents.limits import quota
from galaius.usage_dialects import CountedTokens, OlderTokens
from galaius_core import LentPlaces, SubscriptionLimits, OPEN_MAX, OwnerQuestion, RunResult, SettledQuestion, ASKED_BY_MAX, LaunchSkipReason, ReasoningLevel, RecordedReasoning, FILE_KEY, KEPT_FILE_MAX, MACHINE_AGENT_MEDIA, MEDIA_KEY, file_key, MODEL_ID_MAX, OWNER_MAKER, AttachedFile, FileStory, HandedFile, AgentMedia, AgentRevisionRef, ContextGauge, PromptExecutionRef, RunReplacement, StopActor, TokenCounts, UsageWindow

from galaius.agents.transport.codex_items import WEB_TOOLS
from galaius.agents.transport.events import (
    CONTEXT_FIELDS, PERSON_SENDER, AgentEvent, SESSION_SENDER_PREFIX, is_session_sender, session_sender, MessageFields, RunCut, TurnOutput, UsageLedger, WakeReply, answered_line, its_work, model_spoke,
    received, stream_lines,
)
from galaius.agents.turns.call_title import CallTitle, kept as titles_kept
from galaius.agents.catalog.connection import CatalogConnection
from galaius.account.caller import Caller
from galaius.account.holdings import AccountHoldings
from galaius.agents.limits.ceiling import contained, end_run_scope, is_run_scope, run_scope_name
from galaius.agents.providers import PROVIDERS, AgentProvider, DeniedTool, held_environment
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionRefused
from galaius.agents.catalog.community import CommunityAgent
from galaius.isolation.fence import FenceSpec
from galaius.host import person_desktop, person_session
from galaius.config.place_rules import PLACE_RULES
from galaius.host.awake import Awake
from galaius.host.paths import UserPaths
from galaius.host.file_lock import LockTimeout, SoleHolder, exclusive
from galaius.host.file_stamp import FileStamp, StampedReads
from galaius.host.folder_changes import FolderChanges
from galaius.host.pinned_directory import DescriptorDirectory, PinnedDirectory
from galaius.host.private_files import PRIVATE_FILES
from galaius.host.processes import Detached, RunScope, RunStarts, detached_options, end_process_tree, platform_signals, process_ancestry, process_started, process_unit, return_free_memory
from galaius.host.uploads import Sender
from galaius.upgrade.store import active_interpreter
from galaius.mcp.registry import (
    _alive,  # generic pid liveness (Windows-safe, no signal sent)
)

#: `AgentRun.pending_move` to this PC's own login of its CLI (no subscription): his pick of the PC login in a conversation.
OwnLogin = Literal["own_login"]
OWN_LOGIN: OwnLogin = "own_login"

if TYPE_CHECKING:
    from galaius.agents.agent_queue import QueueItem  # imports this module at run time

RunStatus = Literal[
    "starting", "running", "waiting", "done", "failed", "cancelled", "interrupted", "stopped",
    "foreign",
]
#: The word older records used for "its process is gone and nothing recorded an ending". Coerced
#: at the typed edge (`AgentRun.settled_word`) so a record written months ago still reads.
_LEGACY_INTERRUPTED = PLACE_RULES.formerly_interrupted
#: Statuses that mean the run will never do anything again.
TERMINAL_STATUSES: frozenset[str] = frozenset(PLACE_RULES.terminal_statuses)
RunKind = Literal["process", "conversation", "provider_child"]
#: Who started a run: `pc` a terminal or an agent of this PC's owner; `web` his server, with the logins he offers (or one it
#: has since moved); `workflow` a server step naming none: it and its children never leave the login they start on.
RunOrigin = Literal["pc", "web", "workflow"]
#: What cut a run from outside its work (`cut_cause`): its program's word (`RunCut`), its process gone with no word of
#: its own, a signal nobody it answers to sent, or a provider that never answered a turn that had done nothing yet.
CutCause = Literal["login_lost", "usage_limit", "network_lost", "overloaded", "process_gone", "killed", "model_refused", "no_response"]
#: A cut the build before it cannot read, written as the nearest cut that build reads, its own word kept beside in `<field>_exact`
#: (`AgentRun.written`, read back by `AgentRun._older`): a rolled-back runtime still lists, stops and resumes a run cut by an
#: overloaded API instead of dropping its record as unreadable. Goes with `OlderTokens` once no PC runs the older build.
OLDER_READER_CUT: dict[str, str] = {"overloaded": "network_lost", "model_refused": "process_gone", "no_response": "network_lost"}
#: Where a record holds a cut: the field, and the nested record it sits in (None: the run's own).
CUT_FIELDS: tuple[tuple[str | None, str], ...] = (None, "resumed_cut"), ("stream_digest", "cut")
#: The suffix of the field beside a cut written as an older word.
EXACT = "_exact"
#: How a cut run comes back (`cut_resume`): `itself` with no one's action, `sign_in` once its login is signed in again.
CutResumes = Literal["itself", "sign_in", "relaunch"]
ConnectionMode = Literal["local_session", "api"]
ChargePath = Literal[
    "subscription_quota", "usage_credit", "metered_api", "local_compute", "unknown"
]
CostCertainty = Literal["known", "unknown"]
AggregateChargePath = ChargePath | Literal["mixed"]
ConversationCapability = Literal[
    "streaming", "resume", "cancel", "approvals", "collaboration"
]
_RUN_ID = re.compile(r"^[A-Za-z0-9._:@+-]{1,160}$")
#: A run's message queue beside its record (`agent_queue`): a `.json` file that is no run record.
QUEUE_SUFFIX = ".queue.json"
_SESSION_ID: ContextVar[str | None] = ContextVar("agent_session_id", default=None)


class LaunchCandidate(BaseModel):
    """One (provider, model) pair from the ranked list a launch walks in order.

    ``rank`` is the position of the catalog row; two providers able to run the same row share it,
    so the record shows which CLI was preferred for one model and which model over another.
    """

    model_config = {"frozen": True, "extra": "forbid"}

    provider: str = Field(min_length=1)
    #: What the CLI is asked for — bare id for a native model, `provider/id` for a routed one.
    model: str = Field(min_length=1)
    #: `<catalog provider>/<id>`; None when a plain id outside the catalog is passed through.
    catalog_id: str | None = None
    rank: int = Field(ge=0)


#: The `LaunchCandidate` values records name, one instance each: a record lists the ranked candidates of its launch
#: (14 on average, 10 of a record's 23 KB), and the cached records of 5.4k runs held 55 MB of equal frozen copies in every
#: process that lists runs (2026-11-24, dispatcher 435 MB at rest).
_CANDIDATES: dict[LaunchCandidate, LaunchCandidate] = {}


class SkippedCandidate(BaseModel):
    """A candidate the launcher did not start.

    ``reason`` stays a stable machine code. ``message`` is the sentence shown to a person; old
    records may have no message and remain readable.
    """

    model_config = {"frozen": True, "extra": "forbid"}

    candidate: LaunchCandidate
    #: Why a ranked candidate was passed over. Every value but one is a fact about this machine or
    #: the caller's request, checked BEFORE anything ran: a denial or failure once the child could
    #: act is otherwise a run outcome, recorded on that run, never a reason to try the next
    #: candidate. "quota_exceeded" is the one exception: a provider refusing "you've reached your
    #: <model> limit, switch to another model" is unavailable for THIS candidate the same as a
    #: missing CLI, discovered moments after the child starts rather than before — so it falls
    #: through too, never relaxing the criterion (#181).
    reason: LaunchSkipReason
    message: str = ""
    #: When a `quota_exceeded` candidate may be tried again (epoch seconds); None for every other
    #: reason, and on records written before this field.
    until: float | None = None


class FellBack(BaseModel):
    """A turn a provider's usage limit refused before it answered, sent again at once on another model (`agent_queue`): the
    model that refused it, the model family's pool when the vendor named one (`quota.POOLS`), and when the vendor says that
    pool reopens (epoch seconds; None: it named none). The run's own `model` is what the turn ran on instead."""

    model_config = {"frozen": True, "extra": "forbid"}

    model: str
    pool: str | None = None
    resets_at: float | None = None


class Interruption(BaseModel):
    """How a run's process went away when it never said how it ended itself (status `interrupted`), as
    the system recorded it: the journal of the systemd unit that held it (`AgentRun.unit`) when it can
    be read, else the moment this machine saw the pid gone. Written once, on the record, so every
    reader (CLI, panel, a mirror on another host) says the same cause."""

    model_config = {"frozen": True, "extra": "forbid"}

    #: `out_of_memory`: the kernel or systemd-oomd killed it for memory; `process_gone`: nothing
    #: recorded why — a kill, a crash, a closed terminal.
    cause: Literal["out_of_memory", "process_gone"]
    #: When (epoch seconds): the unit's last journal line, else when it was first seen gone.
    at: float
    #: `journal` = the system recorded it; `observed` = noticed missing, so `at` is an upper bound.
    source: Literal["journal", "observed"]

    #: The unit's ending lines: `Failed with result 'oom-kill'`, systemd-oomd's « killed N process(es) »,
    #: and the kernel's « A process of this unit has been killed by the OOM killer » (a run scope with
    #: `OOMPolicy=continue` loses that one process and does not fail).
    _OOM_RESULT: ClassVar[str] = "oom-kill"
    _OOM_KILLED: ClassVar[frozenset[str]] = frozenset({"d989611b15e44c9dbf31e3c81256e4ed", "fe6faa94e7774663a0da52717891d8ef"})
    #: systemd's « Started <unit> » line: about the unit, never about how it ended.
    _STARTED: ClassVar[str] = "39f53479d3a045ac8e11786248231fbf"
    _JOURNAL_TIMEOUT: ClassVar[float] = 5.0

    @classmethod
    def observe(cls, unit: str | None, *, now: float, since: float = 0.0) -> Self:
        """The cause the journal holds for `unit`, else `process_gone` observed at `now`. Only an OOM
        line from `since` on (the run's last output) counts: a child killed earlier while the agent
        carried on did not end the run."""
        lines = cls._journal(unit) if unit else []
        ended = [line for line in lines if line.get("MESSAGE_ID") != cls._STARTED]
        if not ended:
            return cls(cause="process_gone", at=now, source="observed")
        oom = any(
            (line.get("UNIT_RESULT") == cls._OOM_RESULT or line.get("MESSAGE_ID") in cls._OOM_KILLED)
            and cls._at(line) >= since
            for line in ended
        )
        at = max(cls._at(line) for line in ended)
        return cls(cause="out_of_memory" if oom else "process_gone", at=at or now, source="journal")

    @staticmethod
    def _at(line: dict) -> float:
        """A journal line's time, epoch seconds."""
        return int(line.get("__REALTIME_TIMESTAMP") or 0) / 1e6

    @classmethod
    def _journal(cls, unit: str) -> list[dict]:
        """The user journal's lines about `unit` (what the service manager said of it), [] when unreadable."""
        journalctl = shutil.which("journalctl")
        if journalctl is None:
            return []
        try:
            done = subprocess.run(
                [journalctl, "--user", "--all", "--no-pager", "-o", "json", f"USER_UNIT={unit}"],
                capture_output=True, text=True, timeout=cls._JOURNAL_TIMEOUT, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        lines = []
        for text in done.stdout.splitlines():
            try:
                line = json.loads(text)
            except ValueError:
                continue
            if isinstance(line, dict):
                lines.append(line)
        return lines

    def describe(self) -> str:
        """One line a person reads: « killed: out of memory at 14:03 » / « process gone at 14:03 »."""
        at = time.strftime("%H:%M", time.localtime(self.at))
        return f"killed: out of memory at {at}" if self.cause == "out_of_memory" else f"process gone at {at}"


class StreamDigest(BaseModel):
    """What a run's own streams said, kept on its record with the stream state it was read from.

    The streams only grow, so an equal ``source`` (each stream's size and mtime, and the code that
    reads them) means a re-parse would say exactly this again: listing a settled run reads its
    record, never its transcript. Re-parsing every transcript cost a minute of CPU per listing at
    a few thousand runs."""

    source: str
    events: bool = False
    #: The stream's own ending (`ending_of`); None while the stream is mid-work.
    ending: Literal["done", "error"] | None = None
    ending_text: str = ""
    #: What cut that ending's turn from outside its work (`AgentEvent.cut`); None: no cut, or mid-work.
    cut: RunCut | None = None
    #: That turn produced something before it ended (`TurnOutput`). True where it was not kept: read as such, it is never run again.
    produced: bool = True
    #: The raw stream line its newest turn's answer sits on (`answered_line`); None mid-work.
    answered: int | None = None
    cost_usd: float | None = None
    #: The tokens its events count (`AgentEvent.usage`, summed).
    usage: CountedTokens
    #: The context gauge its events fold to (`AgentEvent.gauge_onto`).
    context: ContextGauge = ContextGauge()
    #: `AgentRun.compacted_to` as its events say it.
    compacted_to: int | None = None
    #: Newest non-empty event summary; None when no event summarises to anything.
    last: str | None = None

    @classmethod
    def of(cls, source: str, events: Iterable[AgentEvent], viewer: str) -> Self:
        """Folded as the events come (`StreamReader`), none held but the newest ones its last line may need: a digest
        costs a line's memory, whatever the run's transcript grew to."""
        seen, cost, usage, context = False, None, TokenCounts(), ContextGauge()
        work = answer = None  # its newest event about its own work (`ending_of`), the same past the messages sent to it (`answered_line`)
        compacted: int | None = None
        output = TurnOutput()
        said: list[AgentEvent] = []  # its newest event that summarises to something without a lookup, then the messages after it
        for event in events:
            seen = True
            if event.cost_usd is not None:
                cost = (0 if cost is None else cost) + event.cost_usd
            usage += event.usage
            context = context.model_copy(update=event.gauge_onto(context))
            if event.kind != "message":
                output.feed(event)
            if its_work(event, viewer):
                work = event
                if not received(event, viewer):
                    answer = event
            if event.kind == "compacted":
                compacted = event.context_tokens
            if event.kind != "message" and event.summary(viewer=viewer):
                said = [event]
            else:
                said.append(event)
        ending = work if work is not None and work.kind in ("done", "error") else None
        return cls(
            source=source, events=seen, context=context,
            ending=ending.kind if ending is not None else None,
            ending_text=(ending.text or "") if ending is not None else "",
            cut=ending.cut if ending is not None else None,
            produced=ending is None or output.produced(ending.text or ""),
            answered=answer.raw_index if answer is not None and answer.kind == "done" else None,
            cost_usd=cost, usage=usage,
            last=next((line for e in reversed(said) if (line := e.summary(viewer=viewer))), None),
            compacted_to=compacted,
        )


#: The longest refusal a relaunch keeps, in its CLI's words (`Relaunch.said`).
RELAUNCH_SAID_MAX = 300


class Relaunch(BaseModel):
    """The run whose brief a run took (`AgentRun.relaunched_from`): its plan's limit refused it before its first turn did
    anything (`relaunch_owed`), and its brief started again on the next ranked model (`spawn_line.Spawn.relaunching`)."""

    model_config = ConfigDict(frozen=True)
    run_id: str
    provider: str
    model: str | None = None
    #: The refusal, as its CLI said it; for a `fault`, the error its resume raised.
    said: str = Field(default="", max_length=RELAUNCH_SAID_MAX)
    #: `refused`: its plan's limit refused it before it started. `fault`: this computer's own code raised resuming it
    #: (`limits.fallback.relaunch_fresh`), so a fresh run of its role carries its last report and the message it could not take.
    cause: Literal["refused", "fault"] = "refused"
    #: Every (provider, model) that refused this brief along its relaunches, this one's last: none is started again
    #: (`run_agent`'s `passed_over`), so a chain ends once the ranked list has no other.
    passed_over: tuple[tuple[str, str | None], ...] = ()

    @classmethod
    def of(cls, run: "AgentRun") -> "Relaunch":
        """`run`'s brief as relaunched: its refusal, and every model that refused it so far, its own included."""
        said = " ".join((run.stream_digest.ending_text if run.stream_digest is not None else "").split())[:RELAUNCH_SAID_MAX]
        before = run.relaunched_from.passed_over if run.relaunched_from is not None else ()
        return cls(run_id=run.run_id, provider=run.provider, model=run.model, said=said,
                   passed_over=tuple(dict.fromkeys((*before, (run.provider, run.model)))))

    def line(self, agent: str | None) -> str:
        """What its relaunch says of it: which run, which model refused, in the vendor's words."""
        refused = f"{self.provider}/{self.model}" if self.model else self.provider
        if self.cause == "fault":
            return f"relaunched from {agent or 'agent'} {self.run_id[:8]}: it could not be resumed ({self.said}); this run carries its last report"
        return f"relaunched from {agent or 'agent'} {self.run_id[:8]}: {refused} refused it before it started ({self.said})"


def record_relaunch(relaunch: Relaunch, run_id: str) -> None:
    """Run `run_id` started with the brief `relaunch` names: each records the other (`relaunched_from`, `replaced_by`)."""
    with record_lock(run_id):
        relaunched = _merge_record_locked(run_id, {"relaunched_from": relaunch.model_dump(mode="json")})
    with record_lock(relaunch.run_id):
        stored = _read_record(relaunch.run_id)
        if stored is not None and stored.replaced_by is None:
            model = relaunched.model if relaunched is not None else None
            replacement = RunReplacement(run_id=run_id, provider=relaunched.provider if relaunched is not None else relaunch.provider,
                                         model=model[:MODEL_ID_MAX] if model else None)
            _merge_record_locked(relaunch.run_id, {"replaced_by": replacement.model_dump(mode="json")})


class HeldTo(BaseModel):
    """The connector folders a run's CLI session was made under (`own_chain`): nothing it read before is in it."""

    model_config = ConfigDict(frozen=True)

    limits: tuple[str, ...]
    #: Its whole conversation was, from its first word: one started again on the same record keeps its older lines.
    whole: bool


class NewSession(BaseModel):
    """The CLI session a run went on in, leaving the one before (`own_chain.at_turn`), and the line of its raw stream it begins at."""

    model_config = ConfigDict(frozen=True)

    session: str
    line: int


class AgentRun(OlderTokens, ContextGauge):
    """One supervised run.

    ``run_id`` is Galaius's owned registry identity. ``provider_session_id`` is the vendor
    identity used for continuation; Claude lets us make those equal, Codex does not.
    """

    run_id: str
    kind: RunKind = "process"
    #: None: not recorded (an older galaius, a session found here): it leaves a login as one of the web does (`walk.of_run`).
    origin: RunOrigin | None = None
    #: The words of its task the person wrote himself: as the web's signed start said (`AgentStartSpec.origin`: all of a
    #: `typed` one, the `own_words` of a `carried` one), or all of one he asked at his own terminal (`messaging.Asker`); "" for
    #: any other start: a workflow step, a script's, a test's, an agent's, a successor's.
    own_task: str = ""
    #: Why it was started beside the agents of its role its conversation already had (`spawn_line.StartNew`); "" when there was none.
    beside: str = ""
    #: What `task` is for, in the few words its caller gave for the person (`call_title`); "": it gave none, its role's name stands alone.
    title: str = Field(default="", exclude_if=lambda value: not value)
    #: The title of each call it took, by the message that handed it (`CallTitle`), the newest `call_title.TITLES_KEPT`.
    titles: tuple[CallTitle, ...] = Field(default=(), exclude_if=lambda value: not value)
    provider: str
    name: str
    task: str = ""
    #: The images its brief showed, by their name among its media (`RunMedia`).
    media: tuple[str, ...] = ()
    cwd: str = ""
    #: The repo/package the run belongs to — the grouping unit, derived from `cwd` at registration
    #: so it survives even if the directory is later moved or deleted.
    project: str = ""
    pid: int | None = None
    #: When `pid`'s process started (`process_started`), recorded with it: a pid the system has since
    #: given to another process is not this run's (Windows reuses pids within minutes). None when
    #: unknown (a record from before it was kept, or a system without start times).
    pid_started: int | None = None
    #: The raw stream line the turn `pid` runs began at (`begin_turn_locked`): an answer before it is an earlier turn's,
    #: never this process's (`resting`). None: its first turn, or a record written before it was kept.
    turn_from: int | None = None
    #: The run's own scope holding `pid` (`own_scope`), recorded with it: the journal says how that unit ended
    #: (out of memory) under its name, never under the pid. None off systemd or until it is known.
    unit: str | None = None
    #: The scopes its turns ran in, each with the InvocationID the user manager started it under, the last `SCOPES_KEPT`
    #: (`_learn_scopes`), and of each scope a job of it announced before moving into it (`announce_scope`): what tells a
    #: scope this run was started in from one another process named like it (`RunScope.unmade`); a process an earlier turn left in its scope still acts as this run.
    scopes: tuple[RunScope, ...] = ()
    #: How its process went away when it ended without saying so (`interrupted`); None otherwise.
    interruption: Interruption | None = None
    lifecycle_token: str | None = Field(
        default_factory=lambda: secrets.token_hex(16), min_length=1, max_length=80,
    )
    model: str | None = None
    #: The DEFINITION this run is — a name the provider resolves to a file holding its system
    #: prompt and tool set (Claude Code: ``~/.claude/agents/<agent>.md``). None for a plain run.
    #: Without it a run knows its label but not what it actually IS, so nothing can link to it.
    agent: str | None = None
    agent_ref: AgentRevisionRef | None = None
    #: Whoever started it named that revision while its role already had a newer one: a person's message never moves it
    #: (`turns.revision`). A run recorded before this was kept says False.
    revision_chosen: bool = False
    #: Where that definition's system prompt actually lives, resolved at registration. The name
    #: alone is answerable only by a caller that can import this module and ask the provider —
    #: and the panel reads these records straight off disk, so a name it can't resolve is a link
    #: it can't offer. Recorded, not derived on read, so it survives the file being moved later.
    definition_path: str | None = None
    #: How much autonomy this run was GIVEN, when the choice was made explicitly. Recorded because
    #: it answers "why did that one stop to ask" / "why did that one just do it" — a question
    #: about a run you're watching that nothing else on the record answers. None means nobody
    #: chose, so the CLI's own configured default applied.
    permission_mode: str | None = None
    #: Only an explicitly recorded opt-in may add the launcher mesh on resume.
    mesh_enabled: bool = False
    #: What the OS fence of every turn is built from, at that turn, from the levels as they are then
    #: (`galaius.isolation.fence`); None: unfenced. Held here, in the runner's store, never inside a fence.
    fence: FenceSpec | None = None
    #: Where in the files its usage is read from (its raw stream, its session record: path -> byte offset) the readings
    #: start being its CURRENT subscription's: set when it moved to another (`repin`), so the old one's never cap it.
    usage_from: dict[str, int] = Field(default_factory=dict)
    parent_run_id: str | None = None
    root_run_id: str | None = None
    #: Owning caller conversation, independent of run genealogy and the child's vendor session.
    session_id: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9._:@+-]+$")
    #: The conversation its transcript continues when that one was recorded under another session: an editor
    #: conversation the person continues from the web (`EditorConversations._continued`), carried to a run that takes
    #: over from it (`relations.succeed`). The runs of that conversation are this run's own (`conversation_ids`).
    continues_session: str | None = Field(default=None, min_length=1, max_length=160, pattern=r"^[A-Za-z0-9._:@+-]+$")
    spawned_by_event_id: str | None = None
    provider_session_id: str | None = None
    provider_turn_id: str | None = None
    connection: ConnectionMode | None = None
    requested_model: str | None = None
    requested_criterion: str | None = None
    reasoning: str | None = None
    #: The effort a person set on this conversation (`AgentMessageSpec.reasoning`): its turns run at it over its role's.
    reasoning_set: RecordedReasoning = None
    #: A policy resolved while this session was already active. The vendor queue keeps the
    #: current session settings, so this is deliberately separate from the effective fields above.
    pending_model: str | None = None
    pending_criterion: str | None = None
    pending_reasoning: str | None = None
    #: The ranked list this launch walked and the entries passed over before the one that ran.
    #: Records written before ranking existed load as empty tuples.
    candidates: tuple[LaunchCandidate, ...] = ()
    skipped: tuple[SkippedCandidate, ...] = ()

    @field_validator("candidates", mode="after")
    @classmethod
    def _shared_candidates(cls, candidates: tuple[LaunchCandidate, ...]) -> tuple[LaunchCandidate, ...]:
        return tuple(_CANDIDATES.setdefault(candidate, candidate) for candidate in candidates)

    denied_tools: tuple[DeniedTool, ...] = ()
    #: The tools its CLI serves it in its last turn, when that CLI enforces the list exactly (`AgentProvider.exact_tools`); None: not
    #: limited, or limited only by a coarser sandbox. What the line reads to know a run can start no process (`takes_place`).
    #: `tools` below: the ones it used.
    served_tools: tuple[str, ...] | None = None
    prompt: PromptExecutionRef | None = None
    cataloged_at: float | None = None
    charge_path: ChargePath = "unknown"
    cost_certainty: CostCertainty = "unknown"
    capabilities: list[ConversationCapability] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    started_at: float = 0.0
    finished_at: float | None = None
    #: When the run had ended, while a message wakes it (`begin_resume_locked`) and no turn has started yet: a stop then puts this
    #: back as its end (`stop`), so a run that never worked again hands nothing back to its askers. Cleared as a turn begins.
    woken_from: float | None = None
    #: When its last turn ended, kept from the first message that wakes it (`begin_resume_locked`) until a turn begins: a resume
    #: that fails before any turn dates its own failure in `finished_at`, though nothing was asked of its vendor.
    last_turn_end: float | None = None
    exit_code: int | None = None
    #: How this PC's runner resumes it by itself, a cut having stopped it (`cut_resume`): `itself` from `resume_at` on,
    #: `sign_in` once its login is signed in again here. Written and cleared by the runner only (`schedule_resumes`,
    #: `claim_resume`), cleared as a new turn begins; None: nothing resumes it but a person.
    resumes: CutResumes | None = None
    #: When the runner resumes it (`resumes` « itself »): at once for a process cut, at its usage limit's reset.
    resume_at: float | None = None
    #: When the runner last resumed it by itself (`claim_resume`), and for which cut (`resumed_cut`): cut again by
    #: the same cause within `RESUME_GRACE` of it, it is left to a person (`cut_resume`); a refusal naming a reset no
    #: later than it, or heard within `RESUME_GRACE` of it naming about this instant (the window did not reopen), too
    #: (`limit_resume_at`).
    resumed_at: float | None = None
    resumed_cut: CutCause | None = None
    #: Automatic resumes in a row for `resumed_cut` (`claim_resume`), back to 0 once a turn ends done: past
    #: `AUTO_RESUMES_PER_CUT`, a cut that keeps coming back (the same memory peak, a time limit) is left to a person.
    resumed_cuts: int = 0
    #: Times a PERSON resumed it after an ending that needed one (`note_hand_resume_locked`: his « Continuer », a message he sent a run
    #: that had been cut or had failed), never reset: the runtime's own resumes count in `resumed_cuts`. A record written before this
    #: field holds none: those resumes are unknown, never guessed. `hand_resumed_at`: the ending (`finished_at`) his latest answered.
    hand_resumes: int = 0
    hand_resumed_at: float | None = None
    #: The model a usage limit refused the latest turn on, which then ran on another (`FellBack`): written when the turn is
    #: sent again, kept through its fall-backs (the model he asked for, never an intermediate one), cleared by the next message
    #: this run takes. None: the latest turn was never refused by a limit.
    fell_back_from: FellBack | None = None
    #: True for a session galaius did NOT spawn — the user's own editor windows, surfaced so the
    #: supervisor shows the machine's real state rather than only its own children.
    foreign: bool = False
    #: The subscription every turn and child of this run runs on (`galaius.agents.limits.subscriptions`);
    #: None: this PC's default login.
    subscription: RunSubscription | None = None
    #: The subscription its children run on when its own is a key it took beside that login (a writing role's Mistral key
    #: under a Claude pin, `run._held_keys`): the key stays this run's alone. None: its children run on `subscription`.
    lends: RunSubscription | None = None
    #: A move asked while a turn worked (his pick in a conversation, `RunMove.resume` False): made once that turn ended,
    #: before its next one starts (`carry_held`), to a subscription or to this PC's own login (`OWN_LOGIN`); None once
    #: made, refused or asked back.
    pending_move: RunSubscription | OwnLogin | None = None
    #: The vendor login this run's provider authenticated as, as the launch read it (`run.py`'s auth
    #: cache); "" when that CLI tells none apart. Recorded because a model the vendor refuses is a fact
    #: about the LOGIN, and a refusal heard after the launch (`_remember_vendor_refusal`) has nothing
    #: else left to key it on.
    login: str = ""
    #: Who stopped it (`stop`): the person on the web, an agent, this PC's terminal, its agents switched off, a folder
    #: narrowed under it; None when nothing did, or its own subscription cap cut it. Cleared as a new turn begins.
    stopped_by: StopActor | None = None
    #: When a stop that holds it (`holds`: anyone's but an agent's) ended its work: no turn of it starts again until a
    #: person writes to it (his message, his « Continuer ») or a run it works for, itself not held, sends it work; what
    #: anything else sends it meanwhile (its agents' reports, a silence notice) waits in its queue and reaches it then
    #: (owner 2026-11-04: « I also stopped, but when i came back it actually continues working... And a subagent was still
    #: working... »). Kept across its ending; cleared as a new turn begins.
    held_at: float | None = None
    #: The run that took its task after it ended before its first turn (`take_over_refused`): no stop to continue, a
    #: launch that moved on. Cleared as a new turn begins: whatever ends a resumed turn is its own ending.
    replaced_by: RunReplacement | None = None
    #: The run whose brief it took, refused by its plan's limit before its first turn did anything (`Relaunch`).
    relaunched_from: Relaunch | None = None
    #: The community entry it runs (`galaius.agents.catalog.community`): every turn's prompt is rebuilt from it. Its `agent` is
    #: its caller's role, for what a launch decides alone: it plays no role (`plays`).
    community: CommunityAgent | None = None
    #: When its brief was relaunched on another model (`claim_resume`): once per run; a relaunch that could not start leaves
    #: it to its reset (`limit_resume_at`).
    relaunched_at: float | None = None
    #: Why its relaunch could not start (no other ranked model, every login paused past the line): its report says so.
    relaunch_refused: str = ""
    #: The other runs it works for, first asker first (`note_asker_locked`): each run that sent it work, and each run it
    #: said it works for (`galaius agents work-for`). Never itself nor its parent; kept across turns.
    asked_by: tuple[str, ...] = ()
    #: Those of `asked_by` it was launched for, kept as they were then: one that writes to it later is told from them.
    launched_for: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: What the person holds it to, as its session was made (`own_chain.at_turn`); None: nothing.
    held_to: HeldTo | None = Field(default=None, exclude_if=lambda value: value is None)
    #: Its session, when it left the first one its stream names; None: that first one.
    went_on_in: NewSession | None = Field(default=None, exclude_if=lambda value: value is None)
    #: The runs its ended turn's report is still to be handed to (`handback.owed_at_end`), written with that end in one
    #: write (`_merge_record_locked`): every reader of its record knows which runs a turn is coming for from the instant it
    #: reads ended, before the hand-back's look queues that turn. Emptied for a run once its report was handed, read, or
    #: found not to come (`report_settled`), and as its own next turn begins.
    report_owed_to: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: The run that took over from it (`relations.succeed`: a hand-off, its context full): what is handed back or sent
    #: to it reaches that run instead (`relations.live`), never resuming this one.
    successor: str | None = None
    #: Each `successor` it took its work back from, oldest first: the person wrote to it again and a turn of its own began
    #: (`begin_turn_locked`), so nothing sent to it goes to that run any more (`taken_by`). `successor` keeps naming the
    #: latest one: the runs of one conversation are found through it. 2026-12-24: a run the person had gone back to
    #: for three days, its agents' reports and every message to it still handed to the run that had taken over before.
    back_from: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: The size its last compaction left, as its CLI said (None: never compacted, or not said): near full, the compaction
    #: freed too little and its work goes to a new run (`relations.outgrown`).
    compacted_to: int | None = None
    #: When each run of its `asked_by` that it took over from a predecessor (`relations.succeed`) asked that predecessor
    #: what is still owed: the report reaches it until one answers that ask, never again for an ask answered before.
    inherited_asks: dict[str, float] = Field(default_factory=dict, exclude_if=lambda value: not value)
    #: The critical questions it put to the owner that he has not answered yet (`ask_owner`), oldest first: each a card in
    #: his conversation until a message from him carries its `answer_id` (`question_answered`), or it is withdrawn.
    asking: tuple[OwnerQuestion, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: Those of its questions that wait no more, answered or withdrawn, oldest first, the last `SETTLED_QUESTIONS_MAX`: the next
    #: one on the same thing in its conversation is refused with them (`ask_owner`).
    settled_questions: tuple[SettledQuestion, ...] = Field(default=(), exclude_if=lambda value: not value)

    #: What it made and what came out, for the person it works for (`result_write`), as its last turn that handed one over ended.
    result: RunResult | None = Field(default=None, exclude_if=lambda value: value is None)
    #: The one its turn under way hands over: it becomes `result` in the write that ends that turn (`_merge_record_locked`), never before.
    result_next: RunResult | None = Field(default=None, exclude_if=lambda value: value is None)

    #: The services its person gave its agent that a turn of it was told it holds (`note_given`), first told first: one it holds
    #: no more is named on its card (`relations.card`). On the record, so a conversation moved to another PC takes it along.
    given_services: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)

    status: RunStatus = "running"

    def plays(self, role: str | None) -> bool:
        """Whether its team hands it `role`'s work (takes it over, gives it the role's next task): a community agent plays
        none, whatever `agent` it runs as."""
        return bool(role) and self.community is None and self.agent == role

    @property
    def persons_own(self) -> bool:
        """A conversation of the person's own, started from the web: no run started it, and it is no community agent's. One without
        a parent that this computer started (`pc`) is an agent's too: a session in an editor or a terminal started it."""
        return self.origin == "web" and self.parent_run_id is None and self.community is None

    @property
    def sender(self) -> Sender:
        return Sender(run_id=self.run_id, conversation=self.session_id, folder=self.cwd, person=self.persons_own)

    @property
    def askers(self) -> frozenset[str]:
        """The runs it answers: its parent and every run it works for (`asked_by`)."""
        return frozenset(asker for asker in (self.parent_run_id, *self.asked_by) if asker)

    @property
    def taken_by(self) -> str | None:
        """The run its work is with now: its `successor`, unless it took that work back (`back_from`)."""
        return None if self.successor in self.back_from else self.successor

    @property
    def takers(self) -> tuple[str, ...]:
        """Every run that ever took over from it, oldest first: those it took its work back from, then its `successor`."""
        return tuple(dict.fromkeys((*self.back_from, *([self.successor] if self.successor else ()))))

    def prepare_continue(self) -> None:
        """His « Continuer » on this run, asked by every resume path (the web's `MachineAgents`, the CLI's `galaius agents
        resume`): refused, typed, only while its subscription is at one of HIS caps (`SubscriptionCapped`). A vendor's
        usage limit never refuses it: the reset it named is a forecast (« session limit · resets 1:40pm » heard, the
        same login answering well before), so what this PC remembers against its login is dropped and the
        vendor answers the turn itself, unless a unit of its table can run (`walk.open_for`) or another login of its program was
        never read (`usage_asks`: its dispatcher reads it first); a refusal then is the run's ending again, its automatic
        resume rescheduled."""
        if self.status in {"running", "waiting"}:
            return
        if self.subscription is not None:
            self.subscription.check()
        from galaius.agents.limits import usage_asks   # noqa: PLC0415 — circular: usage_asks reads run records

        if walk.open_for(self) is None and not usage_asks.unread_for_resume(self):   # a unit that can run takes the turn: this one's notes are true
            quota.forget_login(self.provider, subscription=self.subscription_id, keep_pools=True)

    @property
    def in_place(self) -> bool:
        """Whether it continues his editor's own session (its provider session IS that conversation), never a copy of it nor a run
        that took one on under a session of its own."""
        return self.continues_session is not None and self.provider_session_id == self.continues_session

    @property
    def subscription_id(self) -> UUID | None:
        return None if self.subscription is None else self.subscription.subscription_id

    @property
    def next_subscription_id(self) -> UUID | None:
        """The subscription its next turn runs on, a move held for it included; None: this PC's own login (or lent)."""
        match self.pending_move:
            case None:
                return self.subscription_id
            case RunSubscription() as held:
                return held.subscription_id
            case _:
                return None

    @field_validator("unit")
    @classmethod
    def own_scope(cls, unit: str | None, info: ValidationInfo) -> str | None:
        """Only the run's own scope (`ceiling.is_run_scope`): a launcher's unit, as records written before this
        check hold, tells how the launcher ended, never this run."""
        return unit if is_run_scope(unit, info.data.get("run_id", "")) else None

    @field_validator("asked_by", "launched_for", mode="before")
    @classmethod
    def run_ids(cls, value: object) -> object:
        """Only run ids, the first `ASKED_BY_MAX`: a record edited by hand never breaks the PC's run list
        (`MachineAgentRun.asked_by` reads them as UUIDs, bounded)."""
        if not isinstance(value, list | tuple):
            return value
        return tuple(asker for asker in value if isinstance(asker, str) and _is_run_id(asker))[:ASKED_BY_MAX]

    @field_validator("inherited_asks", mode="before")
    @classmethod
    def asks_of_run_ids(cls, value: object, info: ValidationInfo) -> object:
        """Only runs of its `asked_by` (run ids, at most `ASKED_BY_MAX`) with a time: a record edited by hand never breaks
        a reader."""
        if not isinstance(value, dict):
            return {}
        listed = set(info.data.get("asked_by", ()))  # an ask of a run it does not work for would be read by nothing
        return {asker: at for asker, at in value.items() if asker in listed and isinstance(at, int | float)}

    @field_validator("successor", mode="before")
    @classmethod
    def run_id_only(cls, value: object) -> object:
        """A run id or nothing: a record edited by hand never names a successor nothing can resolve."""
        return value if isinstance(value, str) and _is_run_id(value) else None

    @field_validator("status", mode="before")
    @classmethod
    def settled_word(cls, value: object) -> object:
        """One word for "gone without saying how it ended", whatever a record on disk spells."""
        return "interrupted" if value == _LEGACY_INTERRUPTED else value

    @classmethod
    def _older(cls, data: dict[str, Any]) -> dict[str, Any]:
        """A cut written as an older word with its own beside it (`OLDER_READER_CUT`) read as its own."""
        data = dict(data)
        for holder, field in CUT_FIELDS:
            target = data if holder is None else data.get(holder)
            if isinstance(target, dict) and f"{field}{EXACT}" in target:
                target = dict(target)
                target[field] = target.pop(f"{field}{EXACT}")
                if holder is None:
                    data = target
                else:
                    data[holder] = target
        return data

    @classmethod
    def written(cls, data: dict[str, Any]) -> dict[str, Any]:
        """`data` as it is written back: tokens in the one spelling, a cut the older build cannot read as the nearest it can."""
        data = dict(super().written(data))
        for holder, field in CUT_FIELDS:
            target = data if holder is None else data.get(holder)
            if not isinstance(target, dict):
                continue
            target = {key: value for key, value in target.items() if key != f"{field}{EXACT}"}
            if target.get(field) in OLDER_READER_CUT:
                target[f"{field}{EXACT}"], target[field] = target[field], OLDER_READER_CUT[target[field]]
            if holder is None:
                data = target
            else:
                data[holder] = target
        return data
    #: API-equivalent value of observed usage. The actual account impact is represented separately
    #: by ``charge_path`` and ``cost_certainty`` and remains unknown without provider evidence.
    cost_usd: float | None = None
    #: Cumulative token use — how much CONTEXT this run has consumed, which is invisible from a
    #: cost figure alone (two models at the same price consume very differently); always the sum
    #: over the run's events (`AgentEvent.usage`). None before its first counted token.
    usage: CountedTokens
    last: str = ""
    stream_digest: StreamDigest | None = None

    def working(self) -> bool:
        """On a turn now: running or waiting on its agents, its recorded process still that process."""
        return self.status in ("running", "waiting") and self.process_running()

    def process_running(self) -> bool:
        """Its recorded process still runs and is still that process, not a later one given its pid."""
        return bool(self.pid) and _alive(self.pid) and (
            self.pid_started is None or process_started(self.pid) == self.pid_started
        )

    def process_gone(self) -> bool:
        """Its recorded process ended for good: a pid and its start name one process, so no later look finds it again. False where
        the record or the system cannot tell the two apart (no start on record, a start that cannot be read now)."""
        if not self.pid or self.pid_started is None:
            return False
        return not _alive(self.pid) or (started := process_started(self.pid)) is not None and started != self.pid_started

    def handoff_header(self) -> str:
        """Registry-owned origin for an agent message or returned report."""
        identity = self.model_dump(mode="json", include={
            "run_id", "agent", "provider", "model", "reasoning", "requested_criterion",
            "cataloged_at",
        })
        identity["benchmark_evidence"] = "not recorded in this run; criterion is a selection rule, not a score"
        return "[Galaius agent provenance]\n" + json.dumps(identity, sort_keys=True) + "\n[Agent content]\n"

    @classmethod
    def from_foreign(cls, raw: dict) -> "AgentRun | None":
        """One of the user's OWN sessions, as reported by a provider's discovery.

        The class owns its own construction because this shape was being built in two places —
        the listing and the CLI's `agents discovered`, which the VS Code panel parses — with the
        same nine fields, the same id fallback and the same millisecond division duplicated. A
        field added here would reach one and not the other, and the panel would never notice the
        difference.

        None when the payload carries no session id: nothing to address it by, so it's not a run
        we can show, resume or stop.
        """
        sid = raw.get("sessionId") or raw.get("id")
        if not sid:
            return None
        cwd = raw.get("cwd") or ""
        return cls(
            run_id=sid,
            provider="claude",
            name=raw.get("name") or sid[:8],
            cwd=cwd,
            # Filed like every registered run is. Without this a foreign session had a working
            # directory and no project — visible in the flat list, invisible to the workspace
            # switcher, which groups by project. That is exactly "i have agents in the sheets
            # folder elsewhere, and i can't change and see how they work".
            project=project_for(cwd),
            pid=raw.get("pid"),
            lifecycle_token=None,
            started_at=(raw.get("startedAt") or 0) / 1000.0,
            last=raw.get("kind") or "",
            status="foreign",
            foreign=True,
        )


_FIXTURE_MODELS = {"openai/example-model", "fixture/local", "fixture-model"}


def _reject_unisolated_fixture_record(raw: dict) -> None:
    """Keep known harness identities out of the user's default run store.

    Checked at the one write point, so a model a fake provider reports AFTER launch is caught too.
    """
    if os.environ.get(UserPaths.AGENTS_OVERRIDE):
        return
    if str(raw.get("provider") or "").startswith("fixture") or raw.get("model") in _FIXTURE_MODELS:
        raise ValueError(f"fixture agent records require an isolated {UserPaths.AGENTS_OVERRIDE}")


#: Markers that make a directory the root of a PROJECT. Grouping on the working directory's own
#: name splits one repo across several groups the moment an agent runs in a subfolder — `src` and
#: `tests` show up as separate projects. The repo root is the unit people mean by "project".
#: A REPOSITORY boundary. Checked first and on its own, because a repo is the unit people mean by
#: "project": this repo's `vscode-extension/` has its own package.json, and treating that as a root
#: filed one repo's agents under two different projects — the "project detection is folder level"
#: complaint, still true after the first fix because a manifest counted equally with a VCS root.
REPO_MARKERS = (".git", ".hg", ".svn")
#: A package boundary — only meaningful when nothing above it is a repo at all (a loose tool in a
#: directory nobody version-controls still deserves its own name rather than falling back to $HOME).
_PACKAGE_MARKERS = ("pyproject.toml", "package.json", "Cargo.toml", "go.mod")


def working_folder(cwd: str) -> Path | None:
    """A working directory as the folder it resolves to; None when empty or unresolvable."""
    if not cwd:
        return None
    try:
        return Path(cwd).expanduser().resolve()
    except (OSError, RuntimeError):
        return None


def project_for(cwd: str) -> str:
    """The project a working directory belongs to, by name: its `project_root`, else the folder's own
    name (a loose folder still gets one instead of falling back to a home directory).

    Empty for an unknown directory — a wrong project label is worse than none, because it
    silently merges unrelated work.
    """
    root = project_root(cwd) or working_folder(cwd)
    return root.name if root is not None else ""


def project_root(cwd: str) -> Path | None:
    """The folder a working directory's project is: its enclosing repository; None when no folder
    from it upwards is one.

    A repo root wins over any package manifest inside it, so a sub-package (this repo's own
    ``vscode-extension/`` and its package.json) files under the repo rather than as a project of
    its own. Only when nothing above is version-controlled does a package manifest count.
    """
    if (here := working_folder(cwd)) is None:
        return None
    chain = (here, *here.parents)
    for markers in (REPO_MARKERS, _PACKAGE_MARKERS):
        for candidate in chain:
            if any((candidate / marker).exists() for marker in markers):
                return candidate
    return None


def agents_dir() -> Path:
    """Shared registry path; harnesses set the override before launching every participant."""
    return UserPaths.agents()


def participant_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` for a process this one starts to work on its runs (an agent's turn and the inbox
    hook it runs, a dispatcher): carrying this process's registry override, so a scrubbed environment
    (a PC runner's) never sends it to read the default registry, where it finds no run and no message;
    its PATH reaching every agent program's own folder, which a service manager's PATH lacks; a CLI's held login only
    when it names that login's folder (`held_environment`: a child never inherits its parent's); no handle on the person's
    screen, held for galaius's MCP server alone (`person_desktop`), whatever path launched it. Started by a process that
    works for every run (`Caller.serve_none`), whose own environment is no caller's choice but what the session said when
    the background service started, it names the key agent the session announces now (`person_session.key_agent`)."""
    override = os.environ.get(UserPaths.AGENTS_OVERRIDE)
    found = {**person_desktop.held(held_environment(environment)), "PATH": AgentProvider.search_path(environment.get("PATH", os.defpath))}
    found = person_session.key_agent(found) if Caller.serves_none() else found
    return {**found, UserPaths.AGENTS_OVERRIDE: str(agents_dir())} if override else found


def participant_argv(module: str, *arguments: str) -> list[str]:
    """`python -m <module> <arguments>` on the ACTIVE runtime's interpreter, never this process's: one that outlives an
    upgrade would otherwise keep the build that started it alive. -P: it runs in a run's folder, whose modules (a cloned
    repository's json.py) must never shadow galaius's own."""
    return [active_interpreter(), "-P", "-m", module, *arguments]


def start_participant(module: str, *arguments: str, cwd: str, environment: Mapping[str, str] | None = None,
                      contain: bool = False, shared: bool = False, stderr: int | BinaryIO = subprocess.DEVNULL) -> subprocess.Popen:
    """Start `python -m <module> <arguments>` detached to work on runs here (a dispatcher, a spawn's waiter), in
    `environment` (`participant_environment` of this process's own when None), in `cwd` when it is a folder
    (`participant_argv`). `contain`:
    in a scope of its own in the agents' slice (`ceiling.contained`), so stopping its starter's scope never ends it;
    `shared`: that scope is one of a process every run depends on (`ceiling.contained`)."""
    return start_detached(participant_argv(module, *arguments), cwd=cwd, environment=environment, contain=contain, shared=shared, stderr=stderr)


def start_detached(argv: Sequence[str], *, cwd: str, environment: Mapping[str, str] | None = None,
                   contain: bool = False, shared: bool = False, stderr: int | BinaryIO = subprocess.DEVNULL) -> subprocess.Popen:
    """`argv`, a program working on runs here, started as `start_participant` starts a module of galaius."""
    return subprocess.Popen(
        contained(argv, shared=shared) if contain else list(argv), cwd=cwd if cwd and Path(cwd).is_dir() else ".",
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
        env=participant_environment(Caller.environ(environment)), **detached_options(),
    )


def _ensure_registry_directory() -> Path:
    """Create and repair the private directory chain without changing the user's home mode."""
    directory = agents_dir()
    home = Path.home()
    try:
        relative = directory.relative_to(home)
    except ValueError:
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        _keep_private(directory)
    else:
        current = home
        for part in relative.parts:
            current /= part
            current.mkdir(mode=0o700, exist_ok=True)
            _keep_private(current)
    return directory


def _keep_private(directory: Path) -> None:
    """`directory` made private to this user when it is not (POSIX: mode 0700; Windows: a protected
    DACL naming only this user, which its files inherit). Refused when it is a link or junction:
    making it private would change whatever it points at."""
    info = directory.lstat()
    if PinnedDirectory.link_like(info) or not stat.S_ISDIR(info.st_mode):
        raise OSError(f"unsafe agent registry directory: {directory}")
    try:
        PRIVATE_FILES.check(directory)
    except PermissionError:
        PRIVATE_FILES.restrict(directory)


#: The registry folder a listing pinned once for all its reads (`pinned_registry`).
_PINNED_REGISTRY: ContextVar[tuple[Path, PinnedDirectory] | None] = ContextVar("pinned_registry", default=None)


@contextmanager
def pinned_registry() -> Iterator[None]:
    """Check, repair and pin the registry folder once for a block's reads (a listing's thousands, a look at the line) instead
    of once per file (~3 s at three thousand records). The reads go through that one open folder
    descriptor; each leaf is still opened without following a link. A backend pinning by path
    (Windows) re-checks the chain per file: holding it would leave a swapped folder unseen."""
    if _PINNED_REGISTRY.get() is not None:
        yield
        return
    with _registry_directory() as folder:
        if not isinstance(folder, DescriptorDirectory):
            yield
            return
        token = _PINNED_REGISTRY.set((agents_dir(), folder))
        try:
            yield
        finally:
            _PINNED_REGISTRY.reset(token)


def _open_private(path: Path, flags: int, *, create: bool = True) -> int:
    pinned = _PINNED_REGISTRY.get()
    if pinned is not None and path.parent == pinned[0]:
        return _open_leaf(pinned[1], path.name, flags, create=create)
    directory = _ensure_registry_directory()
    if path.parent != directory:
        raise OSError("agent registry file escaped its private directory")
    with _registry_directory() as folder:
        return _open_leaf(folder, path.name, flags, create=create)


def _open_leaf(folder: PinnedDirectory, name: str, flags: int, *, create: bool) -> int:
    descriptor = folder.file(name, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("agent registry path is not a regular file")
        if folder.permissions(info) != 0o600:
            # Only when it differs: a chmod rewrites the inode even to the same mode, so each listing
            # of ~3k records wrote ~3k inodes and every reader keyed on ctime re-parsed them all.
            folder.chmod(descriptor, 0o600)
    except OSError:
        os.close(descriptor)
        raise
    return descriptor


def _registry_directory():
    """The registry folder pinned from the user home: no link on the way, the home included."""
    directory = _ensure_registry_directory()
    home = Path.home()
    try:
        relative = directory.relative_to(home)
    except ValueError as error:
        raise OSError("agent registry directory must be anchored beneath the user home") from error
    return PinnedDirectory.open(home, *relative.parts)


def _read_private_stamped(path: Path) -> tuple[bytes, FileStamp] | None:
    """The file's bytes and the stamp of the very file they were read from."""
    try:
        descriptor = _open_private(path, os.O_RDONLY, create=False)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        return stream.read(), FileStamp.at(stream.fileno())


def _read_private(path: Path) -> bytes | None:
    try:
        descriptor = _open_private(path, os.O_RDONLY, create=False)
    except OSError:
        return None
    try:
        stream = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        raise
    with stream:
        return stream.read()


def _private_mtime(path: Path) -> float | None:
    descriptor = _open_private(path, os.O_RDONLY, create=False)
    try:
        return os.fstat(descriptor).st_mtime
    finally:
        os.close(descriptor)


def _append_private(path: Path, payload: bytes) -> None:
    descriptor = _open_private(path, os.O_APPEND | os.O_WRONLY)
    try:
        if os.write(descriptor, payload) != len(payload):
            raise OSError("short agent-registry append")
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _private_leaf_matches(name: str, folder: PinnedDirectory, identity: tuple[int, int]) -> bool:
    """Check identity already visible before publication, without promising atomic same-UID
    defence for the final check-to-rename window. Directory mode 0700 excludes other OS users;
    another process under the same account remains inside this bounded trust boundary."""
    try:
        comparison = folder.file(name)
    except OSError:
        return False
    matches = False
    try:
        opened = os.fstat(comparison)
        matches = stat.S_ISREG(opened.st_mode) and (
            opened.st_dev, opened.st_ino
        ) == identity
    except OSError:
        pass
    try:
        os.close(comparison)
    except OSError:
        return False
    return matches


def _replace_private(path: Path, payload: bytes | Iterable[bytes]) -> FileStamp:
    """`payload` (its bytes, or its parts in order) at `path`, whole or not at all; the stamp of the file now there."""
    if path.suffix == ".json" and isinstance(payload, bytes):
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError:
            raw = None
        if isinstance(raw, dict) and "run_id" in raw:
            _reject_unisolated_fixture_record(raw)
    directory = _ensure_registry_directory()
    if path.parent != directory:
        raise OSError("agent registry file escaped its private directory")
    with _registry_directory() as folder:
        return _replace_in(folder, path.name, payload)


def _replace_in(folder: PinnedDirectory, name: str, payload: bytes | Iterable[bytes]) -> FileStamp:
    """`payload` as `folder`'s file `name`, whole or not at all. A live file that is a link is refused, never replaced:
    something links it with another place (2026-10-21: a scratch link let a shell redirect empty a live file)."""
    try:
        if folder.link_like(folder.stat(name)):
            raise OSError(f"agent registry file {name} is a link: a live file is written where it is, never through one")
    except FileNotFoundError:
        pass
    descriptor = -1
    replacement_name: str | None = None
    owned_identity: tuple[int, int] | None = None
    try:
        candidate_name = f".{name}.{secrets.token_hex(8)}.new"
        descriptor = folder.file(candidate_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        replacement_name = candidate_name
        created = os.fstat(descriptor)
        owned_identity = (created.st_dev, created.st_ino)
        folder.chmod(descriptor, 0o600)
        for part in (payload,) if isinstance(payload, bytes) else payload:
            if os.write(descriptor, part) != len(part):
                raise OSError("short agent-registry write")
        os.fsync(descriptor)
        written = os.fstat(descriptor)
        owned_identity = (written.st_dev, written.st_ino)
        # Closed before the rename: Windows refuses to rename a file this process holds open.
        closing, descriptor = descriptor, -1
        os.close(closing)
        if not _private_leaf_matches(replacement_name, folder, owned_identity):
            raise OSError("agent registry replacement identity changed before publication")
        folder.replace(replacement_name, folder, name)
        return FileStamp.of(written)  # a rename keeps the inode, size and mtime
    finally:
        primary_error = sys.exception()
        cleanup_error: OSError | None = None
        if descriptor >= 0:
            try:
                os.close(descriptor)
            except OSError as error:
                cleanup_error = error
        if replacement_name is not None and owned_identity is not None and _private_leaf_matches(
            replacement_name, folder, owned_identity,
        ):
            try:
                folder.unlink(replacement_name)
            except FileNotFoundError:
                pass
            except OSError as error:
                cleanup_error = cleanup_error or error
        if primary_error is None and cleanup_error is not None:
            raise cleanup_error


def _safe_run_id(run_id: str) -> str:
    if run_id in (".", "..") or _RUN_ID.fullmatch(run_id) is None:
        raise ValueError("invalid agent run id")
    return run_id


def _record_path(run_id: str) -> Path:
    return agents_dir() / f"{_safe_run_id(run_id)}.json"


def hook_command(module: str, *arguments: str) -> str:
    """The shell command an agent CLI's hook runs: `participant_argv`, quoted for this system's shell."""
    argv = participant_argv(module, *arguments)
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


def brief_hook(run_id: str) -> str:
    """The command a turn of `run_id` runs once its conversation was compacted (`galaius.brief_hook`):
    it hands the agent back the task recorded here."""
    return hook_command("galaius.brief_hook", str(_record_path(run_id)))


def close_hook(run_id: str) -> str:
    """The command a turn of `run_id` runs as it ends (`galaius.close_hook`): a « RUNNING » close no run reports back to
    is refused."""
    return hook_command("galaius.close_hook", _safe_run_id(run_id), str(agents_dir()))

class RunMedia:
    """The images a run was shown (attached to its brief, pasted in a message), each kept beside the run's other files
    under its name (`AgentMedia.name`, the hash of its bytes): what its agent opens, what the web shows back."""

    #: How a message names an image to an agent reading it from disk (no native image input, or a message read mid-turn).
    MENTION: ClassVar[str] = "[Image jointe : {path}]"

    @staticmethod
    def path(run_id: str, name: str) -> Path:
        if not re.fullmatch(MEDIA_KEY, name):
            raise ValueError("not an image name")
        return agents_dir() / f"{_safe_run_id(run_id)}.media.{name}"

    @classmethod
    def keep(cls, run_id: str, images: Iterable[AgentMedia]) -> tuple[str, ...]:
        """Each image kept for run `run_id` (one it holds already is left as it is), by name, in order, each once."""
        names: list[str] = []
        for image in images:
            if not cls.path(run_id, image.name).is_file():
                _replace_private(cls.path(run_id, image.name), image.content)
            names.append(image.name)
        return tuple(dict.fromkeys(names))

    @classmethod
    def held(cls, run_id: str) -> tuple[Path, ...]:
        """The files of every image kept for run `run_id` so far, whichever message showed it: a turn names the images of the
        messages before it too, and a fenced agent opens only the files its fence shows (`FenceSpec.build`, `shown`)."""
        prefix = f"{_safe_run_id(run_id)}.media."
        return tuple(sorted(path for path in agents_dir().glob(f"{prefix}*") if re.fullmatch(MEDIA_KEY, path.name[len(prefix):]) and path.is_file()))

    @classmethod
    def keep_files(cls, run_id: str, paths: Iterable[Path]) -> tuple[str, ...]:
        """`keep` of the image files at `paths` (ValueError: one is no image)."""
        return cls.keep(run_id, (AgentMedia.of(path.read_bytes()) for path in paths))

    @classmethod
    def mentioned(cls, text: str, paths: Iterable[Path]) -> str:
        """`text`, then one line naming each image's file, for an agent that opens it itself."""
        return "\n".join([*([text] if text.strip() else []), *(cls.MENTION.format(path=path) for path in paths)])


class RunFiles:
    """The files a file tool (`FILE_TOOLS`: create_file, edit_video) wrote for a run, each kept beside the run's other
    files under its key (`file_key`: the hash of its bytes): what the web downloads. Never read back from the folder the
    agent wrote it to, so a download names no path an agent chose (threat-modeler W2 r1: a refused call naming `.env`
    served the real one)."""

    @staticmethod
    def fits(size: int) -> None:
        """ValueError, in one line, for a file larger than the chat keeps (`KEPT_FILE_MAX`)."""
        if size > KEPT_FILE_MAX:
            raise ValueError(f"{size:,} bytes: larger than the {KEPT_FILE_MAX // 1024 ** 3} GiB a file kept for the chat holds")

    @staticmethod
    def path(run_id: str, key: str) -> Path:
        if not re.fullmatch(FILE_KEY, key):
            raise ValueError("not a created file's name")
        # `.kept` last: no reader of `*.json` records ever takes a kept JSON file for a run.
        return agents_dir() / f"{_safe_run_id(run_id)}.file.{key}.kept"

    #: How a message names a file to an agent reading it from disk: a conversation of the person's editor, which has no `open_file`.
    MENTION: ClassVar[str] = "[Fichier joint « {name} » : {path}]"

    @classmethod
    def opened(cls, run_id: str, key: str, fence: FenceSpec | None = None) -> Path:
        """A copy of the file run `run_id` holds under `key`, under a name ending as the file's does: a reader told a path picks how to
        read it by that ending (a PDF, a picture). A copy, so what is written to it never changes what the run keeps. `fence`: the
        one that run is in, which hides this folder: the copy is then in the folder it shows (`FenceSpec.joined`)."""
        if fence is not None:
            kept, copy = cls.path(run_id, key), fence.joined / key
            if not copy.is_file():
                fence.joined.mkdir(mode=0o700, parents=True, exist_ok=True)
                with PinnedDirectory.open(fence.joined) as folder:
                    _replace_in(folder, copy.name, file_parts(kept))
            return copy
        ending = PurePosixPath(key).suffix
        copy = agents_dir() / f"{_safe_run_id(run_id)}.file.{key}.open{'.txt' if ending == '.json' else ending}"   # never `*.json`: a run's record is
        if not copy.is_file():
            _replace_private(copy, file_parts(cls.path(run_id, key)))
        return copy

    @classmethod
    def mentioned(cls, text: str, run_id: str, files: Iterable[HandedFile], fence: FenceSpec | None = None) -> str:
        """`text`, then one line naming each file run `run_id` holds and where it is (`opened`, in its `fence` if it has one)."""
        return "\n".join([*([text] if text.strip() else []), *(cls.MENTION.format(name=file.name, path=cls.opened(run_id, file.key, fence)) for file in files)])

    @staticmethod
    def entry_path(run_id: str, key: str) -> Path:
        if not re.fullmatch(FILE_KEY, key):
            raise ValueError("not a kept file's name")
        return agents_dir() / f"{_safe_run_id(run_id)}.file.{key}.story"

    @classmethod
    def holds(cls, run_id: str, key: str) -> bool:
        """Whether run `run_id` holds the file kept under `key`: it made it, or it was handed it (`hand`)."""
        return bool(re.fullmatch(FILE_KEY, key)) and cls.path(run_id, key).is_file()

    @staticmethod
    def receipt_path(run_id: str, key: str, machine_id: UUID) -> Path:
        if not re.fullmatch(FILE_KEY, key):
            raise ValueError("not a kept file's name")
        return agents_dir() / f"{_safe_run_id(run_id)}.file.{key}.to.{machine_id}"

    @classmethod
    def handed_over(cls, run_id: str, key: str, machine_id: UUID) -> bool:
        """Whether run `run_id` itself handed the file it holds under `key` to the web while this computer was linked as
        `machine_id` (`hand_over`): the web may then read that file, whatever started the run."""
        return cls.holds(run_id, key) and cls.receipt_path(run_id, key, machine_id).is_file()

    @classmethod
    def hand_over(cls, run_id: str, key: str, machine_id: UUID) -> bool:
        """Records that run `run_id` hands the file it holds under `key` to the web, this computer linked as `machine_id`: a
        computer linked anew has another id, so the next account it serves reads none of them. False: it holds no such file."""
        if not cls.holds(run_id, key):
            return False
        _replace_private(cls.receipt_path(run_id, key, machine_id), b"")
        return True

    @classmethod
    def hand_to_web(cls, run_id: str, keys: Iterable[str]) -> None:
        """`hand_over` of each of `keys`, this computer linked as its machine file says. OSError, ValueError: linked to no account."""
        from galaius.machine.connection.store import MachineFile   # noqa: PLC0415 — circular: the link's store reads this module

        machine_id = MachineFile.read(MachineFile.default_config_path()).machine_id
        for key in keys:
            cls.hand_over(run_id, key, machine_id)

    @classmethod
    def entry(cls, run_id: str, key: str) -> HandedFile | None:
        """The name and story run `run_id` holds for `key`; None for a file it holds with none (kept before stories), or none at all."""
        try:
            return HandedFile.model_validate_json(cls.entry_path(run_id, key).read_bytes())
        except (OSError, ValueError):
            return None

    @classmethod
    def keep(cls, run_id: str, content: bytes | Path, suffix: str, key: str | None = None, entry: HandedFile | None = None) -> str:
        """`content` (its bytes, or the private file the tool made them in, read in parts, never whole) kept for run
        `run_id` as a file of format `suffix` (one it holds already is left as it is); its key (`key`: already hashed by
        the caller, `file_key`), and its name and story (`entry`) when it holds none yet (the first one said stays).
        ValueError: larger than `KEPT_FILE_MAX` (`fits`)."""
        parts: Callable[[], Iterable[bytes]] = (lambda: (content,)) if isinstance(content, bytes) else (lambda: file_parts(content))
        cls.fits(len(content) if isinstance(content, bytes) else content.stat().st_size)
        key = key or file_key(parts(), suffix)
        if not cls.path(run_id, key).is_file():
            _replace_private(cls.path(run_id, key), parts())
        if entry is not None and not cls.entry_path(run_id, key).is_file():
            _replace_private(cls.entry_path(run_id, key), entry.model_dump_json().encode())
        return key

    @staticmethod
    def drop(run_id: str) -> None:
        """Every file kept for `run_id`, whose start failed before it had a record, gone."""
        for path in agents_dir().glob(f"{_safe_run_id(run_id)}.file.*"):
            path.unlink(missing_ok=True)

    @staticmethod
    def weigh() -> int:
        """The bytes of every file kept for a run on this computer."""
        total = 0
        try:
            entries = os.scandir(agents_dir())
        except FileNotFoundError:   # no agent ran on this computer yet
            return 0
        with entries:
            for entry in entries:
                if entry.name.endswith(".kept") and ".file." in entry.name:
                    try:
                        total += entry.stat(follow_symlinks=False).st_size
                    except FileNotFoundError:   # its run was forgotten meanwhile
                        continue
        return total

    @staticmethod
    def room() -> int:
        """The most those files may weigh (`agent_made_files_max_gb`)."""
        from galaius.config.settings import Config   # noqa: PLC0415 — circular: the settings read this module's folder

        return int(Config().agent_made_files_max_gb * 1024 ** 3)

    @classmethod
    def attach(cls, run_id: str, pulled: Iterable[tuple[AttachedFile, Path]]) -> tuple[HandedFile, ...]:
        """Each file a person attached, already on this computer (`WorkspaceTransfers.pulled`), kept for run `run_id` under its key as
        made by him (`OWNER_MAKER`): what its message names."""
        kept = []
        for file, path in pulled:
            held = cls.entry(run_id, file.key) if cls.holds(run_id, file.key) else None
            if held is None:
                held = HandedFile(key=file.key, name=file.name, story=file.story or FileStory(maker=OWNER_MAKER, at=time.time(), size=path.stat().st_size))
                cls.keep(run_id, path, PurePosixPath(file.key).suffix, file.key, held)
            kept.append(held.model_copy(update={"name": file.name}))
        return tuple(kept)

    @classmethod
    def hand(cls, sender_id: str, recipient_id: str, key: str) -> HandedFile:
        """The file kept under `key` for run `sender_id`, kept for run `recipient_id` as well, its bytes and its name and story
        as the sender holds them (one copy per run, one key): what the message handing it names. ValueError: the sender
        holds none."""
        if not cls.holds(sender_id, key):
            raise ValueError(f"{key}: not a file this run holds")
        held = cls.entry(sender_id, key) or HandedFile(key=key, name=key, story=FileStory(maker=sender_id, at=time.time(), size=cls.path(sender_id, key).stat().st_size))
        cls.keep(recipient_id, cls.path(sender_id, key), PurePosixPath(key).suffix, key, held)
        return held


def file_parts(path: Path) -> Iterator[bytes]:
    """`path`'s bytes in parts of `MACHINE_AGENT_MEDIA`, never through a link."""
    with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "rb") as handle:
        while part := handle.read(MACHINE_AGENT_MEDIA):
            yield part


def filed_message(run_id: str, text: str) -> Path:
    """A message too long for its turn to carry, kept whole beside run `run_id`'s files under the hash of its words (one
    kept already is left as it is): the path its turn names. Never `RunFiles`, which the chat downloads from."""
    path = agents_dir() / f"{_safe_run_id(run_id)}.said.{hashlib.sha256(text.encode()).hexdigest()[:20]}.md"
    if not path.is_file():
        _replace_private(path, text.encode())
    return path


def messages_path(run_id: str) -> Path:
    """Messages live BESIDE the vendor stream, never inside it. The stream is the vendor's own
    file and the mirror is rewritten from it, so anything appended there is clobbered on the next
    read — a message must outlive that."""
    return agents_dir() / f"{_safe_run_id(run_id)}.messages.jsonl"


def events_path(run_id: str) -> Path:
    return agents_dir() / f"{_safe_run_id(run_id)}.jsonl"


def raw_events_path(run_id: str) -> Path:
    """Where the child writes its OWN stream, verbatim. Owned by the OS, not by any galaius
    process — so the record of what an agent did survives galaius restarting or dying."""
    return agents_dir() / f"{_safe_run_id(run_id)}.raw.jsonl"


def lock_path(run_id: str) -> Path:
    """The cross-process lock for one run's record and delivery state."""
    return agents_dir() / f"{_safe_run_id(run_id)}.lock"


log = logging.getLogger(__name__)

#: How long a run's record lock is waited for before the waiting process writes every one of its threads' stacks, and the
#: processes holding the lock, beside the run's files (`wedge_path`): one wedged lock had to be read through `ptrace`,
#: which this PC refuses (2026-10-26).
WEDGE_SECONDS = 60.0

#: The record locks this thread holds, by run, with how many times it entered each (`record_lock` re-enters).
_HELD = threading.local()

#: How long a record lock is waited for in this context before `RecordBusy` (`lock_patience`); None: as long as it takes.
_PATIENCE: ContextVar[float | None] = ContextVar("record_lock_patience", default=None)


class RecordBusy(TimeoutError):
    """A run's record lock not taken within the caller's patience (`lock_patience`): what holds it, said."""


@contextmanager
def lock_patience(seconds: float | None) -> Iterator[None]:
    """Within the block (and the threads it hands work to: `asyncio.to_thread` copies the context), a record lock is
    waited for at most `seconds`, then `RecordBusy`. For a caller someone waits on — a person's send, the machine
    answering the web — that must answer with a reason rather than wait out a wedged run for good."""
    token = _PATIENCE.set(seconds)
    try:
        yield
    finally:
        _PATIENCE.reset(token)


def wedge_path(run_id: str) -> Path:
    """Where a process that waited `WEDGE_SECONDS` for `run_id`'s record lock writes what it saw (`record_lock`)."""
    return agents_dir() / f"{_safe_run_id(run_id)}.wedge.txt"


def _lock_holders(path: Path) -> list[str]:
    """The processes holding the lock on `path`, each with its command line, as `/proc/locks` says; [] where it says none."""
    try:
        inode = path.stat().st_ino
        lines = Path("/proc/locks").read_text().splitlines()
    except OSError:
        return []
    holders = []
    for line in lines:
        fields = line.split()
        if "->" in fields or len(fields) < 6 or not fields[5].endswith(f":{inode}"):
            continue
        pid = fields[4]
        with suppress(OSError):
            pid += " " + Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")[:160].strip()
        holders.append(pid)
    return holders


@functools.cache
def _wedged(run_id: str, waited: float) -> None:
    """Write, once per run in this process, every thread's stack and the lock's holders beside the run's files."""
    with suppress(OSError), open(wedge_path(run_id), "w", encoding="utf-8") as dump:
        dump.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}: pid {os.getpid()} waited {waited:.0f} s for the record lock of {run_id}\n"
                   f"held by: {'; '.join(_lock_holders(lock_path(run_id))) or 'not said'}\n\n")
        dump.flush()
        faulthandler.dump_traceback(dump, all_threads=True)
    log.warning("record lock of %s waited for %.0f s; every thread's stack: %s", run_id, waited, wedge_path(run_id))


@contextmanager
def record_lock(run_id: str):
    """Serialize registry writers across CLI, MCP, dispatcher and provider processes.

    The thread already holding it re-enters: a second `flock` on a second descriptor of the same file waits on the first,
    so a nested take of one run's lock deadlocked its own thread for good. Waited for past `WEDGE_SECONDS`, the waiter
    writes what holds it (`_wedged`); past the context's patience (`lock_patience`), `RecordBusy` says what holds it."""
    held: dict[str, int] = _HELD.__dict__.setdefault("runs", {})
    if run_id in held:
        held[run_id] += 1
        try:
            yield
        finally:
            held[run_id] -= 1
        return
    patience = _PATIENCE.get()
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive(_open_private(lock_path(run_id), os.O_RDWR), patience=patience, long_wait=WEDGE_SECONDS,
                                          on_long_wait=lambda waited: _wedged(run_id, round(waited))))
        except LockTimeout as error:
            holders = _lock_holders(lock_path(run_id))
            raise RecordBusy(f"the record of run {run_id} is held by {'; '.join(holders) or 'another process'}: "
                             f"not taken within {patience:g} s") from error
        held[run_id] = 1
        try:
            yield
        finally:
            del held[run_id]


@contextmanager
def folder_lock(folder: Path):
    """The registry-wide lock on putting one removed folder back (`run_folder.restore`): runs resuming
    in it at once (a lead and its specialists sharing a slice, the usage-limit resumes) rebuild it once."""
    digest = hashlib.sha256(os.path.realpath(folder).encode()).hexdigest()[:24]
    with exclusive(_open_private(agents_dir() / f"#folder-{digest}.lock", os.O_RDWR)):
        yield


@contextmanager
def shared_state(name: str) -> Iterator[tuple[bytes | None, Callable[[bytes], None], Callable[[], None]]]:
    """A registry-wide state file `#<name>.state`: its bytes (None: none yet), how to replace them whole, and how to
    keep a copy of them aside (`#<name>.state.unreadable-<epoch>`, evidence of a state its reader could not read), all
    under its own lock `#<name>.lock` (no run id contains `#`, so none meets a run's own files)."""
    path = shared_state_path(name)
    with exclusive(_open_private(agents_dir() / f"#{name}.lock", os.O_RDWR)):
        raw = _read_private(path)
        yield (raw, lambda payload: _replace_private(path, payload),
               lambda: _replace_private(path.with_name(f"{path.name}.unreadable-{int(time.time())}"), raw or b""))


def shared_state_seen(name: str) -> bytes | None:
    """Shared state `name` (`shared_state`) as last written, read without its lock: each write replaces it whole, so a
    reader showing it never waits behind a writer holding the lock."""
    return _read_private(shared_state_path(name))


#: Where this computer keeps when it was looking at its agents (`Awake`): written by its service's look (`looked_awake`).
_AWAKE = "awake"
#: `awake` as read, per agents folder, with the stamp of the file it was read from.
_AWAKE_READ: dict[str, tuple[FileStamp | None, Awake]] = {}


def awake() -> Awake:
    """When this computer was looking at its agents (`Awake`), read again only once its file moved: asked for each run a look reads."""
    path = shared_state_path(_AWAKE)
    stamp, known = FileStamp.at(path), _AWAKE_READ.get(str(path))
    if known is None or known[0] != stamp:
        known = _AWAKE_READ[str(path)] = stamp, Awake.read(_read_private(path) if stamp is not None else None)
    return known[1]


def awake_since(moment: float, *, now: float | None = None) -> float:
    """Seconds this computer was on and looking since `moment` (`Awake.seconds`): what every wait that ends by itself is counted in
    (a cut run's day, a queued message's hours), never the hours of a computer switched off or asleep."""
    return awake().seconds(moment, time.time() if now is None else now)


def looked_awake(now: float | None = None) -> Awake:
    """This computer's service looks at its agents at `now`: kept (`Awake.seen`), before that look reads anything a wait decides."""
    with shared_state(_AWAKE) as (raw, write, _keep):
        seen = Awake.read(raw).seen(time.time() if now is None else now)
        write(seen.written())
    return seen


def shared_state_path(name: str) -> Path:
    """The file of shared state `name` (`shared_state`), for a reader outside this module's imports (`spawn_wait`)."""
    return agents_dir() / f"#{name}.state"


def sole_holder(job: str) -> SoleHolder:
    """The registry-wide lock deciding which process on this computer does `job` (`#<job>.lock`: no run
    id contains `#`, so it never meets a run's own `record_lock`). Each MCP server mirroring every live
    run on its own cost one parse per server per change: 13 open sessions held ~3.5 cores doing the
    same work."""
    path = agents_dir() / f"#{job}.lock"
    return SoleHolder(lambda: _open_private(path, os.O_RDWR))


def stderr_path(run_id: str) -> Path:
    """Private bounded-diagnostic source beside a run's raw provider stream."""
    return agents_dir() / f"{_safe_run_id(run_id)}.stderr"


def open_stderr(run_id: str, *, append: bool) -> BinaryIO:
    """Open private stderr capture; readers must clip it before showing it to a person."""
    flags = os.O_APPEND if append else os.O_TRUNC
    descriptor = _open_private(stderr_path(run_id), flags | os.O_WRONLY)
    return os.fdopen(descriptor, "ab" if append else "wb")


def read_stderr(run_id: str, limit: int = 2000) -> str:
    """Read only a bounded, private diagnostic tail."""
    try:
        payload = _read_private(stderr_path(run_id)) or b""
    except OSError:
        return ""
    return payload[-max(0, limit):].decode(errors="replace")


def open_raw_events(run_id: str, *, append: bool) -> BinaryIO:
    """Open a provider-owned stream while preserving registry privacy under any umask."""
    flags = os.O_APPEND if append else os.O_TRUNC
    descriptor = _open_private(raw_events_path(run_id), flags | os.O_WRONLY)
    return os.fdopen(descriptor, "ab" if append else "wb")


def _terminate(pid: int) -> bool:
    """Stop a run's whole process tree, best effort. Agent CLIs spawn children (their own tools),
    so ending the tree is what actually stops the work."""
    return end_process_tree(pid)




def conversation_ids(run: AgentRun) -> frozenset[str]:
    """The sessions `run`'s conversation answers to, wherever the person continues it: the one it is recorded under, the
    conversation its transcript continues (`AgentRun.continues_session`: an editor conversation continued from the web),
    and its own vendor session (the id an editor that resumes it records its spawns under)."""
    return frozenset(value for value in (run.session_id, run.continues_session, run.provider_session_id) if value)


def mark_continues(run_id: str, session_id: str) -> None:
    """Record that run `run_id` continues conversation `session_id` (`AgentRun.continues_session`); one it already
    continues is kept."""
    with record_lock(run_id):
        if (run := get_run(run_id)) is not None and run.continues_session is None:
            _merge_record_locked(run_id, {"continues_session": _safe_run_id(session_id)})


def name_session(run_id: str, session_id: str) -> None:
    """Record run `run_id` under conversation `session_id` when its record names none."""
    with record_lock(run_id):
        if (run := get_run(run_id)) is not None and run.session_id is None:
            _merge_record_locked(run_id, {"session_id": _safe_run_id(session_id)})


def same_conversation(one: AgentRun, other: AgentRun) -> bool:
    """`one` and `other` are runs of one conversation of the person: either's session is among the other's
    `conversation_ids`. Unknown on either side (no session recorded) is never a mismatch. 2026-12-09: an editor
    conversation he continued from the web could neither message the agents it had spawned in the editor nor hear their reports."""
    if one.session_id is None or other.session_id is None:
        return True
    return one.session_id in conversation_ids(other) or other.session_id in conversation_ids(one)


def resolve_session_id(session_id: str | None = None, *, parent_run_id: str | None = None, cli_harness: bool = False):
    """Resolve only explicit caller context or a recorded parent's owner, never cwd or PID.

    Vendor thread environment is read only for an explicit CLI caller: an MCP server may
    be shared. This is a listing scope, not a new authorization boundary.
    """
    environment = Caller.environ()
    parent_id = parent_run_id or environment.get("GALAIUS_PARENT_RUN_ID")
    parent = _read_record(parent_id) if parent_id else None
    supplied = session_id if session_id is not None else _SESSION_ID.get()
    if supplied is not None:
        supplied = _safe_run_id(supplied)
    if parent is not None and parent.session_id is not None:
        if supplied is not None and supplied not in conversation_ids(parent):
            raise ValueError("Session identity conflicts with the recorded parent conversation")
        return supplied or parent.session_id
    if supplied is None:
        inherited = environment.get("GALAIUS_SESSION_ID")
        supplied = _safe_run_id(inherited) if inherited is not None else None
    # A child's vendor thread cannot establish its unknown parent's owning conversation.
    if supplied is None and cli_harness and parent_id is None:
        supplied = next((environment[name] for name in Caller.THREAD if environment.get(name)), None)
        if supplied is not None:
            supplied = _safe_run_id(supplied)
    return supplied


@contextmanager
def session_context(
    session_id: str | None = None, *, parent_run_id: str | None = None, cli_harness: bool = False,
    environment: Mapping[str, str] | None = None,
):
    """Bind one asynchronous spawn to its caller without mutating process-global environment:
    its session, and the `environment` its parent and session identity are read from (the current
    `Caller`'s when None; a long-lived runner launching for others passes theirs)."""
    caller = Caller.current()
    with (caller if environment is None else caller.model_copy(update={"environment": environment})).bound():
        identity = resolve_session_id(session_id, parent_run_id=parent_run_id, cli_harness=cli_harness)
        token = _SESSION_ID.set(identity)
        try:
            yield identity
        finally:
            _SESSION_ID.reset(token)


def session_runs(*, session_id: str | None = None, all_sessions: bool = False, include_foreign: bool = False):
    """Launched runs in one conversation; machine-wide inventory requires explicit opt-in. Never a web run of another account
    of this computer (`AccountHoldings.others`)."""
    holdings = AccountHoldings()
    if all_sessions:
        if session_id is not None:
            raise ValueError("Choose session_id or all_sessions, not both")
        return [run for run in list_runs(include_foreign=include_foreign) if not holdings.others(run.session_id)]
    identity = resolve_session_id(session_id)
    if identity is None:
        raise ValueError("Session identity required: pass session_id / --session-id or set GALAIUS_SESSION_ID; use all_sessions / --all-sessions explicitly for all runs")
    # Filter before deriving status: viewing one session must not refresh unrelated histories.
    return [] if holdings.others(identity) else list_runs(session_id=identity)


def _run_unit(pid: int | None, run_id: str) -> str | None:
    """The run's own scope holding `pid` (`ceiling.is_run_scope`), else None. Read at launch, the pid is often
    still in its launcher's unit (`systemd-run --scope` moves it a moment later): that unit's journal tells
    how the launcher ended, never this run, so it is never recorded; a running run learns its own later."""
    unit = process_unit(pid) if pid else None
    return unit if is_run_scope(unit, run_id) else None


#: How many of a run's scopes its record keeps (`AgentRun.scopes`).
SCOPES_KEPT = 16


def _recorded_scopes(raw: dict) -> list[RunScope]:
    """The scopes a raw record holds, entries another build wrote otherwise left out."""
    held = []
    for each in raw.get("scopes") or ():
        try:
            held.append(RunScope.model_validate(each))
        except ValueError:
            continue
    return [scope for scope in held if scope.unit is not None and (scope.invocation is not None or scope.awaited is not None)]


def _change_scopes(run_id: str, change: Callable[[list[RunScope]], list[RunScope]]) -> bool:
    """The scopes on run `run_id`'s record replaced by what `change` makes of them, read and written under its lock (a
    learner and a job announcing its scope never overwrite each other); False without a record here."""
    with record_lock(run_id):
        try:
            raw = json.loads(_read_private(_record_path(run_id)) or "null")
        except (OSError, ValueError):
            return False
        if not isinstance(raw, dict) or raw.get("run_id") != run_id:
            return False
        before = _recorded_scopes(raw)
        after = change(list(before))
        if after != before:
            _merge_record_locked(run_id, {"scopes": [each.model_dump() for each in after]})
        return True


def _raw_record(run_id: str) -> dict | None:
    """Run `run_id`'s record as written, None without one here. Read raw: who a process acts as never waits on a catalog,
    nor fails with it."""
    try:
        raw = json.loads(_read_private(_record_path(run_id)) or "null")
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) and raw.get("run_id") == run_id else None


def _recorded_process(raw: dict) -> tuple[int, int] | None:
    """The process a raw record names (pid, start time), while it lives."""
    pid, started = raw.get("pid"), raw.get("pid_started")
    return (pid, started) if isinstance(pid, int) and started is not None and process_started(pid) == started else None


def _run_starts(run_id: str) -> RunStarts | None:
    """What run `run_id`'s record tells of where it was started, for `RunScope.unmade`; None without a record here. Read
    from the record and the kernel alone: the user manager is never asked here (`_learn_scopes` asks it). Its processes:
    the recorded one and each announcing one (`announce_scope`), while they live."""
    raw = _raw_record(run_id)
    if raw is None:
        return None
    kept = _recorded_scopes(raw)
    alive = {each.awaited for each in kept if each.awaited is not None and process_started(each.awaited[0]) == each.awaited[1]}
    process = _recorded_process(raw)
    return RunStarts(invocations=frozenset(each.invocation for each in kept if each.invocation is not None),
                     processes=frozenset(alive | ({process} if process is not None else set())))


def _learn_scopes(run_id: str) -> None:
    """The one place run `run_id`'s record learns a scope, with the InvocationID the user manager gives it: the unit its
    OWN recorded process lives in now (`_run_unit`: never the unit of whoever asks), when the record holds none of that
    name yet (a new turn, whichever build started it); and the unit a process verified as the run announced before
    moving into it (`announce_scope`), once that process lives in it. An announced scope whose process is gone before
    it was learned is forgotten. The manager is asked only for a unit the record does not hold yet."""
    raw = _raw_record(run_id)
    if raw is None:
        return
    kept = _recorded_scopes(raw)
    known = {each.unit for each in kept if each.invocation is not None}
    process = _recorded_process(raw)
    arrived = [unit] if process is not None and (unit := _run_unit(process[0], run_id)) is not None and unit not in known else []
    awaited = [each for each in kept if each.invocation is None]
    arrived += [each.unit for each in awaited if process_started(each.awaited[0]) == each.awaited[1] and process_unit(each.awaited[0]) == each.unit]
    gone = {each.unit for each in awaited if process_started(each.awaited[0]) != each.awaited[1]}
    announcing = {each.unit: each.awaited for each in awaited}
    learned = [scope.model_copy(update={"awaited": announcing.get(unit)}) for unit in arrived if (scope := RunScope.of(unit)).invocation is not None]
    if not learned and not gone:
        return

    def change(held: list[RunScope]) -> list[RunScope]:
        made = [each for each in held if each.invocation is not None]
        made += [scope for scope in learned if scope.unit not in {each.unit for each in made}]
        settled = {each.unit for each in made} | gone
        return [*made[-SCOPES_KEPT:], *(each for each in held if each.invocation is None and each.unit not in settled)]
    _change_scopes(run_id, change)


def announce_scope() -> str | None:
    """The name of one more scope of the run THIS process is verified as (`Caller.scope_run`: the run scope it lives in,
    whatever its variables say), written on that run's record as the scope this process is about to move into
    (`galaius.agents.outlive`): the record learns it once the process lives in it (`_learn_scopes`), so what runs there
    after the run's own scope is gone still acts as the run. It takes no run and no process to name: a process announces
    for the run it is, never for another (2026-12-22: asked with a run to name, a process of another role announced a
    scope for the deployer's run and passed its gate). None where this process is no run's, or its run has no record here."""
    pid = os.getpid()
    run, started = Caller.scope_run(pid), process_started(pid)
    if run is None or started is None:
        return None
    unit = run_scope_name(run)
    return unit if _change_scopes(run, lambda held: [*held, RunScope(unit=unit, awaited=(pid, started))]) else None


RunScope.bind(_run_starts, _learn_scopes)


def _process_identity(pid: int | None, run_id: str) -> dict:
    """A run's process as recorded: its pid, when that process started (see `AgentRun.pid_started`), its own scope."""
    return {"pid": pid, "pid_started": process_started(pid) if pid else None, "unit": _run_unit(pid, run_id)}


def register(*, run_id: str, pid: int | None, provider: str, name: str, task: str = "",
             cwd: str = "", model: str | None = None, parent_run_id: str | None = None,
             agent: str | None = None, permission_mode: str | None = None,
             mesh_enabled: bool = False,
             requested_criterion: str | None = None, requested_model: str | None = None,
             reasoning: str | None = None, reasoning_set: str | None = None,
             provider_session_id: str | None = None,
             agent_ref: AgentRevisionRef | None = None, revision_chosen: bool = False,
             definition_path: Path | None = None, session_id: str | None = None,
             candidates: tuple[LaunchCandidate, ...] = (),
             skipped: tuple[SkippedCandidate, ...] = (),
             denied_tools: tuple[DeniedTool, ...] = (), served_tools: tuple[str, ...] | None = None, fence: FenceSpec | None = None,
             subscription: RunSubscription | None = None, lends: RunSubscription | None = None, media: tuple[str, ...] = (),
             login: str = "", asked_by: tuple[str, ...] = (),
             inherited_asks: Mapping[str, float] | None = None, community: CommunityAgent | None = None,
             origin: RunOrigin | None = None, own_task: str = "", beside: str = "", first_word: bool = False, title: str = "") -> AgentRun:
    """`first_word`: its session begins with this very start, so all of it is made under what the person holds it to now.
    `title`: what its caller called this work (`call_title`)."""
    provider_impl = PROVIDERS.get(provider)
    definition = definition_path
    if definition is None and agent_ref is None:
        definition = provider_impl.definition_path(agent) if (provider_impl and agent) else None
    started = time.time()
    run = AgentRun(run_id=run_id, origin=origin, **_process_identity(pid, run_id), provider=provider, name=name, task=task, own_task=own_task, beside=beside, media=media, cwd=cwd,
                   title=title, titles=titles_kept((), title, "", started),
                   project=project_for(cwd), model=model, parent_run_id=parent_run_id,
                   session_id=resolve_session_id(session_id, parent_run_id=parent_run_id),
                   agent=agent, agent_ref=agent_ref, revision_chosen=revision_chosen, definition_path=str(definition) if definition else None,
                   permission_mode=permission_mode, requested_criterion=requested_criterion, requested_model=requested_model,
                   mesh_enabled=mesh_enabled,
                   reasoning=reasoning, reasoning_set=reasoning_set,
                   candidates=candidates, skipped=skipped, denied_tools=denied_tools, served_tools=served_tools, fence=fence,
                   provider_session_id=provider_session_id, subscription=subscription, lends=lends, login=login,
                   asked_by=asked_by, launched_for=asked_by, inherited_asks=dict(inherited_asks or {}), community=community,
                   lifecycle_token=secrets.token_hex(16),
                   started_at=started)
    from galaius.agents.gateway import own_chain   # noqa: PLC0415 — circular: it reads this module
    if first_word and (held_to := own_chain.held_at_launch(run)) is not None:
        run = run.model_copy(update={"held_to": held_to})
    _write(run)
    if AccountHoldings().others(run.session_id):   # asked once it is on record: a sign-out either finds it there and stops it, or is seen here
        stop(run_id, by=StopActor(kind="pc_switch"))
        raise PermissionError("this computer no longer works for the account that started this run")
    try:
        descriptor = _open_private(
            raw_events_path(run_id), os.O_APPEND | os.O_WRONLY, create=False
        )
    except FileNotFoundError:
        pass
    else:
        os.close(descriptor)
    return run


#: How long after a refused launch its relaunch still takes its task: a parent notices its child failed within its own
#: next poll (the 2026-10-16 relaunches came 14 and 22 min after), never days later on an unrelated task.
TAKEOVER_WINDOW = 3600.0
#: Endings a launch refused before its first turn can carry: every one but a clean finish.
_REFUSABLE_ENDINGS = TERMINAL_STATUSES - {"done"}


def task_taken(run_id: str, task: str, title: str = "", message: str = "") -> AgentRun | None:
    """`run_id` took `task` as its next turn (`spawn_line.Spawn.hand_over`): from now on its record says THAT
    task, never only the one it was first launched with, under the `title` this call gave it (`call_title`; "": none, the
    earlier task's never stands for it), kept for the `message` that handed it. Everything that reads a run's task reads the current
    one — its row on the web (`machine_agents`), the card its own children start on (`relations.card`), the
    brief a compaction hands its agent back (`galaius.brief_hook`), and a relaunch of its brief elsewhere
    (`spawn_line.Spawn.of_run`). Returns the record as it now stands, None when there is none.
    """
    with record_lock(run_id):
        # A task handed on is not the conversation a person set an effort for: it runs at its role's.
        if (run := get_run(run_id)) is None:
            return None
        return _merge_record_locked(run_id, {"task": task, "reasoning_set": None, "title": title, "titles": titles_kept(run.titles, title, message, time.time())})


def call_titled(run_id: str, title: str, message: str) -> AgentRun | None:
    """`message` gives `run_id` new work called `title` (`call_title`): what it does from now on is called that; once, when that same
    message is sent again. The record as it now stands, None when there is none."""
    with record_lock(run_id):
        if (run := get_run(run_id)) is None or any(each.message == message for each in run.titles):
            return run
        return _merge_record_locked(run_id, {"title": title, "titles": titles_kept(run.titles, title, message, time.time())})


def reasoning_set(run_id: str, level: ReasoningLevel | None) -> AgentRun | None:
    """A person set `run_id`'s effort (`AgentMessageSpec.reasoning`): its next turns run at `level` over its role's
    (`Policy.effort_for`); None: at its role's again. The record as it now stands, None when there is none."""
    with record_lock(run_id):
        return _merge_record_locked(run_id, {"reasoning_set": level}) if get_run(run_id) is not None else None


def rescope(run_id: str, mode: str, loan: LentPlaces | None = None) -> AgentRun | None:
    """`run_id`'s next turns run at touch intent `mode` (its PC's level now, `MachineAgents.rescoped`), its fence matched
    (`FenceSpec.touched`): read for `read_only`, its own folder written or its PC's places and project folder at their
    levels otherwise. `loan`: what the PC's owner lends its member now (None: not a member's message, its fence keeps the
    loan it had). The record as it now stands, None when there is none."""
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None:
            return None
        # A read-only conversation fenced before its fence was capped at read is capped at its next turn as well.
        fence = stored.fence.touched(mode == "read_only") if stored.fence is not None else None
        if fence is not None and loan is not None:
            fence = fence.model_copy(update={"lent_places": loan})
        if stored.permission_mode == mode and fence == stored.fence:
            return stored
        return _merge_record_locked(run_id, {"permission_mode": mode, "fence": fence.model_dump(mode="json") if fence is not None else None})


def take_over_refused(run: AgentRun, *, parent: str | None = None, at: float | None = None,
                      window: float = TAKEOVER_WINDOW) -> str | None:
    """Record `run` as the replacement of its role's newest earlier launch under `parent` (its own parent run when None),
    started at most `window` seconds before `at` (its own start when None: a run continued with a task takes it over as
    it is handed it, from the spawn's parent), that ended before the model said a word (`model_spoke_in`): a vendor's refusal its parent relaunched elsewhere
    (« The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT account. », 2026-10-16) read as a cut run
    to continue on every surface. A run with no parent takes over nothing: the session id it shares is a whole PC's web
    conversations. Returns the run id it took over."""
    if not run.plays(run.agent) or (launcher := parent or run.parent_run_id) is None:
        return None
    since = run.started_at if at is None else at
    candidates = sorted((stored for stored in _stored_records()
                         if stored.run_id != run.run_id and stored.plays(run.agent) and stored.replaced_by is None
                         and since - window <= stored.started_at < since
                         and stored.status in _REFUSABLE_ENDINGS and stored.parent_run_id == launcher),
                        key=lambda stored: stored.started_at, reverse=True)
    for stored in candidates:
        if model_spoke_in(stored.run_id):
            continue
        with record_lock(stored.run_id):
            current = _read_record(stored.run_id)
            if current is None or current.replaced_by is not None or current.status not in _REFUSABLE_ENDINGS:
                continue
            replacement = RunReplacement(run_id=run.run_id, provider=run.provider, model=run.model[:MODEL_ID_MAX] if run.model else None)
            _merge_record_locked(stored.run_id, {"replaced_by": replacement.model_dump(mode="json")})
        return stored.run_id
    return None


def model_spoke_in(run_id: str) -> bool:
    """Its model wrote a line anywhere in its own stream (`model_spoke`), read line by line up to the first. A missing
    stream counts as spoken: it is no evidence of a refusal, and a run wrongly read as replaced hides a real cut."""
    try:
        descriptor = _open_private(raw_events_path(run_id), os.O_RDONLY, create=False)
    except OSError:
        return True
    with os.fdopen(descriptor, "rb") as stream:
        for raw in stream:
            with suppress(ValueError):
                if isinstance(line := json.loads(raw), dict) and model_spoke(line):
                    return True
    return False


def _remember_vendor_refusal(run: AgentRun, said: str, *, cut: RunCut | None = None, now: float | None = None) -> None:
    """A refusal heard PAST the launch's own probe window, remembered against what it is a fact about.

    A quota or rate limit is a fact about the SUBSCRIPTION and cools down in minutes to hours
    (`quota.record_refusal`); a model the vendor will not serve this account is a fact about the LOGIN
    (`quota.UNSUPPORTED`, `record_unsupported`) and no cooldown length can fix it. Only the first was
    ever recorded here, so « The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT
    account. », answered minutes into a run, was forgotten and every next launch offered that model
    again (2026-10-15)."""
    if (kind := quota.classify(said)) is not None:
        quota.remember(kind, run.provider, run.model, said=said, subscription=run.subscription_id,
                       login=run.login, now=now)
    # A lost login (`cut`, as its program said it) pauses that login's new turns here until it answers or is signed in
    # again (`admission`): every run resumed meanwhile would be cut the same way (2026-10-18: 8 at once).
    if cut is RunCut.login_lost:
        quota.pause_login(run.provider, "login_lost", subscription=run.subscription_id, said=said, now=now)
    # The vendor's API overloaded for this model on this login: passed over there from the FIRST refusal, whoever sent the turn
    # (`quota.classify` reads it for a person's message too), so the next resume takes his other login or the next row of the table.
    elif cut is RunCut.overloaded:
        quota.record_refusal(run.provider, run.model or "", subscription=run.subscription_id, now=now, bench=quota.OVERLOAD_BENCH)


def finish(
    run_id: str, *, exit_code: int | None, first: int, expected_pid: int | None = None,
    expected_lifecycle_token: str | None = None,
) -> bool:
    """Record how a run ended, only if this caller still owns its recorded process. `first`: the raw line its ended
    process began at — its own events are read (`events_from`), in that turn's size, never the whole run's (a
    dispatcher ends every queued turn of every run: its peak grew with each transcript).

    Also where a LATE quota/rate-limit refusal is caught — the one the post-spawn probe
    (`run.py::_quota_probe`) cannot see because the run had already been working for minutes.
    Such a refusal arrives only in the run's own event stream; the live mirror polls it through
    `read_events`'s REPARSE path (`mirror_while_alive`), which never calls `append_event` (that
    function's own quota catch fires only for the interactive local_session protocol, unreachable
    from an ordinary `-p`/`exec` process run) — so nothing ever recorded a cooldown for it, and the
    next dispatch picked the same cooled model and died again (#reopened). `finish` is the one
    place both a fresh spawn (`run.py::_reap`) and a RESUMED turn (`run.py::_reap_continuation`,
    `agent_queue.dispatch`) converge on exactly once per real termination, so checking here covers
    both without a second poller and without double-recording a run already finished.

    Events are read BEFORE the lock: `_derive` below merges through `_update_fields`, which takes `record_lock` itself,
    and a single-fd flock is not reentrant, even within one process.
    """
    reader = StreamReader(run_id, first)
    events = reader.past()
    terminal = events[-1] if events else None
    answered = answered_line(events, run_id)
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None:
            return False
        if expected_lifecycle_token is not None and stored.lifecycle_token is None:
            return False
        if expected_pid is not None and expected_lifecycle_token is None:
            return False
        if expected_pid is not None and stored.pid != expected_pid:
            return False
        if (expected_lifecycle_token is not None
                and stored.lifecycle_token != expected_lifecycle_token):
            return False
        if terminal is not None and terminal.kind == "error" and terminal.text:
            _remember_vendor_refusal(stored, terminal.text, cut=terminal.cut)
        finished_at = time.time()
        # A stop is the owner's decision and stays the ending: the killed process then exits with
        # SIGTERM's code (-15, or 143 through a shell) and its reaper must not turn it "failed".
        if stored.status == "stopped":
            exit_code = stored.exit_code
        from galaius.agents import agent_queue
        # Ended by SIGTERM after its answer (a parent's stop, its unit stopped): it had finished, a clean end.
        idle = (stored.status != "stopped" and exit_code in (-signal.SIGTERM, 128 + signal.SIGTERM)
                and _cuts_nothing(answered, agent_queue.items_locked(run_id)))
        if idle:
            exit_code = 0
        status = (
            "stopped" if exit_code in (-signal.SIGTERM, 128 + signal.SIGTERM)
            else "done" if exit_code == 0
            else "failed" if exit_code is not None
            else _status_for(stored)
        )
        if status == "done" and (stored.usage.output or 0) > 0:
            quota.served(stored.provider, stored.model, subscription=stored.subscription_id)  # it answered: nothing holds against it
        # What its turn's own lines say of the run, as a stream reader writes it (`read_events`): no other reader may run
        # here (a computer with no run-mirror holder), and a provider that names its session only in its stream is resumed by it.
        # The FIRST session its stream names, as `read_events` keeps it: a turn's own may only fill a record that has none.
        said = {"provider_session_id": reader.session_id} if reader.session_id and not stored.provider_session_id else {}
        if reader.turn_id and stored.provider_turn_id != reader.turn_id:
            said["provider_turn_id"] = reader.turn_id
        said |= _thinking_update(stored, reader.ledger.thinking, urgent=True)
        finished = _merge_record_locked(run_id, {
            **said,
            "finished_at": stored.finished_at if (stored.status == "stopped" or idle) and stored.finished_at else finished_at,
            "exit_code": exit_code,
            "status": status,
            **({"resumed_cuts": 0} if status == "done" else {}),  # its work went through: a later cut resumes by itself again
        })
    if finished is None:
        return False
    # Fold the run's usage into its record the moment it ends (`_digest` streams the whole run: a line's memory).
    _derive(finished)
    return True


def fail_turn_locked(
    run_id: str, reason: str, *, exit_code: int = 1, now: float | None = None,
) -> AgentRun | None:
    """Record that a RESUMED turn of `run_id` failed before, or without, its provider saying so,
    while the caller owns ``record_lock(run_id)``.

    An `error` event carrying `reason` lands in the run's messages file — the one side channel the
    raw-stream re-parse keeps (`read_messages`) — anchored at the end of the stream, and the
    record reads failed (status, exit code, end time, `last`), so every reader (the panel, a PC's
    run list for the web) sees the failure instead of the ended run the message found. A refused
    resume used to fail only its queue item: the run stayed "done" and the web showed the message
    as delivered forever.
    """
    if _read_record(run_id) is None:
        return None
    moment = time.time() if now is None else now
    event = AgentEvent(kind="error", event_id=secrets.token_hex(16), text=reason, at=moment,
                       raw_index=raw_line_count(run_id))
    _append_private(messages_path(run_id), (event.model_dump_json() + "\n").encode())
    return _merge_record_locked(run_id, {
        "status": "failed", "exit_code": exit_code, "finished_at": moment,
        "last": event.summary(viewer=run_id),
    })


def note_error_locked(run_id: str, text: str, *, now: float | None = None) -> None:
    """An `error` line in `run_id`'s transcript (its messages file, anchored at the end of the stream) that leaves the run's status
    as it is: what a reader of the transcript (the CLI, the editor panel) sees of something that went wrong around an ended run, such
    as a message of the person's that was not delivered. While the caller owns ``record_lock(run_id)``."""
    if _read_record(run_id) is None:
        return
    event = AgentEvent(kind="error", event_id=secrets.token_hex(16), text=text, at=time.time() if now is None else now,
                       raw_index=raw_line_count(run_id))
    _append_private(messages_path(run_id), (event.model_dump_json() + "\n").encode())
    _merge_record_locked(run_id, {"last": event.summary(viewer=run_id)})


def fail_turn(run_id: str, reason: str, *, exit_code: int = 1, now: float | None = None) -> AgentRun | None:
    """:func:`fail_turn_locked` for a caller not holding the run's lock."""
    with record_lock(run_id):
        return fail_turn_locked(run_id, reason, exit_code=exit_code, now=now)


#: Who a command stops a run for, said by the caller acting for them (`StopActor` JSON): the server's mirror running
#: `galaius agents stop` for the person who pressed stop on the web.
STOP_BY_ENV = "GALAIUS_STOP_BY"


def caller_stop_actor(environment: Mapping[str, str]) -> StopActor:
    """Who asks this PC to stop a run from `environment` (a command's, an agent tool call's): the one a caller acting for
    someone names (`STOP_BY_ENV`), else the galaius run whose agent asks (its launch sets `GALAIUS_PARENT_RUN_ID`), else
    an agent session galaius did not start (its CLI's thread variable), else the person at this PC's terminal."""
    if said := environment.get(STOP_BY_ENV):
        return StopActor.model_validate_json(said)
    asking = environment.get("GALAIUS_PARENT_RUN_ID")
    run = _read_record(asking) if asking else None
    if run is not None:
        return StopActor(kind="agent", name=(run.agent or run.name)[:120], run_id=run.run_id)
    if any(environment.get(name) for name in Caller.THREAD):
        return StopActor(kind="agent", name=(environment.get("GALAIUS_RUN_ROLE") or None))
    return StopActor(kind="terminal")


def _cuts_nothing(answered: int | None, items: Iterable["QueueItem"]) -> bool:
    """A stop or SIGTERM after the run's answer (raw stream line `answered`, `answered_line`), no message turn claimed
    past it (a claimed queue item's `raw_index`: the stream length at claim), cuts nothing: the run is done. Only a run
    cut mid-work reads stopped and offers Continue (owner 2026-10-16: « Why are things always stopping... »: parents
    stopping their finished children). A position unknown on either side cuts."""
    return answered is not None and not any(
        item.started_at is not None and (item.raw_index is None or item.raw_index > answered) for item in items)


def _answer_stands(run: AgentRun, answered: int) -> bool:
    """`_cuts_nothing` for a run whose process is gone, its queue read without its lock."""
    from galaius.agents import agent_queue
    return _cuts_nothing(answered, agent_queue.items_seen(run.run_id))


def held(run: AgentRun) -> bool:
    """Whether no turn of `run` may start now, what is queued for it waiting: a stop holds it (`AgentRun.held_at`), or it is a
    web run of another account than the one this computer works for (`AccountHoldings.others`), whose tools and logins it
    would act with."""
    return run.held_at is not None or AccountHoldings().others(run.session_id)


def holds(by: StopActor | None) -> bool:
    """Whether a stop by `by` holds the run (`AgentRun.held_at`): a person's, his terminal's, his PC's agents switched off,
    a place removed. An agent's never does: a coordinator ending its finished agent sends it work again later, and its own
    subscription cap (None) is a cut, resumed by itself."""
    return by is not None and by.kind != "agent"


#: How long a run's stream must stand still on its answer before its process counts as resting (`resting`): a CLI that
#: has just heard from something it waited on opens its next turn within moments of that answer.
REST_SECONDS = 5.0
#: Per run, the state of its stream (`_stream_source`) `resting` last read no answer on.
_UNANSWERED: dict[str, str] = {}


def _works_at_its_end(run: AgentRun) -> bool:
    """Whether the end of `run`'s raw stream (`_SCAN_CHUNK` bytes) says by itself that it gave no answer since: its newest event about its
    own work is no ending (`StreamDigest.answered` is then None, whatever stands before). False: that end does not say, the whole stream
    does. Each step longer than `REST_SECONDS` with a message waiting had a dispatcher parse the whole transcript for this one
    word: 15 s of CPU at 414,000 lines (2026-12-31)."""
    provider, stream = PROVIDERS.get(run.provider), _raw_stream(run.run_id)
    if provider is None or stream is None:
        return False
    with stream:
        start = max(0, os.fstat(stream.fileno()).st_size - _SCAN_CHUNK)
        stream.seek(start)
        lines = stream.read().split(b"\n")
    for line in reversed(lines[1:] if start else lines):   # the first is cut, unless the stream begins there
        try:
            said = provider.events(line.decode(errors="replace").removesuffix("\r"), UsageLedger())
        except (KeyError, TypeError, ValueError):
            continue
        for event in reversed(said):
            if its_work(event, run.run_id) and not received(event, run.run_id):
                return event.kind != "done"
    return False


def resting(run: AgentRun, *, now: float | None = None) -> bool:
    """`run`'s turn gave its answer and its stream has not moved since (`REST_SECONDS`), yet its process lives on: it
    holds only what that turn left running behind it (a background command it waits on) and reads nothing sent to it
    until that ends. 2026-12-20: a coordinator waiting on its agents that way left two of its person's messages unread
    for a quarter of an hour, each shown as being worked on. Read outside the run's lock (its stream is read)."""
    if run.kind != "process" or not run.working():
        return False
    try:
        moved = raw_events_path(run.run_id).stat().st_mtime
    except OSError:
        return False
    if (time.time() if now is None else now) - moved < REST_SECONDS:
        return False
    # Mid-work with a still stream (a long tool call) is read once per state of that stream, never once a second.
    source = _stream_source(run.run_id)
    if _UNANSWERED.get(run.run_id) == source:
        return False
    # The answer is this process's own: past where its turn began, no turn claimed after it (`_cuts_nothing`). A turn
    # still starting up stands as still on the answer of the one before it.
    from galaius.agents import agent_queue
    answered = None if _works_at_its_end(run) else _digest(run).answered
    if answered is None or answered < (run.turn_from or 0) or not _cuts_nothing(answered, agent_queue.items_seen(run.run_id)):
        _UNANSWERED[run.run_id] = source
        return False
    _UNANSWERED.pop(run.run_id, None)
    return True


def end_resting(run: AgentRun) -> bool:
    """End the process `run` rests in (`resting`), so what waits for it opens its next turn: its reaper records the
    ending as the answer it gave (`finish`: a SIGTERM after an answer cuts nothing, the run reads done). False once its
    record moved on to another process, or nothing could be signalled."""
    with record_lock(run.run_id):
        stored = _read_record(run.run_id)
        if stored is None or stored.pid != run.pid or stored.lifecycle_token != run.lifecycle_token or not stored.process_running():
            return False
        return _terminate(stored.pid)


def stop(run_id: str, *, by: StopActor | None, expected_lifecycle_token: str | None = None, item_id: str | None = None) -> bool:
    """Ask a run to stop, recording who did (`by`; None: no one, its own subscription cap cut it). Returns False for an
    unknown run rather than raising. A run that had given its answer, no turn since, is ended and stays done
    (`_cuts_nothing`) when an agent stops it; a stop that `holds` reads stopped and holds it: nothing but a person starts
    it again (`AgentRun.held_at`), whatever is queued for it. `item_id`: only the turn that queue item opened stops, that
    item alone cancelled (`agent_queue.WITHDRAWN_STOPPED`, his take-back): what waits behind it stays queued, and the run is
    held only when nothing does."""
    # Read before the lock: `read_events` takes `record_lock` itself.
    known = _read_record(run_id)
    answered = None if known is None else _digest(known).answered
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None:
            return False
        if stored.lifecycle_token is None:
            return False
        token = (
            expected_lifecycle_token
            if expected_lifecycle_token is not None
            else stored.lifecycle_token
        )
        if token != stored.lifecycle_token:
            return False
        # Cancel first. A failed queue write must not leave a stopped run resumable with old work.
        try:
            from galaius.agents import agent_queue
            # His stop reads stopped even on a turn that had ended: he stopped the work it waited on (its agents').
            idle = not holds(by) and _cuts_nothing(answered, agent_queue.items_locked(run_id))
            if item_id is None:
                agent_queue.cancel_pending_locked(run_id)
            elif agent_queue.mark_locked(run_id, item_id, "cancelled", error=agent_queue.WITHDRAWN_STOPPED) is None:
                return False
            if item_id is None and by is not None:
                # A start refused at launch left this record and waits in line under the same id (`SpawnLine._defer`): stopped by
                # someone, its place goes too, or it starts when its turn comes (2026-12-20, five runs). A cap's cut (None) is
                # resumed by itself: its place stays. Circular layers: spawn_line imports run, which imports this module.
                from galaius.agents.spawn_line import SpawnLine
                SpawnLine.here().cancel(run_id)
            waiting = item_id is not None and any(item.state == "pending" for item in agent_queue.items_locked(run_id))
        except (ImportError, OSError, ValueError, RuntimeError):
            return False
        if stored.process_running():
            _terminate(stored.pid)
        # A run a message woke and no turn began on (`woken_from`) ends as it had ended, whoever stops it: nothing new happened, so
        # nothing is dated now and nothing is handed back; a person's stop still holds it (`held_at`). Its status is read again from
        # its kept ending (`_derive`), never `stopped` over an old end date.
        unstarted = stored.status == "starting" and stored.woken_from is not None and not stored.process_running()
        held = {"held_at": time.time()} if holds(by) and not waiting else {}
        if unstarted:
            updated = _merge_record_locked(run_id, {**held, "woken_from": None, "finished_at": stored.woken_from})
            if updated is not None:
                _derive(updated)
            return updated is not None
        updated = _merge_record_locked(run_id, {
            **held,
            "woken_from": None,
            "finished_at": stored.finished_at if idle and stored.finished_at else time.time(),
            "exit_code": 0 if idle else -signal.SIGTERM,
            "status": "done" if idle else "stopped",
            "stopped_by": None if idle or by is None else by.model_dump(mode="json"),
        })
        return updated is not None


def _read_record(run_id: str) -> AgentRun | None:
    try:
        payload = _read_private(_record_path(run_id))
        if payload is None:
            return None
        run = AgentRun.model_validate_json(payload)
    except (OSError, ValueError):
        return None
    if run.run_id != run_id:
        return None
    return _backfill_definition(run)


def _backfill_definition(run: AgentRun) -> AgentRun:
    """Offer legacy local links without consulting today's server roster for historical runs."""
    if run.definition_path is not None or not run.agent or run.agent_ref is not None:
        return run
    # A retired role may be absent from today's catalog. Listing history is a local
    # read, and must neither fetch current instructions nor substitute them for history.
    if CatalogConnection.path().exists():
        return run
    provider = PROVIDERS.get(run.provider)
    resolved = provider.definition_path(run.agent) if provider is not None else None
    if resolved is None:
        return run
    run.definition_path = str(resolved)
    return run


def merge_subscription(run_id: str, **changes: object) -> AgentRun | None:
    """`changes` to the run's `RunSubscription` (its limits, allowance, cap), merged under the
    record's lock; None for a run on no subscription."""
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None or stored.subscription is None:
            return None
        merged = RunSubscription.model_validate({**stored.subscription.model_dump(), **changes})
        return _merge_record_locked(run_id, {"subscription": merged.model_dump(mode="json")})


def repin(run_id: str, subscription: RunSubscription | None, fence: FenceSpec | None, usage_from: dict[str, int]) -> AgentRun | None:
    """A stopped run pinned to another login from now on (his « Continuer sur … », his pick, contract A9): a subscription,
    or None this PC's own; with the fence its next turns build (that login's folder). None unless it is stopped and not
    a member's lent run."""
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None or (stored.subscription is not None and stored.subscription.lent) or stored.status in {"running", "waiting"}:
            return None
        return _merge_record_locked(run_id, {"subscription": subscription.model_dump(mode="json") if subscription is not None else None, "pending_move": None,
                                             "fence": fence.model_dump(mode="json") if fence is not None else None, "usage_from": usage_from})


def login_folder(program: AgentProvider, pinned: RunSubscription | None) -> Path:
    """The folder `program`'s CLI logs in from for a run on `pinned`: its subscription's, None this PC's own login's."""
    return Subscription.of(pinned.subscription_id).folder if pinned is not None and pinned.subscription_id is not None else Subscription.default_home(program, os.environ)


def session_home(program: AgentProvider, run: AgentRun) -> Path:
    """The login folder holding `run`'s CLI session: its fence's own state folder, else its login's."""
    return run.fence.state / program.name if run.fence is not None else login_folder(program, run.subscription)


def resumable(program: AgentProvider, run: AgentRun, session: str, environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` for the next turn of `run` resuming `session` on `program`'s CLI: on the login `run` is pinned to
    (`RunSubscription.bound`), else on this PC's own whoever's process asked (`Subscription.unpinned`: a pinned run
    messaging an unpinned one), its session in the folder that turn reads (its fence's state, else that login's). One
    missing there is carried from whichever folder of this PC holds it (`Subscription.session_homes`, its fence's state),
    the newest copy, never over a newer file: a login signed out and in again, or a pin moved without it; a member's lent run
    looks in none of the owner's. Held nowhere: written again from the run's own stream (`AgentProvider.rebuild_session`),
    else refused typed (`session_missing`), never relaunched, a resume could only answer « No conversation found »."""
    environment = run.subscription.bound(environment) if run.subscription is not None else Subscription.unpinned(environment)
    if program.fenced is None or not program.auth_home_env:
        return environment  # a CLI keeping no session in a login folder: nothing to find
    cwd, state = Path(run.cwd or "."), run.fence.state / program.name if run.fence is not None else None
    home = state or program.auth_home(environment)
    holds = lambda folder: (files := program.session_files(folder, cwd, session)) and files[0].is_file()  # noqa: E731 — its first is the record its resume reads
    if holds(home):
        return environment
    # A member's run on a lent PC reaches none of the owner's logins (A3): only its own fence's state.
    owners = () if run.subscription is not None and run.subscription.lent else Subscription.session_homes(program, environment)
    looked = tuple(dict.fromkeys(folder for folder in (*owners, *((state,) if state else ())) if folder != home))
    held = [folder for folder in looked if holds(folder)]
    if not held:
        # Deleted with its login folder (a sign-out before 2026-11-09 removed it whole): written again from galaius's own
        # record of the run — its CLI's stream and the messages that started its turns.
        stream, begins = raw_events_path(run.run_id), 0 if run.went_on_in is None else run.went_on_in.line
        prompts = [*([] if begins else [(0, run.task)]), *((max(0, (event.raw_index or 0) - begins), event.text) for event in read_messages(run.run_id)
                                                           if event.kind == "message" and event.to_run == run.run_id and event.text and (event.raw_index or 0) >= begins)]
        try:
            rebuilt = stream.is_file() and program.rebuild_session(home, cwd, session, stream_lines(stream.read_text(encoding="utf-8", errors="replace"))[begins:], prompts)
        except OSError as error:
            log.warning("run %s: its session %s could not be written again from its stream: %s", run.run_id[:8], session[:8], error)
            rebuilt = False
        if rebuilt:
            log.warning("run %s resumes session %s written again in %s from its stream: no login folder held it", run.run_id[:8], session[:8], home)
            return environment
        raise SubscriptionRefused("session_missing", f"session {session} of run {run.run_id[:8]} is in none of this PC's {len(looked) + 1} login folders "
                                                     f"and {program.name} cannot rebuild it from the run's record: this conversation cannot continue, start a new one")
    source = max(held, key=lambda folder: program.session_files(folder, cwd, session)[0].stat().st_mtime)
    copied = Subscription.carry_session(program, source, home, cwd, session)
    log.warning("run %s resumes session %s carried from %s to %s (%d files): its login folder had none", run.run_id[:8], session[:8], source, home, copied)
    return environment


def movable(run: AgentRun, pinned: RunSubscription | None) -> AgentProvider:
    """Run `run`'s CLI, refused typed when it cannot move to `pinned` (None: this PC's own login): a member's lent run (on
    none of this PC's logins), a CLI no login runs, a subscription at its cap or of another CLI."""
    if run.subscription is not None and run.subscription.lent:
        raise SubscriptionRefused("lent", "a member's run on a lent PC runs on none of its CLI logins: it never moves to one")
    if (program := PROVIDERS.get(run.provider)) is None or not program.auth_home_env:
        raise SubscriptionRefused("pinned_elsewhere", f"a {run.provider} run runs on no CLI login: it has none to move to")
    if pinned is not None:
        pinned.check()
        Subscription.of(pinned.subscription_id).runs(run.provider)
    return program


def carry(run: AgentRun, pinned: RunSubscription | None) -> AgentRun:
    """Stopped `run`'s session carried to the login `pinned` names (None: this PC's own) and the run pinned there from now
    on (contract A9), from a subscription's folder or this PC's own login alike; a fenced run's session already sits in its
    own state folder. Refused as `movable` says, or when it started again meanwhile."""
    program = movable(run, pinned)
    session, source, target = run.provider_session_id or run.run_id, login_folder(program, run.subscription), login_folder(program, pinned)
    if run.fence is None and source != target:
        Subscription.carry_session(program, source, target, Path(run.cwd), session)
    # A default-login run's fence binds no login folder of its own (`MachineAgents._prepare_start`).
    fence = run.fence.rehomed(pinned.homes() if pinned is not None else {}) if run.fence is not None else None
    # Its usage is read on from here only: the readings already in its stream and session record are the old login's.
    home = run.fence.state / program.name if run.fence is not None else target
    files = (raw_events_path(run.run_id), *program.session_files(home, Path(run.cwd), session))
    moved = repin(run.run_id, pinned, fence, {str(path): path.stat().st_size for path in files if path.is_file()})
    if moved is None:
        raise PermissionError("this run started again meanwhile: it stays on its login")
    return moved


def steered_by_server(run_id: str) -> AgentRun | None:
    """Run `run_id` placed on a login by his server (`AgentMoveRequest`: his pick, or its own switch): from now on the
    server's: at a share of his it leaves that login where another of his may take the turn, and goes on there otherwise, never
    waiting as a run this PC started does (`walk.of_run`)."""
    return _update_fields(run_id, {"origin": "web"}, expected={"origin": "pc"})


def hold_move(run_id: str, pinned: RunSubscription | OwnLogin | None) -> AgentRun | None:
    """The move `carry_held` makes once run `run_id`'s turn ended (`OWN_LOGIN`: to this PC's own login; None: the one held, dropped)."""
    return _update_fields(run_id, {"pending_move": pinned.model_dump(mode="json") if isinstance(pinned, RunSubscription) else pinned})


def carry_held(run_id: str) -> AgentRun | None:
    """Run `run_id` between turns, with the move held for it made (`hold_move`); one refused now is dropped and said in
    the log, the run staying where it was."""
    with record_lock(run_id):  # read and carried whole: its turn's end and its dispatcher never both copy the session
        run = get_run(run_id)
        if run is None or run.pending_move is None or run.status in {"running", "waiting"}:
            return run
        try:
            return carry(run, run.pending_move if isinstance(run.pending_move, RunSubscription) else None)
        except (SubscriptionRefused, PermissionError, OSError) as error:
            log.warning("held move of %s to %s refused: %s", run_id[:8], run.pending_move, error)
            return hold_move(run_id, None) or run


def carry_to(run: AgentRun, login: UUID | None) -> AgentRun:
    """Stopped `run`, about to resume, moved to this PC's login `login` (None: its own) when the walk (`walk.of_run`) found its
    turn can run there and not on the login it is pinned to: the session carried and the run pinned there (`carry`), so a
    conversation never waits on one login while another of his still has usage (owner 2026-11-20 « swap subscriptions and take
    another one which has the limits »). Unchanged when it is there already, or when the copy cannot be made (logged: the turn is
    asked where it is, the vendor decides)."""
    if login == run.subscription_id:
        return run
    pin = None if login is None else RunSubscription(subscription_id=login, limits=(Subscription.of(login).limits() or SubscriptionLimits()))
    try:
        moved = carry(run, pin)
    except (SubscriptionRefused, PermissionError, OSError) as error:
        log.warning("run %s could not move to %s: %s", run.run_id[:8], login or "the PC's own login", error)
        return run
    log.warning("run %s moved from %s to %s: its login cannot take %s now", run.run_id[:8], run.subscription_id or "the PC's own login",
                login or "the PC's own login", run.model or "a turn")
    return moved


#: What a run carried from another PC keeps of that PC's record: what its conversation shows, never how it ran there
#: (its permission, fence, tools, login: threat-modeler 2026-11-09 Q1).
CARRIED_SHOWN: tuple[str, ...] = ("status", "started_at", "finished_at", "exit_code", "last", "cost_usd", "usage", *ContextGauge.model_fields)


def leaving(run_id: str) -> AgentRun | None:
    """Run `run_id` continued on another PC: nothing resumes it here by itself from now on (`cut_resume`)."""
    return _update_fields(run_id, {"resumes": None, "resume_at": None})


def carried_in(built: AgentRun, sent: Mapping[str, object]) -> AgentRun:
    """Run `built` (registered here from the server's facts and this PC's settings) with what its conversation shows
    taken from `sent`, the sending PC's record (`CARRIED_SHOWN`), saved; and that the session it was carried with is one it went on in,
    leaving the first its stream names."""
    went_on = sent.get("went_on_in")
    kept = {"went_on_in": went_on} if isinstance(went_on, dict) and went_on.get("session") == built.provider_session_id else {}
    run = AgentRun.model_validate({**built.model_dump(mode="json"), **{key: sent[key] for key in CARRIED_SHOWN if key in sent}, **kept})
    save_run(run)
    return run


def ancestor_run() -> AgentRun | None:
    """The running run the caller's process (`Caller.pid`) descends from (its pid and start time recorded on the run): the
    parent a launch cannot hide by clearing `GALAIUS_PARENT_RUN_ID` from its environment.

    Where runs have scopes the scope answers first (`Caller.scope_run`: `setsid -f` leaves a process in it; a unit
    `systemd-run` started is no one, `Caller.unowned`); this walk serves systems without one (Windows, macOS). Only
    the fence holds a run to its subscription (A3): a lent run starts only inside it; an unfenced run
    on the owner's own subscription can reach his own default login, never another account's. None in a process working for every
    run (`Caller.serve_none`): the run it was started below is not the one it works for."""
    if Caller.serves_none():
        return None
    ancestors = set(process_ancestry(Caller.current().pid))
    return next((run for run in running_runs() if run.pid is not None and (run.pid, run.pid_started) in ancestors), None)


def subscription_heard(run: AgentRun, events: list[AgentEvent]) -> None:
    """Usage readings in `run`'s new events: kept as its subscription's last (`Subscription.observe`).
    At a cap they reach (this run's allowance counted), the cap goes on the run (`RunSubscription.capped`)
    and, at `cut`, the run is stopped there; at `finish` its turn ends as it would, and its next turn
    is refused while the window stays at the cap (`RunSubscription.check`)."""
    windows = tuple(window for event in events for window in event.windows)
    if not windows or run.subscription is None or run.subscription.subscription_id is None:
        return
    try:
        usage = Subscription.of(run.subscription.subscription_id).observe(windows)
    except SubscriptionRefused:
        return  # signed out while it ran: nothing to keep
    cap = run.subscription.limits.reached(usage, run.subscription.allowance)
    if cap is None or (run.subscription.capped is not None and run.subscription.capped.window == cap.window):
        return
    merge_subscription(run.run_id, capped=cap)
    if cap.at_cap == "cut" and run.status in {"running", "waiting"}:
        stop(run.run_id, by=None)  # its own cause: the record's `capped`


def _merge_record_locked(run_id: str, updates: dict) -> AgentRun | None:
    """Merge owned fields into the current JSON record, retaining unknown future fields."""
    payload = _read_private(_record_path(run_id))
    if payload is None:
        return None
    try:
        raw = json.loads(payload)
        if not isinstance(raw, dict) or raw.get("run_id") != run_id:
            return None
        merged = AgentRun.written({**AgentRun._older(raw), **updates})  # an older record is written back in the one spelling; a stored cut as its own word first, so the update replaces it
        validated = AgentRun.model_validate(merged)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if "report_owed_to" not in updates and (owed := _report_owed_to(raw, validated)) is not None:
        merged["report_owed_to"] = owed
        validated = validated.model_copy(update={"report_owed_to": tuple(owed)})
    if validated.result_next is not None and raw.get("finished_at") is None and validated.finished_at is not None:
        merged["result"] = merged.pop("result_next")
        validated = validated.model_copy(update={"result": validated.result_next, "result_next": None})
    _replace_private(_record_path(run_id), json.dumps(merged, ensure_ascii=False).encode())
    return validated


def _report_owed_to(before: dict, run: AgentRun) -> list[str] | None:
    """What the write leaving `run` makes of `AgentRun.report_owed_to` (`before`: its record as stored); None: it stands as
    written. The write that ends its turn names the runs that turn's report resumes (`handback.owed_at_end`), in that
    same write: between a run reading ended and its report being queued to its asker (the hand-back's next look, seconds
    later), no reader took that asker for a run nothing is coming to (2026-12-22: a lead off its person's list of agents
    at work for 7 s, after its last agent ended). None is named once its turn is not ended, nor once it turns out to come
    back by itself from a cut (`self_resuming`: its stream says so in a later write). Under its record's lock: what is
    read here takes no other run's lock and lists no records."""
    named = before.get("report_owed_to")
    if run.finished_at is None:
        return [] if named else None
    ends = before.get("finished_at") is None and bool(run.askers)
    if not ends and not named:
        return None
    try:
        from galaius.agents.turns import handback   # noqa: PLC0415 — circular: the hand-back reads this module
        if ends:
            return list(handback.owed_at_end(run))
        return [] if self_resuming(run) else None
    except Exception:  # its end is written whatever this read met: the hand-back's look still carries its report
        log.exception("the runs run %s owes its report were not read as its turn ended", run.run_id[:8])
        return [] if named else None


def report_settled(run_id: str, askers: Collection[str], *, ended_at: float | None) -> AgentRun | None:
    """Run `run_id`'s turn that ended at `ended_at` no longer owes the runs `askers` its report (`AgentRun.report_owed_to`):
    handed (their queue says their turn is coming), read by them, or not coming. Read and written under its lock, so two
    settling at once drop both; nothing for another ending of it (it worked again since). The record when it changed."""
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None or stored.finished_at != ended_at:
            return None
        kept = [asker for asker in stored.report_owed_to if asker not in askers]
        return _merge_record_locked(run_id, {"report_owed_to": kept}) if len(kept) != len(stored.report_owed_to) else None


def _is_run_id(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def pin_revision_locked(run_id: str, ref: AgentRevisionRef) -> AgentRun | None:
    """Run `run_id`'s turns on prompt revision `ref` of its role from now on, while the caller holds `record_lock(run_id)`:
    `ResumeLaunch.of` resolves its prompt and policy from `agent_ref` at each turn (`agent_queue.QueueItem.begin_locked`).
    What its launch chose (`revision_chosen`) ends there."""
    return _merge_record_locked(run_id, {"agent_ref": ref.model_dump(mode="json"), "revision_chosen": False})


class QuestionRefused(ValueError):
    """Why a run may not put a question to the owner now (`ask_owner`)."""


class AlreadyPut(QuestionRefused):
    """The same thing was put to him in this conversation already."""


#: How many answered or withdrawn questions one run's record keeps (`AgentRun.settled_questions`).
SETTLED_QUESTIONS_MAX = 20


def _conversation_of(run: AgentRun) -> str | None:
    """The editor or terminal conversation `run` belongs to, by its id; None for a run started from the web, whose session
    names its computer: what follows it is its own chain (`AgentRun.successor`)."""
    session = run.continues_session or run.session_id
    return None if session is None or session.startswith("web-") else session


def questions_put(run_id: str) -> tuple[tuple[AgentRun, OwnerQuestion | SettledQuestion], ...]:
    """Every question put to the owner in run `run_id`'s conversation, waiting or settled, oldest first, each with the run
    holding it: its own, those of the runs it took over from (its predecessors' chains reach it) and of its conversation's other
    runs. Only a record naming a question is read (a cold listing of a long history takes 20 s, this 0.5 s)."""
    asker = get_run(run_id)
    if asker is None:
        return ()
    conversation, found = _conversation_of(asker), []
    for path in agents_dir().glob("*.json"):
        if path.name.endswith(".queue.json"):
            continue
        try:
            written = path.read_bytes()
        except OSError:
            continue
        if (b'"asking"' not in written and b'"settled_questions"' not in written) or (holder := get_run(path.stem)) is None:
            continue
        if holder.run_id == run_id or (conversation is not None and _conversation_of(holder) == conversation) or run_id in successors(holder):
            found += [(holder, question) for question in (*holder.asking, *holder.settled_questions)]
    return tuple(sorted(found, key=lambda put: put[1].question.at if isinstance(put[1], SettledQuestion) else put[1].at))


def successors(run: AgentRun) -> tuple[str, ...]:
    """Every run that ever took over from `run`, at any distance (`AgentRun.takers`), oldest first; never `run` itself."""
    return taken_over_since(run.run_id, lambda run_id: run if run_id == run.run_id else get_run(run_id))[1:]


def taken_over_since(run_id: str, read: Callable[[str], AgentRun | None]) -> tuple[str, ...]:
    """`run_id` and every run that ever took over from it, at any distance (`AgentRun.takers`), oldest first, each record
    read by `read`: where its work has been, wherever it is now (`relations.live`)."""
    found: dict[str, None] = {}
    waiting = [run_id]
    while waiting:
        if (at := waiting.pop()) in found:
            continue
        found[at] = None
        if (run := read(at)) is not None:
            waiting.extend(reversed(run.takers))
    return tuple(found)


def already_put(put: OwnerQuestion | SettledQuestion) -> str:
    """Why the thing `put` asks is not asked again, with what he said of it, or his silence."""
    question = put.question if isinstance(put, SettledQuestion) else put
    if question.news:
        return f"this news was already told in this conversation (« {question.question} »): say nothing twice"
    if not isinstance(put, SettledQuestion):
        return (f"already asked in this conversation and still waiting for him: « {question.question} ». Never ask it again, and do not "
                "do what it asks before he answers: keep working on the rest; his answer reaches you as his message")
    if put.decided is not None:
        return (f"already asked in this conversation and decided in his place: {earlier_label(put)}. His card says so and lets him change it: "
                "never ask it again; a change of his reaches you as his message")
    if put.answer is None:
        return (f"already asked in this conversation and withdrawn, he did not answer: « {question.question} ». Never ask it again, and do not "
                "do what it asked: decide without him, on a path that needs none")
    return f"already asked and answered in this conversation: {put.answer}. Act on that answer"


def earlier_label(put: SettledQuestion) -> str:
    """The answer the agent took for `put` in his place, as its card words it."""
    return put.question.answers[put.decided].label if put.decided is not None else ""


def _shows_more(question: OwnerQuestion, put: OwnerQuestion | SettledQuestion) -> bool:
    """Whether `question` shows him a file `put` did not, and he picked none of `put`'s answers."""
    earlier = put.question if isinstance(put, SettledQuestion) else put
    picked = isinstance(put, SettledQuestion) and earlier.picked_by(put.answer)
    return not picked and not {file.key for file in question.files} <= {file.key for file in earlier.files}


def may_ask(run_id: str, question: OwnerQuestion, *, again_after: float = math.inf) -> AgentRun:
    """The record of run `run_id`, which may put `question` to the owner. Raises QuestionRefused for a run that is not its
    conversation's coordinator (another run launched it: it asks its coordinator instead), for the same thing already put in its
    conversation by any run of it, waiting, answered or withdrawn (owner 2026-12-21: one question put five times in two hours by
    five runs) unless it is a news bringing a file or an explanation that one did not have, or a question showing what that one did not (`_shows_more`), or for one already holding `OPEN_MAX` unanswered questions.
    `again_after`: the same thing put longer ago than that (s) is put again: it happened again (`turns.held_card`)."""
    run = get_run(run_id)
    if run is None:
        raise QuestionRefused(f"no agent run {run_id!r}")
    if run.parent_run_id is not None:
        raise QuestionRefused(f"only the coordinator asks the owner: send this question to {run.root_run_id or run.parent_run_id} (agent_send) "
                              "and keep working on everything that does not depend on it")
    for _holder, put in reversed(questions_put(run_id)):
        earlier = put.question if isinstance(put, SettledQuestion) else put
        # A question he answered by picking is over; one waiting, or answered in his own words, comes back only with a file he did not have.
        more = question.brings_more(earlier) if question.news else _shows_more(question, put)
        if question.same_thing(earlier) and not more and question.at - earlier.at < again_after:
            raise AlreadyPut(already_put(put))
    if not question.news and sum(not item.news for item in run.asking) >= OPEN_MAX:
        raise QuestionRefused(f"{OPEN_MAX} questions already wait for the owner: decide this one yourself, or wait for an answer")
    return run


def ask_owner(run_id: str, question: OwnerQuestion, *, again_after: float = math.inf) -> AgentRun:
    """Post `question` on run `run_id` for the owner, never waiting on it; QuestionRefused when it may not (`may_ask`). A news told
    again with a file or an explanation it did not have takes the place of the one still waiting, whichever run of the conversation holds it."""
    with record_lock(run_id):   # two calls at once never post the same thing twice
        run = may_ask(run_id, question, again_after=again_after)
        held = [item for item in run.asking if not question.same_thing(item)]
        if question.news:  # news never blocks a question: past OPEN_MAX news items, the oldest leaves
            news = [item for item in held if item.news]
            held = [item for item in held if not item.news or item in news[len(news) - OPEN_MAX + 1:]]
        posted = _merge_record_locked(run_id, {"asking": [*(item.model_dump(mode="json") for item in held), question.model_dump(mode="json")]})
    if posted is None:
        raise QuestionRefused(f"run {run_id!r}'s record could not be written")
    for holder, put in questions_put(run_id) if question.news else ():
        if holder.run_id != run_id and isinstance(put, OwnerQuestion) and question.same_thing(put):
            with record_lock(holder.run_id):
                settle_question_locked(holder.run_id, put, None)
    return posted


def question_answered(run_id: str, message_id: str | None) -> OwnerQuestion | None:
    """The question of run `run_id`, waiting or settled (a tap sent again), a person's message `message_id` answers; None when
    it answers none."""
    run = get_run(run_id) if message_id is not None else None
    return next((question for question in (*run.asking, *(item.question for item in run.settled_questions))
                 if question.answer_id == message_id), None) if run is not None else None


def hand_over_result(run_id: str, result: RunResult) -> AgentRun | None:
    """What run `run_id` hands its person as its turn ends (`AgentRun.result_next`), in place of one it handed over earlier in that turn."""
    return _update_fields(run_id, {"result_next": result.model_dump(mode="json")})


def settle_question_locked(run_id: str, question: OwnerQuestion, answer: str | None) -> None:
    """Close `question` on run `run_id`'s record while the caller holds `record_lock(run_id)`: `answer`, his as its run read
    it, or None when it is withdrawn, never answered for him."""
    if (run := get_run(run_id)) is None or question not in run.asking:
        return
    settled = [*run.settled_questions, SettledQuestion(question=question, answer=answer)][-SETTLED_QUESTIONS_MAX:]
    _merge_record_locked(run_id, {"asking": [held.model_dump(mode="json") for held in run.asking if held != question],
                                  "settled_questions": [item.model_dump(mode="json") for item in settled]})


def decide_question(run_id: str, question_id: str, option: int) -> OwnerQuestion:
    """Close the question `question_id` (its id, or its short name) run `run_id` still holds on the answer `option` its agent takes in his
    place: its record says which (`SettledQuestion.decided`), so his card says what was decided and lets him change it, instead of
    asking on. Only a question of his taste: any other is his alone, and stays open. Owner 2026-12-29: an agent wrote « Le personnage 2 est
    choisi » beside a card that still asked him which one he preferred. Raises QuestionRefused; the question as it was asked."""
    with record_lock(run_id):
        run = get_run(run_id)
        held = next((question for question in run.asking if not question.news and question_id in (question.id, question.short)), None) if run is not None else None
        if held is None:
            raise QuestionRefused(f"run {run_id!r} holds no open question {question_id!r}: he answered it, or it was closed already")
        if not held.his_taste:
            raise QuestionRefused(f"« {held.question} » is his alone ({held.criticality}): its act stays not done until he answers. Keep working on what does not depend on it")
        if not 0 <= option < len(held.answers):
            raise QuestionRefused(f"this question has {len(held.answers)} answers: option is the place of the one you took, from 0")
        settled = [*run.settled_questions, SettledQuestion(question=held, decided=option)][-SETTLED_QUESTIONS_MAX:]
        if _merge_record_locked(run_id, {"asking": [other.model_dump(mode="json") for other in run.asking if other != held],
                                         "settled_questions": [item.model_dump(mode="json") for item in settled]}) is None:
            raise QuestionRefused(f"run {run_id!r}'s record could not be written")
    return held


def withdraw_question(run_id: str, question_id: str) -> None:
    """Take the one question `question_id` run `run_id` still holds off his screen, unanswered: what it said is over."""
    with record_lock(run_id):
        run = get_run(run_id)
        for question in run.asking if run is not None else ():
            if question.id == question_id:
                settle_question_locked(run_id, question, None)


def reword_question(run_id: str, question_id: str, words: OwnerQuestion) -> None:
    """The question `question_id` run `run_id` still holds, said in `words` from now on: the same card, asked when it was, that rings no more."""
    with record_lock(run_id):
        run = get_run(run_id)
        if run is not None and any(question.id == question_id for question in run.asking):
            _merge_record_locked(run_id, {"asking": [
                (words.model_copy(update={"id": held.id, "at": held.at}) if held.id == question_id else held).model_dump(mode="json") for held in run.asking]})


def withdraw_questions(run_id: str) -> tuple[OwnerQuestion, ...]:
    """Take every question run `run_id` still holds off his screen, unanswered; those withdrawn."""
    with record_lock(run_id):
        run = get_run(run_id)
        waiting = tuple(question for question in run.asking if not question.news) if run is not None else ()
        for question in waiting:
            settle_question_locked(run_id, question, None)
    return waiting


def community_changed(run_id: str, change: Callable[[CommunityAgent], CommunityAgent | None]) -> AgentRun | None:
    """Community run `run_id` with its `community` replaced by `change(community)` under the record's lock (what it was lent,
    its requests: `galaius.agents.lending`); unchanged when `change` gives None. None for no community run."""
    with record_lock(run_id):
        run = get_run(run_id)
        if run is None or run.community is None:
            return None
        changed = change(run.community)
        return run if changed is None else _merge_record_locked(run_id, {"community": changed.model_dump(mode="json")})


def note_asker_locked(run_id: str, asker: str) -> AgentRun | None:
    """Add run `asker` to run `run_id`'s `asked_by` while the caller holds `record_lock(run_id)`; the record when it
    changed. Only another run of this PC counts (a UUID with a record): never the person (« operator »), an automatic
    resume, the run itself or its parent, a run already listed or past `ASKED_BY_MAX`, nor an answer going back up: a
    child handing back to its parent, or a run replying to one it works for."""
    run = get_run(run_id)
    sender = get_run(asker) if _is_run_id(asker) else None
    if (run is None or sender is None or asker == run.run_id or asker in run.askers
            or len(run.asked_by) >= ASKED_BY_MAX or run_id in sender.askers):
        return None
    return _merge_record_locked(run_id, {"asked_by": [*run.asked_by, asker]})


def _update_fields(
    run_id: str, updates: dict, *, expected: dict | None = None,
) -> AgentRun | None:
    """Atomically merge only fields owned by one writer.

    ``expected`` lets a derived read avoid publishing a stale value after a lifecycle writer has
    changed the same field. Unknown JSON keys are copied through unchanged for forward readers.
    """
    with record_lock(run_id):
        payload = _read_private(_record_path(run_id))
        if payload is None:
            return None
        try:
            raw = json.loads(payload)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict) or raw.get("run_id") != run_id:
            return None
        if expected and any(raw.get(key) != value for key, value in expected.items()):
            return AgentRun.model_validate(raw)
        return _merge_record_locked(run_id, updates)


def _write(run: AgentRun) -> None:
    """Write a complete caller-owned snapshot, preserving unknown fields on disk."""
    with record_lock(run.run_id):
        payload = _read_private(_record_path(run.run_id))
        if payload is None:
            _replace_private(_record_path(run.run_id), run.model_dump_json().encode())
            return
        try:
            raw = json.loads(payload)
        except (TypeError, ValueError, json.JSONDecodeError):
            raw = {}
        merged = AgentRun.written({**AgentRun._older(raw), **run.model_dump(mode="json")})
        _replace_private(_record_path(run.run_id), json.dumps(merged, ensure_ascii=False).encode())


def save_run(run: AgentRun) -> None:
    """Persist a typed run after its owning lifecycle changed it."""
    _write(run)


#: Record fields that describe how the run's PREVIOUS turn ended, cleared when it starts another
#: one: a cause and hour kept from an earlier cut were read as this turn's, so a run cut off today
#: was shown as cut off yesterday, and the one that ended cleanly after it inherited that cause.
PREVIOUS_ENDING: dict[str, None] = dict.fromkeys(("exit_code", "finished_at", "woken_from", "last_turn_end", "stopped_by", "held_at", "replaced_by", "interruption", "resumes", "resume_at"))


def begin_turn(
    run_id: str, *, pid: int, model: str | None = None,
    requested_criterion: str | None = None, reasoning: str | None = None, served_tools: tuple[str, ...] | None | EllipsisType = ...,
) -> AgentRun | None:
    """Move one stopped run back to active state for a newly spawned provider turn."""
    with record_lock(run_id):
        return begin_turn_locked(run_id, pid=pid, model=model, requested_criterion=requested_criterion, reasoning=reasoning, served_tools=served_tools)


def begin_turn_locked(
    run_id: str, *, pid: int, model: str | None = None,
    requested_criterion: str | None = None, reasoning: str | None = None, served_tools: tuple[str, ...] | None | EllipsisType = ...,
) -> AgentRun | None:
    """Same transition for a caller already holding ``record_lock(run_id)``. A turn put on another model than the run's last one
    says so in its events, with the model its start asked for: a switch is never only a field rewritten. `served_tools`: this
    turn's (`AgentRun.served_tools`, None among them); `...`: its caller does not know them, the record keeps its own."""
    before = _read_record(run_id)
    updates = {
        **_process_identity(pid, run_id), "lifecycle_token": secrets.token_hex(16), "turn_from": raw_line_count(run_id),
        "status": "running", **PREVIOUS_ENDING,
        **({"back_from": [*before.back_from, before.taken_by]} if before is not None and before.taken_by is not None else {}),
        "pending_model": None, "pending_criterion": None, "pending_reasoning": None,
    }
    if model is not None:
        updates["model"] = model
    if requested_criterion is not None:
        updates["requested_criterion"] = requested_criterion
    if reasoning is not None:
        updates["reasoning"] = reasoning
    if served_tools is not ...:
        updates["served_tools"] = served_tools
    current = _merge_record_locked(run_id, updates)
    if current is not None and before is not None and before.model and model and model != before.model:
        # In its messages file, the one side channel the raw-stream re-parse keeps (`fail_turn_locked`).
        asked = before.requested_model or before.requested_criterion
        event = AgentEvent(kind="other", raw_type="model_switch", event_id=secrets.token_hex(16), at=time.time(), raw_index=raw_line_count(run_id),
                           text=f"Galaius: this turn runs on {model}, the last one ran on {before.model}" + (f" (asked: {asked})" if asked else ""))
        _append_private(messages_path(run_id), (event.model_dump_json() + "\n").encode())
    return current


def record_pending_policy(
    run_id: str, *, model: str | None, criterion: str | None, reasoning: str | None,
) -> AgentRun | None:
    """Record a fresh policy without pretending an already-running vendor applied it."""
    return _update_fields(run_id, {
        "pending_model": model,
        "pending_criterion": criterion,
        "pending_reasoning": reasoning,
    })


def get_run(run_id: str) -> AgentRun | None:
    """Read one canonical run record without deriving the whole registry: the caller's own copy, its file read again only once it moved."""
    run = _whole_record(run_id)
    return None if run is None else run.model_copy()


def append_event(run_id: str, event: AgentEvent) -> None:
    """Persist an event AND fold it into the run record.

    The record has to carry the running totals, not just the event log: the VS Code panel reads
    these files directly and cannot replay a whole JSONL per row, so a cost or activity line
    computed only on the Python read path would show up there as blank and free. Folding here
    keeps it O(1) per event and makes the record authoritative for every reader.
    """
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None:
            return
        if event.kind in ("error", "rate_limit") and event.text:
            # The vendor can take longer to answer "you've reached your limit" than the launch
            # waits, so this is where a late refusal is heard at all. Remembering it here is what
            # stops the NEXT launch spending a child on the same dead model.
            #
            # The `rate_limit` line counts as well as the `error` one, and is the more useful of
            # the two: it is the line that NAMES the exhausted window and when it reopens, while
            # the error that follows it a moment later says only "switch to another model". The
            # error can no longer shorten what the rate-limit line already wrote (`record_refusal`
            # never lowers a live block), so hearing both is strictly better than hearing one.
            _remember_vendor_refusal(stored, event.text, cut=event.cut)
        elif event.kind in ("text", "tool", "thinking") and event.usage.prompt > 0:
            # The MODEL answering — a turn that read tokens; the CLI's own notice reads none:
            # whatever an earlier refusal left against it is over, whatever reset it named. An
            # `allowed` rate-limit line proves nothing: one pool can allow while another refuses.
            quota.served(stored.provider, stored.model, subscription=stored.subscription_id)
        terminal = stored.status in TERMINAL_STATUSES
        same_turn = event.turn_id is None or event.turn_id == stored.provider_turn_id
        newer_root_turn = (
            stored.kind == "conversation" and event.kind in ("started", "prompt")
            and event.turn_id is not None and event.turn_id != stored.provider_turn_id
        )
        if stored.kind == "conversation" and event.turn_id is not None and not same_turn \
                and not newer_root_turn:
            return
        if terminal and same_turn:
            return

        _append_private(events_path(run_id), (event.model_dump_json() + "\n").encode())
        updates: dict[str, object] = {}
        if event.cost_usd is not None:
            updates["cost_usd"] = (stored.cost_usd or 0.0) + event.cost_usd
        if event.kind == "tool" and event.tool is not None and event.tool not in stored.tools:
            updates["tools"] = [*stored.tools, event.tool]
        if event.usage.reported:
            updates["usage"] = (stored.usage + event.usage).model_dump(mode="json", exclude_none=True)
        updates.update(event.gauge_onto(stored))
        if event.kind == "compacted":
            updates["compacted_to"] = event.context_tokens
        summary = event.summary(viewer=run_id)
        if summary:  # system/hook events summarise to nothing; they must not blank the row
            updates["last"] = summary
        if stored.kind == "conversation":
            if newer_root_turn:
                updates.update(provider_turn_id=event.turn_id, status="running", finished_at=None)
            if event.kind == "done":
                updates.update(status="done", finished_at=event.at or time.time())
            elif event.kind == "cancelled":
                updates.update(status="cancelled", finished_at=event.at or time.time())
            elif event.kind == "error":
                updates.update(status="failed", finished_at=event.at or time.time())
            elif event.kind == "interaction":
                updates["status"] = "waiting"
            elif not terminal and event.kind in ("started", "prompt", "text", "thinking", "tool"):
                updates["status"] = "running"
        elif stored.kind == "provider_child":
            was_terminal = stored.status in TERMINAL_STATUSES
            if event.kind == "done":
                updates["status"] = "done"
            elif event.kind == "cancelled":
                updates["status"] = "cancelled"
            elif event.kind == "error":
                updates["status"] = "failed"
            elif event.kind == "interaction" and not was_terminal:
                updates["status"] = "waiting"
            elif not was_terminal and event.kind in ("started", "prompt", "text", "thinking", "tool"):
                updates["status"] = "running"
            if event.kind in ("done", "error", "cancelled") and stored.finished_at is None:
                updates["finished_at"] = event.at or time.time()
        _merge_record_locked(run_id, updates)


class _ConversationProjector(BaseModel):
    """The conversation event cursor, persistence, and snapshot boundary."""

    _seen: dict[str, set[str]] = PrivateAttr(default_factory=dict)
    _sequences: dict[str, int] = PrivateAttr(default_factory=dict)

    def apply_child(self, child: AgentRun, event: AgentEvent) -> AgentRun | None:
        parent_run_id = child.parent_run_id
        root_run_id = child.root_run_id
        spawned_by_event_id = child.spawned_by_event_id
        if parent_run_id is None or root_run_id is None or spawned_by_event_id is None:
            raise ValueError("provider child metadata is incomplete")
        upsert_provider_child(
            run_id=child.run_id,
            provider=child.provider,
            parent_run_id=parent_run_id,
            root_run_id=root_run_id,
            spawned_by_event_id=spawned_by_event_id,
            cwd=child.cwd,
            task=child.task or None,
            requested_model=child.requested_model,
            status=child.status,
            started_at=child.started_at,
            finished_at=child.finished_at,
        )
        return self.apply(parent_run_id, event)

    def apply(self, run_id: str, event: AgentEvent) -> AgentRun | None:
        if run_id not in self._seen:
            persisted = read_events(run_id)
            self._seen[run_id] = {item.event_id for item in persisted if item.event_id}
            self._sequences[run_id] = max(
                (item.sequence or 0 for item in persisted), default=0
            )
        if event.event_id and event.event_id in self._seen[run_id]:
            return None
        self._sequences[run_id] += 1
        event.sequence = self._sequences[run_id]
        if event.event_id:
            self._seen[run_id].add(event.event_id)
        if event.at is None:
            event.at = time.time()
        if event.kind == "text" and ":delta:" in event.event_id:
            return get_run(run_id)
        append_event(run_id, event)
        return get_run(run_id)


class _BillingSummary(BaseModel):
    charge_path: AggregateChargePath
    paths: list[ChargePath]
    cost_certainty: CostCertainty


def billing_summary(runs: list[AgentRun]) -> _BillingSummary:
    paths: list[ChargePath] = list(dict.fromkeys(run.charge_path for run in runs))
    aggregate: AggregateChargePath = paths[0] if len(paths) == 1 else "mixed"
    certainty: CostCertainty = (
        "known" if paths and all(run.cost_certainty == "known" for run in runs) else "unknown"
    )
    return _BillingSummary(charge_path=aggregate, paths=paths, cost_certainty=certainty)


def upsert_provider_child(
    *, run_id: str, provider: str, parent_run_id: str, root_run_id: str,
    spawned_by_event_id: str, cwd: str, task: str | None, requested_model: str | None,
    status: RunStatus, started_at: float | None = None, finished_at: float | None = None,
) -> AgentRun:
    """Create or enrich one provider-native child without replay or order regressions."""
    with record_lock(run_id):
        run = _read_record(run_id)
        if run is not None and (
            run.kind != "provider_child"
            or run.provider != provider
            or run.root_run_id != root_run_id
            or run.parent_run_id != parent_run_id
        ):
            raise ValueError("provider child identity collision")
        if run is None:
            observed_at = time.time()
            parent = _read_record(parent_run_id)
            root = _read_record(root_run_id)
            run = AgentRun(
                run_id=run_id,
                kind="provider_child",
                provider=provider,
                name="subagent",
                task=task or "",
                cwd=cwd,
                project=project_for(cwd),
                pid=None,
                model=requested_model,
                parent_run_id=parent_run_id,
                root_run_id=root_run_id,
                session_id=parent.session_id if parent is not None and parent.session_id is not None else root.session_id if root is not None else None,
                spawned_by_event_id=spawned_by_event_id,
                provider_session_id=run_id,
                connection="local_session",
                requested_model=requested_model,
                charge_path="unknown",
                cost_certainty="unknown",
                capabilities=["collaboration"],
                started_at=started_at if started_at is not None else observed_at,
                finished_at=finished_at,
                status=status,
            )
            _replace_private(_record_path(run_id), run.model_dump_json().encode())
        rank = {"starting": 0, "running": 1, "waiting": 2, "cancelled": 3,
                "done": 4, "failed": 4, "interrupted": 4, "stopped": 4, "foreign": 4}
        updates: dict[str, object] = {}
        if task:
            updates["task"] = task
        if requested_model:
            updates.update(requested_model=requested_model, model=requested_model)
        if status in ("starting", "running") or run.spawned_by_event_id is None:
            updates["spawned_by_event_id"] = spawned_by_event_id
        if rank[status] >= rank[run.status]:
            updates["status"] = status
        if started_at is not None:
            updates["started_at"] = min(run.started_at, started_at)
        if finished_at is not None:
            updates["finished_at"] = finished_at
        elif status in ("done", "failed", "cancelled") and run.finished_at is None:
            updates["finished_at"] = time.time()
        current = _merge_record_locked(run_id, updates)
        return current or run


def _record_message_event_locked(
    *, from_run: str, to_run: str, text: str, event_id: str | None = None, **fields: Unpack[MessageFields],
) -> str | None:
    if _read_record(to_run) is None:
        return None
    message_id = event_id or secrets.token_hex(16)
    for side in (from_run, to_run):
        if side in SYSTEM_SENDERS or is_session_sender(side):
            continue  # the recipient's transcript alone holds a machine's or an outside session's line
        event = AgentEvent(kind="message", event_id=message_id, text=text, from_run=from_run, to_run=to_run, at=time.time(),
                           raw_index=raw_line_count(side), **fields)
        _append_private(messages_path(side), (event.model_dump_json() + "\n").encode())
        if _read_record(side) is not None:
            _merge_record_locked(side, {"last": event.summary(viewer=side)})
    return message_id


def record_message_event(
    *, from_run: str, to_run: str, text: str, event_id: str | None = None, **fields: Unpack[MessageFields],
) -> str | None:
    """Record one exchange and return its stable id for delivery metadata."""
    with ExitStack() as stack:
        for side in sorted({from_run, to_run}):
            stack.enter_context(record_lock(side))
        return _record_message_event_locked(from_run=from_run, to_run=to_run, text=text, event_id=event_id, **fields)


def record_message_event_locked(
    *, from_run: str, to_run: str, text: str, event_id: str | None = None, **fields: Unpack[MessageFields],
) -> str | None:
    """Record an exchange while the caller owns every needed run lock."""
    return _record_message_event_locked(from_run=from_run, to_run=to_run, text=text, event_id=event_id, **fields)


def record_message(*, from_run: str, to_run: str, text: str) -> bool:
    """Record one agent addressing another, on BOTH transcripts.

    Written to each side because an exchange visible to only one of them is not an exchange: the
    sender's history should show what it asked for, and the recipient's should show the request
    directly above whatever it did next. Returns False for an unknown recipient rather than
    writing a message nobody can receive.
    """
    return record_message_event(from_run=from_run, to_run=to_run, text=text) is not None


#: Bytes read at a time where a whole raw stream is only scanned for its newlines (`raw_line_count`, `events_from`):
#: what a run's length costs in memory, whatever it grew to (81 MB transcripts are real).
_SCAN_CHUNK = 1 << 20


def _raw_stream(run_id: str) -> BinaryIO | None:
    """The run's raw vendor stream open for reading; None when it has none."""
    try:
        return os.fdopen(_open_private(raw_events_path(run_id), os.O_RDONLY, create=False), "rb")
    except OSError:
        return None


def raw_stream(run_id: str) -> BinaryIO | None:
    """The run's raw vendor stream open for reading, for a reader of its own lines (`recorded_calls`); None when it is not kept."""
    return _raw_stream(run_id)


def raw_line_count(run_id: str) -> int:
    """How many lines the vendor stream holds right now — where a message lands in it. Its newlines counted chunk by
    chunk, never decoded: the lines `stream_lines` splits it into (a last one without its newline counts)."""
    stream = _raw_stream(run_id)
    if stream is None:
        return 0
    count, last = 0, b"\n"
    with stream:
        while chunk := stream.read(_SCAN_CHUNK):
            count, last = count + chunk.count(b"\n"), chunk[-1:]
    return count + (last != b"\n")


def _raw_lines(run_id: str, first: int) -> Iterator[str] | None:
    """The run's raw stream lines from line `first` on, as `stream_lines` splits the whole stream, read a chunk at a
    time: the lines before `first` are only counted, never decoded nor held. None when it holds no byte."""
    stream = _raw_stream(run_id)
    if stream is None:
        return None
    if os.fstat(stream.fileno()).st_size == 0:
        stream.close()
        return None
    return _lines_of(stream, first)


def _lines_of(stream: BinaryIO, first: int) -> Iterator[str]:
    with stream:
        skip, rest = first, b""
        while chunk := stream.read(_SCAN_CHUNK):
            if skip:
                if (count := chunk.count(b"\n")) < skip:
                    skip -= count
                    continue
                at = -1
                for _ in range(skip):
                    at = chunk.index(b"\n", at + 1)
                chunk, skip = chunk[at + 1:], 0
            # A newline byte never sits inside a UTF-8 sequence: each line decodes as the whole stream would.
            *lines, rest = (rest + chunk).split(b"\n")
            for line in lines:
                yield line.decode(errors="replace").removesuffix("\r")
        if rest and not skip:
            yield rest.decode(errors="replace").removesuffix("\r")


def message_for(run_id: str, message_id: str) -> AgentEvent | None:
    """Find one recipient-side message without copying its text into queue metadata."""
    return next((event for event in read_messages(run_id) if event.event_id == message_id), None)


def _interleave(parsed: list[AgentEvent], messages: list[AgentEvent],
                total_raw: int) -> list[AgentEvent]:
    """Both streams in the order they happened.

    The vendor writes no timestamps, so a message carries the raw-line count at the moment it was
    sent: it belongs before every parsed event that came from a later line. Appending messages at
    the end instead showed each question after the answer it prompted.
    """
    def anchor(event: AgentEvent) -> int:
        # An event with no anchor is placed at the END: we do not know when it happened, and
        # reading "unknown" as position zero put every such message above the run's first turn.
        return event.raw_index if event.raw_index is not None else total_raw

    out: list[AgentEvent] = []
    pending = sorted(messages, key=anchor)
    for event in parsed:
        while pending and anchor(pending[0]) <= anchor(event):
            out.append(pending.pop(0))
        out.append(event)
    return out + pending


def stream_signature(run_id: str) -> tuple:
    """What a run's normalised events are built from: its raw stream and its messages. Equal
    signatures mean an identical rebuild, so a poller can skip the re-parse."""
    return FileStamp.at(raw_events_path(run_id)), FileStamp.at(messages_path(run_id))


def mirror_is_current(run_id: str) -> bool:
    """Whether the run's normalised mirror was written after the last change of what it is built from
    (`stream_signature`): a process taking over the mirroring leaves such a run alone until it moves. Strictly after: a
    line appended in the clock tick the mirror was written in leaves both at one time, and is read once more."""
    mirror = FileStamp.at(events_path(run_id))
    return mirror is not None and all(source is None or mirror.mtime_ns > source.mtime_ns for source in stream_signature(run_id))


@functools.cache
def _reader_code() -> str:
    """Fingerprint of the code turning a run's streams into events and a digest: a release that
    reads streams differently reads a run again where it is asked alone, or listed while it may still come back (`_over`)."""
    from galaius.agents.transport import codex_items, events
    from galaius.agents import providers

    code = hashlib.sha256()
    for module in (events, codex_items, providers):
        code.update(Path(module.__file__).read_bytes())
    for reader in (StreamReader, _lines_of, read_events, _interleave, _carry_observed_at, _mirror_normalised, StreamDigest.of):
        code.update(inspect.getsource(reader).encode())
    return code.hexdigest()[:16]


def _stream_source(run_id: str) -> str:
    """What a run's derived events are built from right now: the reader code, the raw stream and
    the messages, or the directly appended events when there is no raw stream."""
    raw, messages = stream_signature(run_id)
    appended = None
    if raw is None:
        try:
            stat = events_path(run_id).stat()
            appended = stat.st_mtime_ns, stat.st_size
        except OSError:
            pass
    return f"{_reader_code()}|{raw}|{messages}|{appended}"


def read_messages(run_id: str) -> list[AgentEvent]:
    """The messages recorded on `run_id`'s side (sent to it, or by it), oldest first."""
    try:
        payload = _read_private(messages_path(run_id))
        lines = [] if payload is None else stream_lines(payload.decode())
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(AgentEvent.model_validate_json(line))
        except ValueError:
            continue
    return out


def messages() -> list[AgentEvent]:
    """Every recorded exchange, in order — the edges a sequence or graph view draws. Deduped,
    since each message is stored on both sides."""
    seen: set[tuple] = set()
    out: list[AgentEvent] = []
    for run in list_runs():
        for event in read_events(run.run_id):
            if event.kind != "message":
                continue
            key = (event.from_run, event.to_run, event.text)
            if key in seen:
                continue
            seen.add(key)
            out.append(event)
    return out


#: Least seconds between two record writes that only move a run's live thinking estimate (Claude says one every
#: ~150-250 tokens): every surface reading the record (a run list, the server's mirror of it) sees it grow at most
#: this often. A settled turn, or any other field moving with it, is written at once.
THINKING_EVERY = 1.5
_thought_at: dict[str, float] = {}  # run id -> when this process last wrote its live estimate (`time.monotonic`)


def _thinking_update(stored: AgentRun, estimate: int, *, urgent: bool) -> dict[str, int | None]:
    """The record's `thinking_live` move, when due: the turn's thinking as it thinks (a ledger's estimate, never an
    event's), held back while only it grows faster than `THINKING_EVERY`; `urgent` = another field is written now."""
    live, now = estimate or None, time.monotonic()
    if stored.thinking_live == live or not (urgent or live is None or now - _thought_at.get(stored.run_id, -math.inf) >= THINKING_EVERY):
        return {}
    if live is None:
        _thought_at.pop(stored.run_id, None)
    else:
        _thought_at[stored.run_id] = now
    return {"thinking_live": live}


def _handed(run_id: str) -> dict[str, int | None]:
    """The raw line each message queued for run `run_id` was handed to it at (its queue item's; None: not yet), by
    message id; empty when its queue cannot be read, each message then taken where it is written (`WakeReply`)."""
    from galaius.agents import agent_queue  # it imports this module

    try:
        return {item.message_id: item.raw_index for item in agent_queue.items_seen(run_id)}
    except (OSError, agent_queue.CorruptQueueStateError):
        return {}


class KeptSession:
    """What the CLI of `run` keeps of its session in its own files, for a line of its stream that leaves some of it out (`AgentProvider.kept_item`):
    looked for in its fence's state, else in every login folder of this PC (`Subscription.session_homes`: a run moves between them), and only
    once a line asks. `session`: the CLI's, said by the stream's first line before the record holds it."""

    def __init__(self, run: AgentRun | None) -> None:
        self.run, self.session = run, run.provider_session_id if run is not None else None
        self._files: tuple[Path, ...] = ()

    def _found(self) -> tuple[Path, ...]:
        run, program = self.run, PROVIDERS[self.run.provider]
        homes = (run.fence.state / program.name,) if run.fence is not None else Subscription.session_homes(program, Caller.environ())
        files = {path: path.stat().st_mtime for home in homes for path in program.session_files(home, Path(run.cwd or "."), self.session) if path.is_file()}
        return tuple(sorted(files, key=files.__getitem__))

    def item(self, item_id: str) -> dict | None:
        if self.run is None or not self.session:
            return None
        program = PROVIDERS[self.run.provider]
        if self._files and (held := program.kept_item(self._files, item_id)) is not None:
            return held
        try:
            self._files = self._found()
        except OSError:
            return None
        return program.kept_item(self._files, item_id)


def _session_said(run: AgentRun, first: str | None) -> str | None:
    """`run`'s session, `first` the one its stream names first."""
    return first if run.went_on_in is None else run.went_on_in.session


class StreamReader:
    """A run's events as `read_events` returns them — its raw vendor stream through its provider's parser, a corrupt or
    half-written line skipped, the messages recorded on its side placed at the raw line each was sent at (`_interleave`)
    — from raw line `first` on, read line by line: none held, so reading costs a line's memory whatever the transcript
    grew to (81 MB are real). Without a raw stream (events appended directly: a test, a provider with none), its
    normalised file then its messages. Once read: its `session_id` (the first a line names), `turn_id` (the last), its
    usage `ledger`, and whether it read a raw stream (`raw`)."""

    def __init__(self, run_id: str, first: int = 0) -> None:
        self.run_id, self.first = run_id, first
        self.stored = _read_record(run_id)
        self.provider = PROVIDERS.get(self.stored.provider) if self.stored else None
        self.kept = KeptSession(self.stored)
        self.ledger = UsageLedger()
        self.session_id: str | None = None
        self.turn_id: str | None = None
        self.raw = False

    def __iter__(self) -> Iterator[AgentEvent]:
        # The messages before the queue: one written is queued under the same lock, so each read here is in `_handed` too.
        messages = read_messages(self.run_id)
        return WakeReply.marked(self.run_id, self._events(messages), _handed(self.run_id), self.first)

    def _events(self, messages: list[AgentEvent]) -> Iterator[AgentEvent]:
        lines = _raw_lines(self.run_id, self.first) if self.provider is not None else None
        if lines is None:
            yield from self._appended()
            yield from messages
            return
        self.raw = True
        # A message belongs before every parsed event from a later line; one with no anchor at the END (`_interleave`'s
        # order: by anchor, the file's order between equal ones).
        placed = [(at, event) for at, event in enumerate(messages) if event.raw_index is None or event.raw_index >= self.first]
        pending = deque(sorted(placed, key=lambda pair: (math.inf if pair[1].raw_index is None else pair[1].raw_index, pair[0])))
        total = self.first
        for index, line in enumerate(lines, start=self.first):
            total = index + 1
            try:
                said = self.provider.events(line, self.ledger, self.kept.item)
            except (KeyError, TypeError, ValueError):
                continue
            for event in said:
                self.session_id = self.kept.session = self.session_id or event.session_id
                self.turn_id = event.turn_id or self.turn_id
                while pending and pending[0][1].raw_index is not None and pending[0][1].raw_index <= index:
                    yield pending.popleft()[1]
                yield event.model_copy(update={"raw_index": index})
        yield from (event for _, event in sorted(pending, key=lambda pair: (total if pair[1].raw_index is None else pair[1].raw_index, pair[0])))

    def past(self) -> list[AgentEvent]:
        """Its events from raw line `first` on (`events_from`), read now: the messages with no anchor (`raw_index` None)
        are the ones this filter still drops, every other one before `first` was never read."""
        return [event for event in self if event.raw_index is not None and event.raw_index >= self.first]

    def _appended(self) -> Iterator[AgentEvent]:
        try:
            payload = _read_private(events_path(self.run_id))
        except OSError:
            return
        for line in ([] if payload is None else stream_lines(payload.decode())):
            try:
                yield AgentEvent.model_validate_json(line)
            except ValueError:
                continue


def read_events(run_id: str) -> list[AgentEvent]:
    """Every event of a run, normalised (`StreamReader`), and what its raw stream says of the run kept current on its
    record (its provider session and turn, its live thinking) and in its provider-agnostic mirror.

    A raw stream is AUTHORITATIVE when present: the child wrote it itself, so it cannot be out of date. The mirror is
    derived from it, and re-reading both would double-count."""
    reader = StreamReader(run_id)
    events = list(reader)
    if not reader.raw:
        return events
    stored = reader.stored
    if stored is not None:
        updates = {}
        if (session := _session_said(stored, reader.session_id)) and stored.provider_session_id != session:
            updates["provider_session_id"] = session
        if reader.turn_id and stored.provider_turn_id != reader.turn_id:
            updates["provider_turn_id"] = reader.turn_id
        # The process watching a run re-reads it whole (a computer's runner every 0.3 s), and may not be the one
        # holding `#run-mirror.lock`: its live thinking is published from here too.
        updates |= _thinking_update(stored, reader.ledger.thinking, urgent=bool(updates))
        if updates:
            _update_fields(run_id, updates)
    # The mirror is what the VS Code panel reads, so it must carry the WHOLE conversation.
    # Written without messages, the chat showed the agent talking to nobody.
    _mirror_normalised(run_id, events)
    return events


def events_from(run_id: str, first: int) -> list[AgentEvent]:
    """The events of a run from raw line `first` on — exactly those of `read_events` whose `raw_index` is at least
    `first`, messages included — in memory the size of that part alone: one attempt of a turn is settled from its own
    lines (`agent_queue`, a queued delivery's reply, `finish`), whatever the run's transcript grew to. Its usage figures
    are that part's own (the usage ledger starts at `first`); nothing is written (no record field, no mirror: the run's
    mirror process keeps those)."""
    return StreamReader(run_id, first).past()


class BlockClock:
    """When each text block was first seen: the instant of its first `partial` event. Every later `partial` of the block and
    the `text` event closing it take it (`settle`), so the block's row keeps its stamp from its first words to its last
    (the web keys a row by it)."""

    def __init__(self, events: Iterable[AgentEvent] = ()) -> None:
        self.first: dict[str, float] = {}
        for event in events:
            self.settle(event)

    def settle(self, event: AgentEvent) -> None:
        if event.kind == "partial" and event.at is not None:
            event.at = self.first.setdefault(event.provider_cursor, event.at)
        elif event.kind == "text" and event.provider_cursor in self.first:
            event.at = self.first[event.provider_cursor]


def _carry_observed_at(path: Path, events: list[AgentEvent]) -> None:
    """Stamp when each event was first seen, keeping the stamps already on record; an event that
    carries its own time (a message or a refused resume from the run's messages file) keeps it.

    The mirror is rebuilt wholesale from a re-parse on every pass, so stamping the clock of the
    moment would march every event's time forward and mean nothing. The stream is append-only, so
    an event keeps whatever time position ``i`` already carried and only genuinely new lines take
    the current clock. Carrying them forward is also what keeps the content comparison below
    stable — otherwise every pass would differ and a settled run would be rewritten forever. An event read
    from a raw line takes the stamp that line had (`raw_index`), whatever position it holds: a release that reads two events in a line
    where the one before read one moved no other line's time (a page names a line by it). So too
    when a usage reading was observed (`UsageWindow.observed_at`): its line says no time of its own, and
    each pass stamped the clock of the moment on it (2026-12-26: every read of a run holding one wrote
    its whole file again, and every copy of that file went up the person's line again).
    """
    seen: list[object] = []
    try:
        payload = _read_private(path)
        for line in ([] if payload is None else stream_lines(payload.decode(errors="replace"))):
            if line.strip():
                seen.append(json.loads(line))
    except OSError:
        seen = []
    except ValueError:
        pass  # a line still being appended (`StreamMirror`): the stamps before it hold
    now = time.time()
    clock = BlockClock()
    # A message sits at a raw line too (its anchor), under a time of its own: never the time of what that line says.
    own = {(event.raw_index, event.at) for event in events if event.at is not None}
    by_line: dict[int, list[dict]] = {}
    for line in seen:
        if isinstance(line, dict) and isinstance(at_line := line.get("raw_index"), int) and (at_line, line.get("at")) not in own:
            by_line.setdefault(at_line, []).append(line)
    nth: Counter[int] = Counter()
    for i, event in enumerate(events):
        before = line if i < len(seen) and isinstance(line := seen[i], dict) else {}
        if event.at is None and event.raw_index is not None and by_line:
            same = by_line.get(event.raw_index, [{}])
            before = same[min(nth[event.raw_index], len(same) - 1)]
            nth[event.raw_index] += 1
            if event.tool in WEB_TOOLS and not event.text and event.tool_input in str(before.get("tool_input")) \
                    and (before.get("kind"), before.get("tool_id")) == (event.kind, event.tool_id):
                # What it said of the web when its CLI's own file was there, since removed (`KeptSession`).
                event.tool_input, event.text, event.status = before["tool_input"], before.get("text") or "", before.get("status")
        if event.at is None:  # else its own time (a message, a refused resume, written with its moment): never when its line was first seen
            prior = before.get("at")
            event.at = prior if isinstance(prior, (int, float)) else now
        if event.windows:
            event.windows = _first_observed(event.windows, before.get("windows"))
        clock.settle(event)


#: An event line's usage readings, read back.
_WINDOWS: TypeAdapter[tuple[UsageWindow, ...]] = TypeAdapter(tuple[UsageWindow, ...])


def _first_observed(windows: tuple[UsageWindow, ...], written: object) -> tuple[UsageWindow, ...]:
    """`windows` under the times `written`, the same line's readings on record, says they were observed; as they are when it holds others."""
    try:
        before = _WINDOWS.validate_python(written)
    except ValidationError:
        return windows
    dated = tuple(window.model_copy(update={"observed_at": old.observed_at}) for window, old in zip(windows, before))
    return dated if len(windows) == len(before) and dated == before else windows


def _mirror_normalised(run_id: str, events: list[AgentEvent]) -> FileStamp | None:
    """Keep a provider-AGNOSTIC copy of the stream beside the raw one.

    The VS Code panel cannot parse a vendor dialect — teaching it every provider's JSON would
    duplicate the adapters in a second language. Translating once here means the panel reads one
    stable shape whatever produced it. Rewritten only when the CONTENT changed, so a settled run
    costs nothing to re-read — comparing the LENGTH alone was not enough, because a change to how
    events are ordered or rendered leaves the count identical, so the panel kept serving the old
    shape forever and the only symptom was the UI quietly disagreeing with the CLI. Returns the stamp
    of the mirror file holding exactly these events (None when it could not be read or written).
    """
    path = events_path(run_id)
    _carry_observed_at(path, events)
    payload = "".join(e.model_dump_json() + "\n" for e in events)
    try:
        existing = _read_private_stamped(path)
        if existing is not None and existing[0].decode(errors="replace") == payload:
            if any(source is not None and source.mtime_ns > existing[1].mtime_ns for source in stream_signature(run_id)):
                # Same events from newer sources (a raw line no parser keeps): marked current, never re-read on every look.
                os.utime(path)
                return FileStamp.at(path)
            return existing[1]
    except OSError:
        pass
    try:
        return _replace_private(path, payload.encode())
    except OSError:
        return None


class StreamMirror:
    """One live run's normalised mirror kept current from what its raw stream APPENDED since the last
    `refresh`: `read_events` in increments — the same line split, parser, usage ledger, interleaving and
    mirror bytes — for the one process keeping every live run current (`sole_holder("run-mirror")`).
    `read_events` re-parses and re-dumps the whole transcript on each call: 0.8 s on an 8.7 MB stream,
    paid on every append of every live run. The mirror is appended to only while it still holds what
    this object last wrote and the new events extend it; anything else rewrites it as `read_events`.

    A stream not read yet is read `PIECE` bytes at a time: taken whole, the logs of the runs at work (353 MB the longest, 2026-12-30)
    grew the server that mirrors them to 2 GB within half a minute of each of its starts."""

    PIECE: ClassVar[int] = 4 << 20

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self._reset()

    def _reset(self) -> None:
        self.offset = 0  # bytes of the raw stream read, up to its last newline
        self.lines = 0  # raw lines in those bytes
        self.ledger = UsageLedger()
        self.parsed: list[AgentEvent] = []
        self.written: list[AgentEvent] = []
        self.written_stamp: FileStamp | None = None
        self.gauge = ContextGauge()  # what its whole lines' events fold to (`StreamDigest.context`)
        self.session_id: str | None = None  # the first its whole lines name, and the last turn they do
        self.turn_id: str | None = None
        #: Where the last merge stands, for the next lines to be marked from there alone (`refresh`): the marking after `parsed`, and the
        #: messages (their file's stamp) and hand-overs it was made with. None: the next merge is made whole.
        self.reached: tuple[WakeReply, FileStamp | None, dict[str, int | None]] | None = None

    def _appended(self) -> tuple[bytes, bool] | None:
        """The raw bytes past `offset`, whole lines of about `PIECE` when more follow them (said second), else to the end; None when the
        stream is gone or shorter (rewritten: start over)."""
        try:
            descriptor = _open_private(raw_events_path(self.run_id), os.O_RDONLY, create=False)
        except OSError:
            return None
        with os.fdopen(descriptor, "rb") as stream:
            if os.fstat(stream.fileno()).st_size < self.offset:
                return None
            stream.seek(self.offset)
            data = stream.read(self.PIECE)
            if len(data) < self.PIECE:
                return data, False
            data += stream.readline()   # the line the piece ends in, whole
            return data, data.endswith(b"\n")

    def _keep(self, complete: bytes, provider, kept: "KeptSession") -> None:
        """Take in `complete`, the whole lines that follow `offset`."""
        text = complete.decode(errors="replace")
        fresh = self._parse(text, self.lines, provider, self.ledger, kept)
        for event in fresh:
            self.gauge = self.gauge.model_copy(update=event.gauge_onto(self.gauge))
        self.session_id = self.session_id or next((event.session_id for event in fresh if event.session_id), None)
        self.turn_id = next((event.turn_id for event in reversed(fresh) if event.turn_id), self.turn_id)
        self.parsed += fresh
        self.offset += len(complete)
        self.lines += len(stream_lines(text))

    def _parse(self, text: str, first: int, provider, ledger: UsageLedger, kept: "KeptSession") -> list[AgentEvent]:
        out = []
        for index, line in enumerate(stream_lines(text), start=first):
            try:
                said = provider.events(line, ledger, kept.item)
            except (KeyError, TypeError, ValueError):
                continue
            for event in said:
                kept.session = kept.session or event.session_id
                out.append(event.model_copy(update={"raw_index": index}))
        return out

    def refresh(self) -> None:
        reached, self.reached = self.reached, None   # put back once this look wrote what it read: one that raised is made up whole
        known = len(self.parsed)
        stored = _read_record(self.run_id)
        provider = PROVIDERS.get(stored.provider) if stored else None
        kept_session = KeptSession(stored)
        appended = self._appended() if provider is not None else None
        while appended is not None and appended[1]:
            self._keep(appended[0], provider, kept_session)
            appended = self._appended()
        data = None if appended is None else appended[0]
        if data is None or (self.offset == 0 and not data.strip()):
            self._reset()
            read_events(self.run_id)  # no raw stream (or a rewritten one): the whole read decides
            return
        # Whole lines only are kept; a newline byte never sits inside a UTF-8 sequence, so decoding up
        # to it splits exactly as decoding the whole file does.
        cut = data.rfind(b"\n") + 1
        self._keep(data[:cut], provider, kept_session)
        tail = data[cut:].decode(errors="replace")
        fresh = self.parsed[known:]
        # A last line still being written counts as `read_events` counts it, parsed on a copy of the ledger.
        begun = self._parse(tail, self.lines, provider, self.ledger.model_copy(deep=True), kept_session) if tail else []
        if stored is not None:
            session_id = _session_said(stored, self.session_id or next((event.session_id for event in begun if event.session_id), None))
            turn_id = next((event.turn_id for event in reversed(begun) if event.turn_id), self.turn_id)
            # Its gauge on the record as it fills, not only once a read derives it (a run list reads records alone).
            updates = {field: value for field, value in self.gauge.model_dump().items() if getattr(stored, field) != value}
            if session_id and stored.provider_session_id != session_id:
                updates["provider_session_id"] = session_id
            if turn_id and stored.provider_turn_id != turn_id:
                updates["provider_turn_id"] = turn_id
            updates |= _thinking_update(stored, self.ledger.thinking, urgent=bool(updates))
            if updates:
                _update_fields(self.run_id, updates)
        moved, handed = FileStamp.at(messages_path(self.run_id)), _handed(self.run_id)
        if reached is not None and not begun and reached[1:] == (moved, handed):
            # Nothing moved but the stream: what is written stands, and its new lines follow. Merged whole for each, a long conversation
            # had its whole history marked and compared again at every line it wrote (2026-12-31).
            follow = [given for event in fresh for given in reached[0].mark(event)]
            if not self._append(follow):
                self.written_stamp = _mirror_normalised(self.run_id, [*self.written, *follow])
            self.written += follow
            self.reached = reached
            return
        messages, wake = read_messages(self.run_id), WakeReply(self.run_id, handed)
        merged = [given for event in _interleave(self.parsed + begun, messages, self.lines + len(stream_lines(tail))) for given in wake.mark(event)]
        kept = self.written
        if len(merged) >= len(kept) and all(new is old or new.model_copy(update={"at": old.at}) == old for new, old in zip(merged, kept)) \
                and self._append(merged[len(kept):]):
            for event, old in zip(merged, kept):
                event.at = old.at  # a message re-read from its file carries the stamp already written
        else:
            self.written_stamp = _mirror_normalised(self.run_id, merged)
        self.written = merged
        # A message placed past the last line stands after it only until the next one is written.
        last = self.parsed[-1].raw_index if self.parsed and not begun else None
        if last is not None and all(message.raw_index is not None and message.raw_index <= last for message in messages):
            self.reached = wake, moved, handed

    def _append(self, fresh: list[AgentEvent]) -> bool:
        """Append `fresh` to the mirror when it is still the file this object last wrote — checked and
        written through ONE descriptor, so a rewrite by another reader in between is never appended to
        twice. False: the mirror is someone else's now, rebuild it whole."""
        if self.written_stamp is None:
            return False
        try:
            descriptor = _open_private(events_path(self.run_id), os.O_APPEND | os.O_WRONLY, create=False)
        except OSError:
            return False
        try:
            if FileStamp.at(descriptor) != self.written_stamp:
                return False
            if fresh:
                now = time.time()
                # The blocks seen so far are read only for a batch holding words of a block (the clock's first sight of each).
                clock = BlockClock(self.written) if any(event.provider_cursor for event in fresh) else BlockClock()
                for event in fresh:
                    if event.at is None:
                        event.at = now  # as `_carry_observed_at` stamps a line it has not seen
                    clock.settle(event)
                payload = "".join(event.model_dump_json() + "\n" for event in fresh).encode()
                if os.write(descriptor, payload) != len(payload):
                    raise OSError("short agent-registry append")
                os.fsync(descriptor)
            self.written_stamp = FileStamp.at(descriptor)
            return True
        finally:
            os.close(descriptor)


#: How long after a turn's ending is recorded its run still reads as coming back while its queue holds the message being
#: delivered: the reaper records the ending (`finish`) a moment before the dispatcher decides to try the turn again
#: (`agent_queue.settle`), and a read in between would show his message failed before its last try.
SETTLE_GAP_SECONDS = 30.0


def begin_resume_locked(run_id: str) -> AgentRun | None:
    """Run `run_id` reads at work (`starting`) from the moment this PC takes a message for it between turns until its
    turn starts (`begin_turn`) or its last try fails (`fail_turn_locked`), while the caller owns its lock: every reader
    of the record (the web through the PC's run list or its mirror, a reload included) sees it start at once, and
    through every try. Its previous ending (`exit_code`) stays: a resume that ends with no turn and no failure of its
    own reads that ending again (`_resuming`). Nothing for a run that is no agent process or whose turn runs now."""
    run = _read_record(run_id)
    if run is None or run.kind != "process" or run.process_running():
        return run
    return run if run.status == "starting" else _merge_record_locked(run_id, {
        "status": "starting", "finished_at": None, "woken_from": run.finished_at, "last_turn_end": run.last_turn_end or run.finished_at})


def note_hand_resume_locked(run: AgentRun) -> AgentRun | None:
    """A person's message reached `run`, while the caller owns its lock: when it had ended in a way that needed him (not done, not
    stopped or held by someone, not replaced: a cut, a failure) and he has not answered that ending yet, count his resume once
    (`AgentRun.hand_resumes`; a second message before its turn begins answers the same ending). Whether the run was cut by the runtime's
    own hand never matters: the runtime counts its resumes apart (`claim_resume`). The record as written, else None."""
    if (run.foreign or run.kind != "process" or run.finished_at is None or run.status == "done" or run.stopped_by is not None
            or run.held_at is not None or run.replaced_by is not None or run.taken_by is not None
            or (run.hand_resumed_at is not None and run.hand_resumed_at >= run.finished_at)):
        return None
    # His message is a turn of its own: a provider silent on it too is tried again for it, whatever the last one's tries.
    afresh = {"resumed_cuts": 0} if run.resumed_cut == "no_response" else {}
    return _merge_record_locked(run.run_id, {"hand_resumes": run.hand_resumes + 1, "hand_resumed_at": run.finished_at, **afresh})


def note_fell_back_locked(run_id: str, refused: FellBack) -> None:
    """The latest turn's model was refused by a limit and the turn is sent again (`FellBack`), while the caller owns the run
    lock: its first refused model stays the one the record names, a second refusal on the way adds nothing."""
    run = _read_record(run_id)
    if run is not None and run.fell_back_from is None:
        _merge_record_locked(run_id, {"fell_back_from": refused.model_dump(mode="json")})


def note_given(run_id: str, services: Iterable[str]) -> None:
    """A turn of run `run_id` was told it holds `services` (`AgentRun.given_services`): those not on its record yet are added."""
    with record_lock(run_id):
        run = _read_record(run_id)
        if run is not None and (held := tuple(dict.fromkeys((*run.given_services, *services)))) != run.given_services:
            _merge_record_locked(run_id, {"given_services": held})


def clear_fell_back_locked(run_id: str) -> None:
    """A new message reaches the run, while the caller owns its lock: the last turn's fall-back is that turn's, no longer this one's."""
    run = _read_record(run_id)
    if run is not None and run.fell_back_from is not None:
        _merge_record_locked(run_id, {"fell_back_from": None})


def end_resume_locked(run_id: str) -> AgentRun | None:
    """After a message's delivery ended with no turn of its own and no failure written on the run, while the caller owns
    its lock: a run still marked `starting` and no longer coming back reads how it stands again (`_derive`), at once
    rather than at the next listing or `settle_gone`."""
    run = _read_record(run_id)
    return _derive(run) if run is not None and run.status == "starting" and not _resuming(run) else run


def _resuming(run: AgentRun, *, now: float | None = None) -> bool:
    """`run` is coming back for a message this PC holds (`agent_queue.resuming`): marked so (`begin_resume_locked`), its
    turn's process gone before its reaper recorded the ending (`running`: read from its stream, the try's own error
    read as the run failed), or ended within `SETTLE_GAP_SECONDS`, its message still in flight. Reads its queue only
    for those few runs."""
    if run.kind != "process":
        return False
    ended_now = run.status in TERMINAL_STATUSES and run.finished_at is not None and (time.time() if now is None else now) - run.finished_at < SETTLE_GAP_SECONDS
    if (run.status not in ("starting", "running") and not ended_now) or run.process_running():
        return False
    return _in_flight(run)


def _in_flight(run: AgentRun) -> bool:
    """A message to `run` is still being delivered by a live dispatcher of this PC (`agent_queue.resuming`)."""
    from galaius.agents import agent_queue
    return run.kind == "process" and agent_queue.resuming(run.run_id)


def _status_for(run: AgentRun, *, depth: int = 0) -> RunStatus:
    """The one thing a file cannot assert about itself: whether it is still running.

    Every surface that reports a run answers from here (`list_runs`, `trees`, `running_runs`, the
    CLI, the editor panel, and any mirror of these records). A pid alone is not enough: a
    pid the system has since handed to another process is a DEAD run (`process_running`), and a
    child the provider ran inside a session has no pid of its own — it lives exactly as long as
    the session that hosts it. A run this PC is bringing back for a message reads `starting` (`_resuming`)."""
    if _resuming(run):
        return "starting"
    if run.kind == "provider_child":
        if run.status in TERMINAL_STATUSES or depth > 4:
            return run.status
        # Its parent holds the process. A session killed mid-delegation leaves its children
        # marked "running" for good — one of the rows the owner saw stuck as still working.
        host = _read_record(run.parent_run_id or run.root_run_id or "") if (run.parent_run_id or run.root_run_id) else None
        if host is None:
            return run.status
        return run.status if _status_for(host, depth=depth + 1) in PLACE_RULES.at_work else "interrupted"
    if run.kind == "conversation":
        # A conversation resting between turns (`waiting`) holds its process like one at work: with the process gone nothing
        # reads its next message but a resume, so it is cut off like any run (2026-11-21: 12 finished probe runs read `waiting`
        # for good, each counted live by the close gates and `agents list`).
        if run.status in TERMINAL_STATUSES or run.process_running():
            return run.status
        return "interrupted"
    if run.exit_code is not None:
        return ("stopped" if run.exit_code == -signal.SIGTERM
                else "done" if run.exit_code == 0 else "failed")
    if run.status in TERMINAL_STATUSES and run.pid_started is None:
        # Ended, and no start time to tell its process from a later one given the same pid: the pid
        # alone revived ended runs for weeks, each holding an agent place on this PC (2026-10-15).
        return run.status
    if run.process_running():
        return "running"
    # It never recorded an ending and its process is gone — cut off mid-work, as far as the pid
    # can tell. `_derive` then asks the run's OWN stream whether it actually finished first.
    return "interrupted"


def vendor_said_at(run: AgentRun) -> float | None:
    """When the run's vendor last wrote: its raw stream's last write, never a copy derived from it
    later (a reader change rewrites those); its end time when it kept no raw stream."""
    try:
        return _private_mtime(raw_events_path(run.run_id))
    except OSError:
        return run.finished_at


#: How much of a raw stream's end is read for the lines its CLI wrote on its own (`agent_wrote_at`): one such line is under
#: 0.5 kB, so a call that has run for half an hour still fits.
_WROTE_TAIL = 32 * 1024


def agent_wrote_at(run: AgentRun) -> float | None:
    """When the run's AGENT last wrote: `vendor_said_at`, unless its stream ends on lines its CLI wrote on its own to say a
    tool call still runs (`AgentProvider.call_began`): then the start of the newest of those calls, the agent having written
    nothing since. What a place is held on (`SpawnLine`): 2026-12-22 the agent CLI wrote such a line every 30 s, each read as
    the agent writing, so a run waiting on its agents or on a deploy stopped standing aside after 30 s and a run sleeping never
    rested: of 239 h of turns that day, 85 h (64.7 h in waits, 20.4 h in sleeps) held a place for nothing, 12 runs in line."""
    said = vendor_said_at(run)
    provider = PROVIDERS.get(run.provider)
    if said is None or provider is None or (stream := _raw_stream(run.run_id)) is None:
        return said
    with stream:
        try:
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - _WROTE_TAIL))
            lines = stream.read().splitlines()[1 if size > _WROTE_TAIL else 0:]   # the first of a cut tail: a line's end
        except OSError:
            return said
    began: list[float] = []
    for line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            break
        if not isinstance(record, dict) or (at := provider.call_began(record)) is None:
            break
        began.append(at)
    return min(said, max(began)) if began else said


def _digest(run: AgentRun, *, any_release: bool = False) -> StreamDigest:
    """Its stream's digest: the one on its record while the stream is unchanged, else read afresh. `any_release`: one that another
    release's code read from this very stream stands too."""
    # Stat before reading: a line appended meanwhile leaves the digest older than the stream,
    # so the next listing re-reads it rather than trusting a digest that never saw that line.
    source, digest = _stream_source(run.run_id), run.stream_digest
    if digest is not None and (digest.source == source or any_release and digest.source.partition("|")[2] == source.partition("|")[2]):
        return digest
    return StreamDigest.of(source, StreamReader(run.run_id), viewer=run.run_id)


def _over(run: AgentRun) -> bool:
    """Whether `run`, as recorded, is done, or ended too long ago to come back by itself: nothing another release's code would read in its
    stream is acted on, so a listing never reads it again for that. 2026-12-25: a release changed that code, and the next `agents spawn`
    read the 10 GB of 2,135 ended runs under the line's lock, over two minutes, and wrote every record."""
    return run.status == "done" or (run.status in TERMINAL_STATUSES and run.finished_at is not None
                                    and time.time() - run.finished_at > CUT_RESUME_WINDOW and awake_since(run.finished_at) > CUT_RESUME_WINDOW)


#: What `_derive` writes back on a run's record.
HEALED = frozenset({"project", "status", "finished_at", "cost_usd", "usage", *CONTEXT_FIELDS, "last", "unit", "interruption", "stream_digest"})


def _derive(run: AgentRun, *, listed: bool = False) -> AgentRun:
    if isinstance(run, KeptRun):
        run = run.whole()
    original = run.model_dump(mode="json")
    if not run.project and run.cwd:
        run.project = project_for(run.cwd)
    """Re-check liveness, and SELF-HEAL the record from the child's own stream.

    The panel reads these records directly and cannot parse a vendor dialect, so cost and the
    activity line have to be ON the record. Recomputing them here from the raw stream means a run
    whose supervising process died still reports what it actually did, instead of looking healthy
    and empty."""
    over = listed and _over(run)   # as recorded: its status is asked again below, always before its stream is read
    run.status = _status_for(run)
    digest = _digest(run, any_release=over)
    # The child's OWN stream is the authority on how it ended. If its last event about its own
    # work is an ending, the run finished — even if nothing was watching to record an exit code.
    # Without this, a run whose supervisor died reports "interrupted" while its transcript
    # plainly says it completed.
    ending = digest.ending if run.exit_code is None and run.status != "starting" else None  # its previous turn's ending is no longer how it stands
    if ending is None and run.status == "interrupted" and digest.answered is not None and (
            run.taken_by is not None or digest.answered >= (run.turn_from or 0) and _answer_stands(run, digest.answered)):
        ending = "done"   # it had answered; what came after is a note, or its successor's to take: nothing of its work was cut
    if ending is not None:
        run.status = (
            # A conversation whose turn ended rests `waiting` only while its process lives; once gone it is `done`, never revived.
            "waiting" if run.kind == "conversation" and ending == "done" and run.process_running()
            else "done" if ending == "done"
            # A try that ended on an error while its message is still in flight is that try's, not the run's: this PC
            # may try again (`agent_queue.settle`), and the CLI writes that line before it exits.
            else "starting" if run.status in ("starting", "running") and _in_flight(run)
            else "failed"
        )
    # A process that dies never calls finish(), so an ended run routinely has no end TIME — and a
    # timeline cannot draw an interval without one. The last byte the child wrote is an OBSERVED
    # end: not when it died, but the last moment we know it was alive, which is honest and
    # drawable. Only ever stamped for a run that is no longer running.
    # Cut off with nothing on record saying how: ask the system once, and keep its answer on the record.
    # Only on the transition: a run settled before this existed stays without one (no journal read per old record).
    if (run.status == "interrupted" and run.interruption is None and run.pid
            and original.get("status") in ("starting", "running")):
        raw = raw_events_path(run.run_id)
        run.interruption = Interruption.observe(run.unit, now=time.time(), since=raw.stat().st_mtime if raw.exists() else 0.0)
        end_run_scope(run.unit, run.run_id)
    # A cause and hour describe the one status they were written for. A run in any other state now
    # — its own stream said how it ended, or it started another turn — must not keep them: read as
    # the current ending, they dated it to the day of that earlier cut.
    if run.status != "interrupted":
        run.interruption = None
    # A run whose own scope is not on record yet (launched moments before `systemd-run` moved it) learns it while it runs.
    if run.status == "running" and run.unit is None and run.pid:
        run.unit = _run_unit(run.pid, run.run_id)
    if run.status == "starting":
        run.finished_at = None   # coming back: no end yet, as `begin_resume_locked` writes it
    elif run.finished_at is None and run.status != "running":
        # Whichever of its two streams was written last: a run whose ending is known only from the
        # normalised copy (or that never wrote a raw byte) still has to carry WHEN it stopped, or
        # every surface listing it draws its length as "—".
        stamps = []
        for path in (raw_events_path(run.run_id), events_path(run.run_id)):
            try:
                stamp = _private_mtime(path)
            except OSError:
                continue
            if stamp is not None:
                stamps.append(stamp)
        if stamps:
            run.finished_at = max(stamps)
    if digest.events:
        # Tokens beside cost: cost alone hides how much CONTEXT a run consumed, and two models at
        # the same price consume very differently.
        run.usage = digest.usage
        for field, used in digest.context.model_dump().items():
            setattr(run, field, used)
        run.cost_usd, run.last = digest.cost_usd, digest.last if digest.last is not None else run.last
        run.compacted_to = digest.compacted_to
    run.stream_digest = digest
    # Persist whatever we healed — status included. The panel reads these files directly and does
    # its own (downgrade-only) liveness check, so a status left stale on disk reappears there as
    # "interrupted" no matter what Python worked out in memory.
    healed = run.model_dump(mode="json", include=HEALED)
    updates = {field: value for field, value in healed.items() if value != original.get(field)}
    current = None
    if updates:
        # Taken only if free now: a reader never waits for a writer. 2026-11-16 a spawn under the line's lock healed
        # every record here while a queue server held one record's lock waiting for that line: both waited ~30 min.
        # Its holder is writing that record; the next read heals what is still stale.
        try:
            with lock_patience(0):
                current = _update_fields(
                    run.run_id, updates,
                    expected={
                        field: original.get(field)
                        for field in ("pid", "exit_code", "status", "lifecycle_token")
                    },
                )
        except RecordBusy:
            current = None
        if current is not None:
            run = current
            # The OTHER half of the late-refusal gap: a run `agents spawn` detached (its own
            # `_reap` task died with the spawning CLI process) never reaches `finish()` at all —
            # exit_code stays None forever, and this self-heal is the only place its ending is
            # EVER noticed. Guarded by `_update_fields`'s compare-and-swap succeeding on a genuine
            # first transition into "failed" (`original` is the PRE-heal snapshot), so a later,
            # repeated `list_runs()` read of an already-healed run never re-extends the cooldown.
            # Heard when the vendor wrote it — the raw stream's last write — not when this read noticed:
            # a reader change re-derives every record, and a day-old refusal timed now benches a serving
            # model for an hour (2026-10-10).
            if (ending == "error" and digest.ending_text
                    and original.get("status") != "failed" and run.status == "failed"):
                _remember_vendor_refusal(run, digest.ending_text, cut=digest.cut, now=vendor_said_at(run))
            # The other way round: a run nobody reaped (`agents spawn` detaches) that ended on its
            # model's answer proves the model serves — as `finish` says for a reaped one — but only
            # against what was heard before that answer.
            elif (ending == "done" and original.get("status") not in ("done", "waiting")
                    and (run.usage.output or 0) > 0 and (answered := vendor_said_at(run)) is not None):
                quota.served(run.provider, run.model, subscription=run.subscription_id, at=answered)
    return run


#: What an interrupted agent is told when it is picked up again. One sentence, one place: every
#: caller that offers a "resume" — the CLI, a panel, a web surface — sends THIS.
RESUME_BRIEF = (
    "Resumed after your run was cut (subscription switch, usage limit or kill). Check git status "
    "and your last committed slice, then continue your task where it stopped; commit by pathspec, "
    "diff against HEAD first."
)
#: What a run reads in place of `RESUME_BRIEF` when its provider never answered its last turn (`no_response`): that turn did nothing, so
#: there is no work to go on with, only what it was asked, given whole after this line (`agent_queue.unanswered_locked`).
NO_RESPONSE_BRIEF = (
    "Your previous turn got no response from the model: it did nothing, and what it was asked has no answer yet. "
    "Answer it now, once, as if it had just been sent."
)
#: What this computer sends a run by itself, however its message entry names its sender: never a person's words.
SYSTEM_BRIEFS = (RESUME_BRIEF, NO_RESPONSE_BRIEF)
#: What a run resumed by itself after a cut reads after `RESUME_BRIEF` when agents it launched were cut with it and
#: are back or will be by themselves (`MachineAgents.resume_paused`).
AGENTS_RESUMED = "Your agents cut with you resume by themselves: {runs}. Their reports come back to you; never relaunch them."


def interrupted_runs(*, within_hours: float = 24.0) -> list[AgentRun]:
    """Runs cut off mid-work recently enough to be worth picking up, newest first.

    "Cut off" is the ONE status rule's own word (`_status_for`): the process is gone and neither an
    exit code nor the run's own stream ever said how it ended. `within_hours` is measured from when
    it stopped, so yesterday's reboot casualties are offered and last month's are not."""
    now = time.time()
    found = [run for run in list_runs() if run.status == "interrupted" and not run.foreign]
    recent = [run for run in found if now - (run.finished_at or run.started_at) <= within_hours * 3600]
    return sorted(recent, key=lambda run: run.finished_at or run.started_at, reverse=True)


def reconcile(run: AgentRun) -> AgentRun:
    """Settle ONE run's record against the process and its own stream, and write what changed.

    The public name of the derivation every listing does, for the callers that watch a single run:
    the mirror loop when a process leaves the live set, and anything asked "is this row still
    true?". Idempotent — a settled record re-reconciles to itself and writes nothing."""
    return _derive(run)


def _discover_foreign() -> list[dict]:
    """Sessions the providers can see that we did not spawn."""
    found: list[dict] = []
    for provider in PROVIDERS.values():
        try:
            found.extend(provider.discover())
        except (OSError, ValueError):  # one unavailable provider must not break listing
            continue
    return found


def foreign_runs() -> list[AgentRun]:
    """The sessions a provider can see that galaius did not start (`_discover_foreign`), none of them derived: looking one
    up never re-reads every stored run (`list_runs`)."""
    return [found for raw in _discover_foreign() if (found := AgentRun.from_foreign(raw)) is not None]


def list_runs(*, include_foreign: bool = False, session_id: str | None = None) -> list[AgentRun]:
    """Low-level lifecycle/history inventory; interactive lists use ``session_runs``.

    Every known run, newest last. With ``include_foreign``, also the sessions a provider can
    see that galaius did not start — deduped against our own by id, since we deliberately reuse
    the vendor's session id as our run id."""
    if session_id is not None:
        _safe_run_id(session_id)
    d = agents_dir()
    runs: list[AgentRun] = []
    known: set[str] = set()
    if d.exists():
        with pinned_registry():
            for run in _stored_records():
                if run.run_id in known or (session_id is not None and run.session_id != session_id):
                    continue  # an aliased record must not hide every other run
                known.add(run.run_id)
                runs.append(run)
            runs = [_derived(run) for run in runs]
        with _LISTING_LOCK:
            _LISTING.keep()

    if include_foreign and session_id is None:
        known = {r.run_id for r in runs}
        for found in foreign_runs():
            if found.run_id in known:
                continue
            known.add(found.run_id)
            runs.append(found)
    return sorted(runs, key=lambda r: r.started_at)


def running_runs() -> list[AgentRun]:
    """Stored runs whose process is alive, decided from the record and its pid alone.

    `list_runs` derives every run from its transcript; a caller polling for live work must not
    pay for the whole history on each tick."""
    running = []
    for run in _stored_records(may_run=True):
        if _status_for(run) == "running":
            running.append(run)
        elif run.kind == "process" and run.process_gone():
            _LISTING.rule_out(run)
    return running


def _may_run(run: AgentRun) -> bool:
    """Whether `_status_for` can read `run` « running » at all, decided from its record alone: nearly every record of a
    long history cannot, and is never probed."""
    ended = run.status in TERMINAL_STATUSES
    if run.kind in ("provider_child", "conversation"):
        return not ended
    return run.exit_code is None and not (ended and run.pid_started is None)


def settle_gone() -> list[AgentRun]:
    """Settle every record that still claims a process which is gone (or whose pid now belongs to another
    program, or is a zombie nobody collected): `_derive` writes `done` / `failed` when its own stream
    said so, else `interrupted` with the system's cause (`Interruption`). The machine daemon runs it every
    minute, so a run killed while nothing watched it (out of memory, `kill -9`, a crash) never reads
    « running » for long. Reads only records that moved, like `running_runs`. Returns the runs it changed."""
    settled = []
    for run in _stored_records():
        if run.status not in ("starting", "running") and not (run.kind == "conversation" and run.status == "waiting"):
            continue
        if _status_for(run) == run.status:
            if run.unit is None and run.pid and (unit := _run_unit(run.pid, run.run_id)) is not None:
                # Its own scope, not on record yet: learn it while the process is still there.
                _update_fields(run.run_id, {"unit": unit}, expected={"pid": run.pid})
            continue
        healed = _derive(run.model_copy())  # `_derive` heals in place: the cached record stays as read
        if healed.status != run.status:
            settled.append(healed)
    return settled


#: How soon after an automatic resume the same cut means it did not come back (`cut_resume`'s loop guard): the run is
#: then left to a person; a usage refusal heard this soon after its resume means the window did not reopen.
RESUME_GRACE = 300.0
#: How long after its end a run cut with its process or by a back-off (`WINDOWED_CUTS`) still comes back by itself, counted while
#: this computer was on (`awake_since`): one switched off or asleep for a day, or two weeks, finds what was at work when it
#: stopped (owner 2027-01-01: 13 runs stayed stopped after 29 h off). A record older than that is abandoned work: resuming it re-runs a stale brief against a repository
#: that moved on (2026-11-24: 37 old runs woke at once). Left to a person: « Continuer » still resumes it. A lost login and a
#: usage limit already due are bound by it too (`cut_resume`).
CUT_RESUME_WINDOW = 24 * 3600.0
#: The cuts that resume the moment they are seen, with nothing external to wait for (a limit's reset, a sign-in): the ones the
#: window above bounds, with the cuts that wait only minutes (an overloaded API, a lost network: a runner looking days late
#: would find them already due).
WINDOWED_CUTS: frozenset[CutCause] = frozenset({"process_gone", "killed", "overloaded", "network_lost", "model_refused", "no_response"})
#: How many times in a row a run cut by the same cause (its usage limit apart: each reset is a new window) is resumed by
#: itself before it is left to a person (`cut_resume`): a cut that comes back later than `RESUME_GRACE` each time (an
#: OOM at the same peak, a time limit) never loops paid turns.
AUTO_RESUMES_PER_CUT = 2
#: How long after its end each automatic resume of a run cut by a network failure, or by a provider that never answered,
#: waits (`network_resume_at`), one step further per resume already made for that cause: a DNS or connect failure of seconds is waited out and costs one turn, one that
#: outlasts the whole backoff is no blip and the run is left to a person. Its length bounds the retries.
NETWORK_RESUME_BACKOFF: tuple[float, ...] = (5.0, 20.0, 60.0, 180.0)
#: The cuts that time their own automatic resume and count their own retries (`limit_resume_at`, `network_resume_at`):
#: the shared loop guards (`RESUME_GRACE`, `AUTO_RESUMES_PER_CUT`) would read their backoff as a resume that did not
#: come back, since each is EXPECTED to be heard again within it while the cause lasts.
SELF_TIMED_CUTS: frozenset[CutCause] = frozenset({"usage_limit", "network_lost", "overloaded", "no_response"})
#: The cuts of the link to a provider: retried after `NETWORK_RESUME_BACKOFF`, on the same login and model, once its name resolves.
LINK_CUTS: frozenset[CutCause] = frozenset({"network_lost", "no_response"})
#: Exit codes of a signal sent from outside the program (SIGHUP, SIGKILL, SIGTERM; `-N` as the launcher records them,
#: `128 + N` through a shell): a kill. Any other (SIGABRT, SIGSEGV…) is the program's own crash, never resumed by itself.
_KILLED_EXITS = frozenset(code for sig in platform_signals("SIGHUP", "SIGKILL", "SIGTERM") for code in (-sig, 128 + sig))
#: Who an automatic resume is from, on its queue item and message event (`from_run`): never the person.
LIMIT_RESUME_SENDER = "limit-resume"
#: Who the resume of a run its lost login stopped is from, once that login is signed in again.
LOGIN_RESUME_SENDER = "login-resume"
#: Who the resume of a run whose process was cut is from (gone, the PC restarted, killed by the system or a signal
#: nobody it answers to sent).
CUT_RESUME_SENDER = "cut-resume"
#: Who the line saying a resumed run's missing folder was put back is from (`run_folder.FolderRestored.sentence`): never the person.
FOLDER_RESTORED_SENDER = "folder-restored"
#: Who tells a run that one it asked has been silent too long at work (`handback.SilenceWatch`).
SILENCE_SENDER = "silence-watch"
#: Who tells a run that a spawn it asked will not start, its place in line lost with its holder (`spawn_line.SpawnLine.report_lost`).
SPAWN_LOST_SENDER = "spawn-line"
#: Who tells a run that a message it sent expired unread (`handback.tell_undelivered`).
UNDELIVERED_SENDER = "message-expiry"
#: Who hands back the answer of a run placed on another PC for a run of this one (`galaius.machine.peer.overflow`).
ELSEWHERE_SENDER = "placed-elsewhere"
#: Who the line saying a turn went on on another login or program is from (`walk.handover_line`): never the person, never a turn.
HANDOVER_SENDER = "hand-over"
#: The conversation's own machinery as message senders (never a person, never a run), as a reader names each: only the
#: recipient's transcript holds their lines.
SYSTEM_SENDERS: dict[str, str] = PLACE_RULES.system_senders


def limit_resume_at(run: AgentRun, *, now: float | None = None) -> float | None:
    """When `run` can be resumed by itself: one `quota.RESET_SLACK` after the instant its provider
    said the usage window that refused its last turn reopens (the cooldown that refusal recorded ends
    then too), or as soon as its login answered again after that refusal, while that answer is under
    `RESUME_GRACE` old at `now` (`quota.lifted_after`: a vendor lifts a limit before the reset it named).
    None unless it is a launched process run that failed on that refusal within the last
    `quota.MAX_COOLDOWN`, the refusal named the instant, and no automatic resume answered it already:
    one made at or after that instant, or one that refusal was heard right after while naming about
    the instant it was made at (the window did not reopen). A refused early resume keeps the named one."""
    digest = run.stream_digest
    if (run.foreign or run.kind != "process" or run.status != "failed" or run.finished_at is None
            or digest is None or digest.ending != "error" or digest.cut is not RunCut.usage_limit):
        return None
    refusal = quota.Refusal.read(digest.ending_text, now=run.finished_at)
    step = walk.step_of(run) if refusal is not None else None
    fresh = run.relaunched_at is None and (run.resumed_at is None or run.resumed_at < run.finished_at)
    if fresh and refusal is not None and refusal.pool and step is None:
        return run.finished_at   # its table cannot be read now: the vendor said another model answers, and the vendor decides
    if step is not None and step.open and step.how(run) != "same" and fresh:
        # Another unit of its table (another login of his, a lower model, another program, `walk`) takes the turn at once, never a wait for
        # this one's reopening. One automatic try per refusal; refused there too, that unit is shut as well and the table's next reopening
        # (the named reset, the earliest `until`) alone resumes it. The unit it is on, open again, is the lift below, never this.
        return run.finished_at
    if run.relaunched_at is None and refusal is not None and refusal.pool and refusal.reopens_at is None and step is not None:
        # A pool that named no reset: the table's first reopening, never a stop.
        if step.shut is not None and step.shut.until is not None:
            return max(run.finished_at, step.shut.until)
        if fresh and step.open:   # the unit it is on, its bench over: due one bench after the cut (an at-once resume into it would loop)
            return run.finished_at + quota.Block.length(1)
    if refusal is None or refusal.reopens_at is None or refusal.reopens_at - run.finished_at > quota.MAX_COOLDOWN:
        return None
    reset = refusal.reopens_at + quota.RESET_SLACK
    if run.resumed_at is not None and (reset <= run.resumed_at or (
            run.finished_at - run.resumed_at <= RESUME_GRACE and reset <= run.resumed_at + RESUME_GRACE)):
        return None
    # One early try per limit: a resume refused right away means this model's own pool is shut though its login answers
    # (one pool can allow while another refuses), so the named reset alone resumes it, never every later answer.
    if run.resumed_at is not None and run.finished_at - run.resumed_at <= RESUME_GRACE:
        return reset
    lifted = quota.lifted_after(run.provider, run.finished_at, subscription=run.subscription_id)
    moment = time.time() if now is None else now
    return min(reset, lifted) if lifted is not None and moment <= lifted + RESUME_GRACE else reset


def network_resume_at(run: AgentRun, *, now: float | None = None) -> float | None:
    """When `run`, whose last turn its program ended saying it never reached its provider's API (`RunCut.network_lost`)
    or got no response from it (`no_response`), is resumed by itself: `NETWORK_RESUME_BACKOFF` after that end, one step further per
    automatic resume already made for that cut. None past the last step: the failure outlasted the whole backoff,
    so it is no passing blip and the run is left to a person. `now` is unread — the moment is its own end plus the
    backoff, never when a runner happens to look (one looking late resumes it at once, as it is already due)."""
    if run.finished_at is None:
        return None
    made = run.resumed_cuts if run.resumed_cut == cut_cause(run) else 0
    return None if made >= len(NETWORK_RESUME_BACKOFF) else run.finished_at + NETWORK_RESUME_BACKOFF[made]


def overload_resume_at(run: AgentRun, *, now: float | None = None) -> float | None:
    """When `run`, whose last turn its provider's API ended as overloaded (`RunCut.overloaded`), is resumed by itself: at once when
    another unit of its table can take the turn (`walk`: the overloaded model is a shut entry from its FIRST refusal, so the next row or
    his other login answers while the vendor recovers), else when the first unit of the table reopens, and never sooner than the vendor's
    own bench when the unit it is on reads open (`quota.OVERLOAD_BENCH`: a refusal nothing recorded never loops at once). Never None: a run
    cut by an overload comes back until the window of a stale cut (`CUT_RESUME_WINDOW`) passes, a person's hand is no part of it (run
    54a62ee1 stayed down after a 529: five fixed backoffs, then None, and a person's message was the only thing that resumed it)."""
    if run.finished_at is None:
        return None
    step = walk.step_of(run)
    if step is None:   # its table cannot be read now (the service is down): the vendor's own recovery time
        return run.finished_at + quota.OVERLOAD_BENCH
    if step.open:
        return run.finished_at if step.how(run) != "same" else run.finished_at + quota.OVERLOAD_BENCH
    return max(run.finished_at, step.shut.until if step.shut.until is not None else run.finished_at + quota.OVERLOAD_BENCH)


def cut_cause(run: AgentRun) -> CutCause | None:
    """What cut `run` from outside its work, None when nothing did: its program's word (`RunCut`: a lost login, a
    usage limit, its provider's API never reached), its provider silent on a turn that had done nothing (`no_response`), its process gone without a word of its own (`process_gone`: a
    crash, the memory killer, the PC restarted or switched off), or a signal nobody it answers to sent (`killed`: an external SIGTERM / SIGKILL, a time
    limit). Never a stop someone recorded (`stopped_by`, `held_at`), its own subscription cap, its own program error, a launch
    another run took over (`replaced_by`, `taken_by`), nor a run galaius did not launch here."""
    if (run.foreign or run.kind != "process" or run.finished_at is None or run.stopped_by is not None or run.held_at is not None
            or run.replaced_by is not None or run.taken_by is not None
            or (run.subscription is not None and run.subscription.capped is not None)):
        return None
    signalled = run.exit_code in _KILLED_EXITS
    if run.status == "interrupted":
        return "process_gone"
    if run.status == "stopped":
        return "killed" if signalled else None
    if run.status != "failed":
        return None
    if run.stream_digest is not None and run.stream_digest.ending == "error" and run.stream_digest.cut is not None:
        return run.stream_digest.cut.value
    # The vendor would not serve its model to this login (`quota.UNSUPPORTED`), heard past the launch's probe window: no fault of
    # the run, the next row of its table answers (2026-12-09: Codex took 32 s to say « The 'gpt-6.2-sol' model is not supported when
    # using Codex with a ChatGPT account. », the probe had let go at 4 s, and his conversation ended there).
    if run.stream_digest is not None and run.stream_digest.ending == "error" \
            and quota.classify(run.stream_digest.ending_text) == "model_capability_unsupported":
        return "model_refused"
    if no_response(run):
        return "no_response"
    return "killed" if signalled else None


def no_response(run: AgentRun) -> bool:
    """Whether `run`'s last turn failed because its provider never answered (`AgentProvider.gave_no_response`) before it produced
    anything (`StreamDigest.produced`): what it was asked is still to answer, and running it again repeats nothing. The same words
    after a tool call, reasoning or an answer are the turn's own failure."""
    digest, program = run.stream_digest, PROVIDERS.get(run.provider)
    return (digest is not None and digest.ending == "error" and not digest.produced
            and program is not None and program.gave_no_response(digest.ending_text))


#: How long after its first turn's limit refusal a run's brief is relaunched on another model (`relaunch_owed`): its
#: launcher is still there to use it. Later, it waits for its reset like any usage limit.
RELAUNCH_WINDOW = TAKEOVER_WINDOW
#: The cuts that, refusing a first turn before it did anything, relaunch its brief on the next ranked model (`relaunch_owed`):
#: its plan's limit, its model refused to its login.
RELAUNCHED_CUTS: frozenset[CutCause] = frozenset({"usage_limit", "model_refused"})


def relaunch_owed(run: AgentRun, *, now: float | None = None) -> bool:
    """Whether `run`'s brief starts again on the next ranked model now: its plan's limit refused its first turn
    (`cut_cause`) before it did anything (no line of its model, `model_spoke_in`; never resumed), at most
    `RELAUNCH_WINDOW` ago, and it was never relaunched. One that worked is the pause's: it resumes at the reset."""
    moment = time.time() if now is None else now
    return (cut_cause(run) in RELAUNCHED_CUTS and run.relaunched_at is None and run.resumed_at is None
            and run.finished_at is not None and moment - run.finished_at <= RELAUNCH_WINDOW and not model_spoke_in(run.run_id))


def relaunch_pending(run: AgentRun, *, now: float | None = None) -> bool:
    """Whether `run`'s brief is about to start again elsewhere: its relaunch is owed (`relaunch_owed`), or claimed and
    not started yet (no run took it, none refused), at most `RELAUNCH_WINDOW` ago (a runner killed after its claim never
    holds it for good). Meanwhile it is neither a report nor a failure (`handback`)."""
    moment = time.time() if now is None else now
    # Its last end before the claim: a run resumed by hand meanwhile is at work again, never pending.
    return relaunch_owed(run, now=moment) or (run.relaunched_at is not None and run.taken_by is None and not run.relaunch_refused
                                              and run.finished_at is not None and run.finished_at <= run.relaunched_at
                                              and moment - run.relaunched_at <= RELAUNCH_WINDOW)


def record_relaunch_refused(run_id: str, why: str) -> None:
    """Run `run_id`'s relaunch could not start (`relaunch_refused`, said on its report): it is left to its reset."""
    _update_fields(run_id, {"relaunch_refused": why[:500]})


class CutOwed(NamedTuple):
    """How a cut run comes back by itself (`cut_resume`)."""

    cause: CutCause
    resumes: CutResumes
    #: `itself`, `relaunch`: when (at once: its end); `sign_in`: None, once its login is signed in again.
    at: float | None


def in_line(run_id: str) -> bool:
    """Whether `run_id` is a spawn this PC's line still holds, waiting or being started (`spawn_line.Place`), read without its
    lock. Its walk records it under each candidate it tries (`run.run_agent`): one the vendor refused leaves a dead process on
    that record, which is no cut. 2026-12-21: each was « resumed » onto another program while its place still waited, and every
    refusal there put one more copy of the same work in line."""
    try:
        places = json.loads(shared_state_seen(PLACE_RULES.line.state) or b"[]")
    except ValueError:
        return False
    return any(isinstance(place, dict) and place.get("run_id") == run_id and place.get("spawn") is not None
               and place.get("state") in ("waiting", "starting") for place in (places if isinstance(places, list) else ()))


def cut_resume(run: AgentRun, *, now: float | None = None) -> CutOwed | None:
    """How `run` comes back by itself (`_cut_owed`); None while it is still in line (`in_line`): its place starts it."""
    owed = _cut_owed(run, now=now)
    return None if owed is not None and in_line(run.run_id) else owed


def _cut_owed(run: AgentRun, *, now: float | None = None) -> CutOwed | None:
    """How `run` comes back with no one's click (owner 2026-10-20: « Shouldn't things continue on their own ? »): every
    cut (`cut_cause`) that ended since this PC resumes cuts (`cut_resume_since`), once per cut, whatever time since —
    a process cut at once, a usage limit at its reset (`limit_resume_at`), a network failure after a bounded backoff
    (`network_resume_at`), a lost login once signed in again. None when nothing resumes it but a person: no cut,
    resumed for it already, a process or back-off cut (`WINDOWED_CUTS`), a lost login, or a usage limit whose resume fell due more than `CUT_RESUME_WINDOW` ago (a weekend longer than that resumes by his « Continuer »), or cut again by the same
    cause within `RESUME_GRACE` of its last automatic resume (it did not come back) — a cut that times its own resume (`SELF_TIMED_CUTS`) counts its own retries instead."""
    cause = cut_cause(run)
    if cause is None or run.finished_at is None:
        return None
    moment = time.time() if now is None else now
    aged = awake_since(run.finished_at, now=moment) > CUT_RESUME_WINDOW
    if (aged and cause in WINDOWED_CUTS) or run.finished_at < _cut_since():
        return None
    if relaunch_owed(run, now=now):
        return CutOwed(cause, "relaunch", run.finished_at)
    if run.resumed_at is not None and (run.resumed_at >= run.finished_at or (
            cause not in SELF_TIMED_CUTS and run.resumed_cut in (None, cause) and run.finished_at - run.resumed_at <= RESUME_GRACE
            and not _cut_with_pc(run, moment))):
        return None
    if cause not in SELF_TIMED_CUTS and run.resumed_cut == cause and run.resumed_cuts >= AUTO_RESUMES_PER_CUT:
        return None
    if cause == "login_lost":
        # A unit of its table that is not that login (his other login, a lower model of another program) takes the turn at once; with none
        # the run waits for a sign-in, and says so (`CutOwed.resumes`).
        if aged:
            return None
        return CutOwed(cause, "itself", run.finished_at) if walk.elsewhere(run) is not None else CutOwed(cause, "sign_in", None)
    if cause in SELF_TIMED_CUTS:
        at = {"usage_limit": limit_resume_at, "network_lost": network_resume_at, "no_response": network_resume_at, "overloaded": overload_resume_at}[cause](run, now=now)
        # A resume nobody took within `CUT_RESUME_WINDOW` of falling due is as stale as a process cut: the pool refusal or another
        # login open is due at the cut itself, a named reset at that instant (a reset a day away still resumes on time).
        return None if at is None or awake_since(at, now=moment) > CUT_RESUME_WINDOW else CutOwed(cause, "itself", at)
    return CutOwed(cause, "itself", run.finished_at)


def _cut_with_pc(run: AgentRun, moment: float) -> bool:
    """`run`'s process went away as this computer stopped (`Awake.left_between`: between its last word and the moment it was
    found gone): cut minutes after a resume, it is no resume that did not come back (`RESUME_GRACE`). A computer restarted and
    switched off again five minutes later would leave every run it had just resumed to a person. Its resumes in a row are
    still counted (`AUTO_RESUMES_PER_CUT`): a run that takes its computer down does not loop."""
    return run.finished_at is not None and awake().left_between(
        run.finished_at, max(run.finished_at, run.interruption.at) if run.interruption is not None else run.finished_at, moment)


def cut_resume_since(*, now: float | None = None) -> float:
    """From when this PC resumes cut runs by itself: the first start of a runner that does (`#cut-resume-since.state`,
    written once). A cut that ended before stays as it was: a runner taking this up never wakes a week of
    abandoned runs and their launchers at once."""
    with shared_state(_CUT_SINCE) as (raw, write, _keep):
        if raw is None:
            raw = repr(time.time() if now is None else now).encode()
            write(raw)
    _CUT_SINCE_READ[str(agents_dir())] = since = float(raw)
    return since


_CUT_SINCE = "cut-resume-since"
#: `cut_resume_since` as read, per agents folder: written once, never moved.
_CUT_SINCE_READ: dict[str, float] = {}


def _cut_since() -> float:
    """`cut_resume_since` as written; infinite before a runner wrote it: no runner here resumes a cut (a computer running
    agents from its terminal alone), so none is held as coming back and its launcher is woken with it (`handback`)."""
    if (known := _CUT_SINCE_READ.get(str(agents_dir()))) is not None:
        return known
    raw = _read_private(agents_dir() / f"#{_CUT_SINCE}.state")
    if raw is None:
        return math.inf
    _CUT_SINCE_READ[str(agents_dir())] = since = float(raw)
    return since


def schedule_resumes(*, now: float | None = None) -> list[tuple[AgentRun, CutOwed]]:
    """Write how each cut run comes back (`cut_resume`: `resumes`, `resume_at`) on its record, sub-runs included
    (owner 2026-10-19: « I'm having to click on the continue the 4 stopped agents manually »), and clear it where it
    no longer holds (resumed by hand, a new turn, stopped). Returns the owed runs as written, with how each comes
    back, deepest first (`deepest_first`)."""
    moment = time.time() if now is None else now
    owed: dict[str, tuple[AgentRun, CutOwed]] = {}
    for run in _stored_records():
        if run.finished_at is not None and awake_since(run.finished_at, now=moment) <= CUT_RESUME_WINDOW and cut_cause(run) in ("usage_limit", "overloaded", "login_lost"):
            from galaius.agents.limits import usage_asks   # noqa: PLC0415 — circular: usage_asks reads run records

            usage_asks.read_for_resume(run, refused=True)   # when it comes back is judged on every login it could move to, read
        cut = cut_resume(run, now=moment)
        wanted = (None, None) if cut is None else (cut.resumes, cut.at)
        if wanted == (run.resumes, run.resume_at):
            if cut is not None:
                owed[run.run_id] = run, cut
            continue
        with record_lock(run.run_id):
            stored = _read_record(run.run_id)
            # Re-read under the lock: a turn begun meanwhile is no longer cut.
            if stored is None or stored.status != run.status or stored.finished_at != run.finished_at:
                continue
            written = _merge_record_locked(run.run_id, {"resumes": wanted[0], "resume_at": wanted[1]})
        if written is not None and cut is not None:
            owed[run.run_id] = written, cut
    return [owed[run.run_id] for run in deepest_first([run for run, _ in owed.values()])]


def claim_resume(run_id: str, *, signed_in: bool = False, now: float | None = None) -> AgentRun | None:
    """Take run `run_id`'s automatic resume once, under its lock, when it is due: `itself` from its `resume_at` on,
    `sign_in` when its login is `signed_in` again, `relaunch` at once. Records `resumed_at` and the cut it answers
    (`resumed_cut`), or for a relaunch `relaunched_at`, and clears `resumes`, so no second runner (nor a restart) takes
    it again. The run as claimed, else None."""
    moment = time.time() if now is None else now

    def due(stored: AgentRun) -> bool:
        cut = cut_resume(stored, now=moment)
        return cut is not None and (signed_in if cut.resumes == "sign_in" else cut.at is not None and cut.at <= moment)
    with record_lock(run_id):
        stored = _read_record(run_id)
        if stored is None or not due(stored):
            return None
        if relaunch_owed(stored, now=moment):
            return _merge_record_locked(run_id, {"resumes": None, "resume_at": None, "relaunched_at": moment})
        cause = cut_cause(stored)
        return _merge_record_locked(run_id, {"resumes": None, "resume_at": None, "resumed_at": moment, "resumed_cut": cause,
                                             "resumed_cuts": stored.resumed_cuts + 1 if stored.resumed_cut == cause else 1})


#: How long a cut due at once (a process gone or killed: `cut_resume` at its end) may stay unclaimed, this computer on (`awake_since`),
#: before the runs it answers stop waiting on it (`self_resuming`): the runner claims one within a pass or two. 2026-12-04 / 12-05: b810a47f and 03173abd,
#: cut with their process, were never resumed, and their asker waited for them until a person redid the work 36 h later.
RESUME_OVERDUE = 600.0


def self_resuming(run: AgentRun, *, now: float | None = None) -> bool:
    """`run` was cut and comes back by itself (`cut_resume`), or its brief starts again elsewhere (`relaunch_pending`): its
    work has not ended, its launcher is not woken with its cut (`handback`); nor has one still in line (`in_line`). A cut due at once that no runner claimed within
    `RESUME_OVERDUE` holds nobody any more: its askers hear its cut, and a resume that still comes later reports as any turn.
    A cut that times its own resume (`SELF_TIMED_CUTS`: a usage limit's reset, a network back) or waits for a sign-in keeps
    its wait."""
    moment = time.time() if now is None else now
    cut = cut_resume(run, now=moment)
    if cut is None and _cut_owed(run, now=moment) is not None:   # still in line: its place starts it
        return True
    overdue = cut is not None and cut.cause not in SELF_TIMED_CUTS and cut.at is not None and awake_since(cut.at, now=moment) > RESUME_OVERDUE
    return (cut is not None and not overdue) or relaunch_pending(run, now=moment)


def recently_cut(*, now: float | None = None) -> list[AgentRun]:
    """The runs a cut ended (`cut_cause`) since this PC resumes cuts (`cut_resume_since`), coming back or not."""
    since = _cut_since()
    return [run for run in _stored_records() if run.finished_at is not None and run.finished_at >= since and cut_cause(run) is not None]


def deepest_first(runs: Sequence[AgentRun]) -> list[AgentRun]:
    """`runs`, each run below its launchers (`ancestors`): resumed in this order, an agent is at work again before
    the run that launched it reads where its agents stand."""
    by_id = {run.run_id: run for run in _stored_records()} if len(runs) > 1 else {}
    return sorted(runs, key=lambda run: -len(_ancestors_among(by_id, run.run_id)))


def _links(run: AgentRun) -> tuple[str, ...]:
    """The runs `run` hangs under in a tree: its parent, then a provider child's recorded root."""
    return tuple(filter(None, (run.parent_run_id, run.root_run_id)))


def _tree_of(records: Iterable[AgentRun], root_run_ids: frozenset[str]) -> dict[str, str]:
    """Each run of `records` under one of `root_run_ids` (parent links, or a provider child's recorded root),
    mapped to that root: walked down from the roots, each record read once (passing over every record again until
    none joined took ~100 ms for 99 trees in 4,900 records, at each heartbeat and each look of the web's run list)."""
    below: dict[str, list[str]] = {}
    for run in records:
        for link in _links(run):
            below.setdefault(link, []).append(run.run_id)
    tree_of, down = {run_id: run_id for run_id in root_run_ids}, list(root_run_ids)
    while down:
        above = down.pop()
        for run_id in below.get(above, ()):
            if run_id not in tree_of:
                tree_of[run_id] = tree_of[above]
                down.append(run_id)
    return tree_of


def stored_tree(root_run_id: str) -> list[AgentRun]:
    """`root_run_id` and every run it launched, as stored, newest first: never writes, so a caller holding a record
    lock may read it (`forest` re-derives a stale status, which takes the lock)."""
    with _listed() as listing:
        if listing is None:
            return []
        return [listing.records[name] for name, _run_id, _root in listing.tree_of(frozenset({root_run_id}))]


def forest(root_run_ids: frozenset[str]) -> dict[str, list[AgentRun]]:
    """Each of `root_run_ids` with every run it launched, at any depth (parent links, or a provider child's
    recorded root), newest first, status re-checked from the record and pid alone (never the stream): a poller
    judges again only the runs at work and those a file moved for (`_Listing.settled`), the rest as it last read them."""
    if not root_run_ids:
        return {}
    grouped: dict[str, list[AgentRun]] = {run_id: [] for run_id in root_run_ids}
    with _listed() as listing:
        if listing is None:
            return grouped
        looked, settled = listing.moves, listing.settled
        runs = [(run_id, root, settled.get(run_id) or listing.records[name], run_id in settled) for name, run_id, root in listing.tree_of(root_run_ids)]
    now, ended = time.time(), {}
    for run_id, root, run, kept in runs:   # outside the lock: reading one that ended unsaid may read its stream
        reads = run if kept else _current(run)
        if not kept and _ended_for_good(run, now=now):
            ended[run_id] = reads
        grouped[root].append(reads)
    with _LISTING_LOCK:
        if _LISTING.moves == looked:   # a file that moved since may be one of these: they are read again
            _LISTING.settled.update(ended)
    return grouped


def _ended_for_good(run: AgentRun, *, now: float) -> bool:
    """Whether `_current` reads `run` alike at every look until a file of its own moves: it ended on record, past the moment a message
    may still bring it back (`_resuming`), and no process can be found under its pid again."""
    if run.status not in TERMINAL_STATUSES:
        return False
    if run.kind == "process" and (run.finished_at is None or now - run.finished_at < SETTLE_GAP_SECONDS):
        return False
    return run.kind in ("provider_child", "conversation") or run.exit_code is not None or run.pid_started is None or not run.pid or run.process_gone()


def _derived(run: AgentRun) -> AgentRun:
    """`run`, as a listing holds it, re-derived (`_derive`, in place on a copy: what the listing holds stays as read). One that ended and that
    `_derive` once read as its record says is `run` itself, unread, while neither its record nor its stream moves: 8,120 runs were each
    read whole and derived again by every process that lists them all (2026-12-25)."""
    if not isinstance(run, KeptRun) or not (_ended_for_good(run, now=time.time()) or _status_for(run) in TERMINAL_STATUSES):
        return _derive(run.model_copy(), listed=True)
    source = hashlib.blake2b(_stream_source(run.run_id).encode(), digest_size=8).hexdigest()
    if run.stands is None or run.stands[0] != source:
        whole, derived = run.whole(), _derive(run, listed=True)
        beside = {name: value for name, value in derived if value != getattr(whole, name)}
        if beside.keys() & (HEALED | KeptRun.ON_DISK):
            return derived   # its record is written with it, or will be by the next look
        run.stood(source, beside)
        _LISTING.unwritten += 1
    return run.model_copy(update=run.stands[1]) if run.stands[1] else run


def _current(run: AgentRun) -> AgentRun:
    """`run` with its status re-checked as `forest` lists it."""
    status = _status_for(run)
    if status != "interrupted":
        return run.model_copy(update={"status": status})
    # A process gone with no ending recorded is healed from its own stream (it may have
    # finished while nothing watched it) — the only case that pays for reading the stream.
    # `_derive` compare-and-swaps against the STORED record, so it gets that record as read.
    return _derived(run)


def tree_run(run_id: str, root_run_ids: frozenset[str]) -> AgentRun | None:
    """`run_id` as `forest(root_run_ids)` lists it, None when it is in none of those trees — read along its own launch
    links (a few records), never every record: a web read of one run (each second while its conversation is open)
    rebuilt the whole forest, ~0.3 s for 1,500 runs (2026-11-02)."""
    run = _stat_cached_record(_record_path(run_id))
    if run is None:
        return None
    seen, up = set(), [run_id]
    while up:
        link = up.pop()
        if link in root_run_ids:
            return _current(run)
        if link in seen:
            continue
        seen.add(link)
        try:
            above = run if link == run_id else _stat_cached_record(_record_path(link))
        except ValueError:  # not a run id: no record
            continue
        if above is not None:
            up.extend(_links(above))
    return None


def with_successors(run_ids: frozenset[str]) -> frozenset[str]:
    """`run_ids` and each run that ever took over from one of them, one after the other (`AgentRun.takers`), while it is recorded
    under the same session: a hand-off to another conversation's run, or to another computer's, is not followed."""
    found = set(run_ids)
    waiting = list(run_ids)
    while waiting:
        run = _stat_cached_record(_record_path(waiting.pop()))
        if run is None or not run.session_id:
            continue
        for taker in run.takers:
            if taker not in found and (after := _stat_cached_record(_record_path(taker))) is not None and after.session_id == run.session_id:
                found.add(taker)
                waiting.append(taker)
    return frozenset(found)


def ancestors(run_id: str) -> list[str]:
    """`run_id` and every run above it, nearest first (`parent_run_id`, else `root_run_id`): its conversation is the
    last."""
    return _ancestors_among({run.run_id: run for run in _stored_records()}, run_id)


def _ancestors_among(by_id: Mapping[str, AgentRun], run_id: str) -> list[str]:
    chain = [run_id]
    while (run := by_id.get(chain[-1])) is not None and (up := run.parent_run_id or run.root_run_id) and up not in chain:
        chain.append(up)
    return chain


def conversation_of(run_id: str) -> str:
    """The run at the top of `run_id`'s launch tree: its conversation."""
    return ancestors(run_id)[-1]


def newest_first(trees: Mapping[str, Sequence[AgentRun]]) -> list[AgentRun]:
    """Every run of `trees` (`forest`: each root with what it launched), newest first."""
    return sorted((run for runs in trees.values() for run in runs), key=lambda run: run.started_at, reverse=True)


def trees(root_run_ids: frozenset[str]) -> list[AgentRun]:
    """The runs `root_run_ids` name and every run they launched (`forest`), newest first."""
    return newest_first(forest(root_run_ids))


def current_of(run_id: str) -> AgentRun | None:
    """One stored run with its status re-checked as `forest` lists it (`_current`); None for an id no record has. Reads that
    record alone: `agents list` names a conversation's runs from the run ledger and asks each here, never the whole history."""
    stored = _read_record(run_id)
    return None if stored is None else _current(stored)


def current_runs(keep: Callable[[AgentRun], bool]) -> list[AgentRun]:
    """The stored runs `keep` takes (asked of the record as stored), each status re-checked as `forest` lists it
    (`_current`), oldest first: never the whole history's streams re-read (`list_runs`, ~4 s at 5,000 records), for a
    check others wait behind (`SpawnLine`'s relation check, under the line's lock)."""
    return sorted((_current(run) for run in _stored_records() if keep(run)), key=lambda run: run.started_at)


def session_ids() -> frozenset[str]:
    """Every provider session galaius launched or continued: its runs' ids and the vendor session
    ids they recorded (one `stat()` per record, cached)."""
    return frozenset(value for run in _stored_records() for value in (run.run_id, run.provider_session_id) if value)


#: path -> (its stamp, record). A settled record never changes, so a poller re-reads only the files
#: written since its last tick.
_RECORD_CACHE: dict[str, tuple[FileStamp, AgentRun | None]] = {}


class KeptRun(AgentRun):
    """A stored run as a listing keeps it, to be read only: the fields a poller asks of every run, those at their default left out. What
    is long and asked of one run at a time (`ON_DISK`) stays on its record and is read there when asked, so any field answers as the
    record does. 2026-12-25: 8,120 runs held whole were 230 MB in every process that lists them (the tool server, each
    dispatcher, the machine service), a third of it their last answers, a fifth the set of field names each one carries."""

    __slots__ = ("left", "stands")
    ON_DISK: ClassVar[frozenset[str]] = frozenset({
        "task", "own_task", "beside", "stream_digest", "served_tools", "agent_ref", "candidates", "skipped", "definition_path", "prompt", "usage", "tools",
        "capabilities", "denied_tools", "fence", "settled_questions", "result", "result_next"})
    #: Said alike by many runs: one string for all.
    REPEATED: ClassVar[frozenset[str]] = frozenset({"provider", "name", "cwd", "project", "model", "requested_model", "requested_criterion", "agent",
                                                    "session_id", "parent_run_id", "root_run_id", "login", "last"})
    #: What each other field reads as when a run does not hold it; the ones made anew at each read apart.
    _DEFAULTS: ClassVar[dict[str, object]] = {name: field.default for name, field in AgentRun.model_fields.items() if field.default_factory is None}
    _MADE: ClassVar[dict[str, Callable[[], object]]] = {name: field.default_factory for name, field in AgentRun.model_fields.items() if field.default_factory is not None}

    @classmethod
    def of(cls, run: AgentRun) -> AgentRun:
        """`run` as kept; itself until it ended: a run at work is asked whole, and its record moves at every look."""
        if isinstance(run, cls) or run.status not in TERMINAL_STATUSES:
            return run
        held, left = {}, []
        for name, value in run.__dict__.items():
            if value == cls._default(name):
                continue
            if name in cls.ON_DISK and not (name == "stream_digest" and value.ending == "error"):   # what cut it is asked of every run (`cut_cause`)
                left.append(name)
            else:
                held[name] = sys.intern(value) if type(value) is str and name in cls.REPEATED else value
        return cls.holding(held, tuple(left))

    @classmethod
    def _default(cls, name: str) -> object:
        """What field `name` reads as when a run does not hold it."""
        return cls._DEFAULTS[name] if name in cls._DEFAULTS else cls._MADE[name]()

    @classmethod
    def holding(cls, held: dict[str, Any], left: tuple[str, ...], stands: tuple[str, dict[str, Any]] | None = None) -> Self:
        kept = cls.__new__(cls)
        for slot, value in (("__dict__", held), ("__pydantic_fields_set__", _NO_FIELDS), ("__pydantic_extra__", None), ("__pydantic_private__", None),
                            ("left", left), ("stands", stands)):
            object.__setattr__(kept, slot, value)
        return kept

    def stood(self, source: str, beside: dict[str, Any]) -> None:
        """`source`: the stream from which `_derive` reads this run as its record says, but for the fields `beside` (`_derived`)."""
        object.__setattr__(self, "stands", (source, beside))

    def __getattr__(self, name: str) -> object:
        if name not in self._DEFAULTS and name not in self._MADE:
            return super().__getattr__(name)
        if name in self.left:
            return self._default(name) if (stored := _whole_record(self.run_id)) is None else getattr(stored, name)
        return self._default(name)

    def __setattr__(self, name: str, value: object) -> None:
        raise TypeError(f"run {self.run_id}: a listed run is read only; change its record")

    def whole(self) -> AgentRun:
        """Every field, its long ones from its record as it is now (at their default once the record is gone)."""
        stored = _whole_record(self.run_id)
        held = {**{name: getattr(stored, name) for name in self.left if stored is not None}, **self.__dict__}
        # Every field given, as each default asked of `model_construct` reads its factory's signature: 3 ms a run (2026-12-31).
        return AgentRun.model_construct(_fields_set=set(held), **{**self._DEFAULTS, **{name: made() for name, made in self._MADE.items() if name not in held}, **held})

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> AgentRun:
        if deep or update is None or self.ON_DISK & update.keys():
            return self.whole().model_copy(update=update, deep=deep)
        return self.holding({**self.__dict__, **update}, self.left)

    def model_dump(self, **options: Any) -> dict[str, Any]:
        return self.whole().model_dump(**options)

    def model_dump_json(self, **options: Any) -> str:
        return self.whole().model_dump_json(**options)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, KeptRun) and self.run_id == other.run_id and self.left == other.left:   # what each left on disk is one record's
            mine, its = self.__dict__, other.__dict__
            return mine == its or all((mine[name] if name in mine else self._default(name)) == (its[name] if name in its else self._default(name))
                                      for name in mine.keys() | its.keys())
        return self is other or (isinstance(other, AgentRun) and self.whole() == (other.whole() if isinstance(other, KeptRun) else other))

    def __iter__(self) -> Iterator[tuple[str, Any]]:
        return iter(self.whole())

    def __repr__(self) -> str:
        return repr(self.whole())

    def __reduce__(self) -> tuple:
        return _itself, (self.whole(),)


def _itself(run: AgentRun) -> AgentRun:
    return run


#: Shared by every kept run, which sets none.
_NO_FIELDS: set[str] = set()


class KeptRuns:
    """The kept runs of a folder in one file beside its records, for the next process that lists them: read in a moment where the
    records take ten seconds and leave their garbage behind. Each is taken only for the very file it was read from (`FileStamp`)."""

    #: Added to the file's name with the shape of a record, so builds that read records otherwise never share one.
    VERSION = "3"
    #: A file is written again once this many runs were read or derived afresh.
    WORTH = 200

    @staticmethod
    @functools.cache
    def path(folder: Path) -> Path:
        shape = json.dumps([KeptRuns.VERSION, sorted(KeptRun.ON_DISK), AgentRun.model_json_schema()], sort_keys=True, default=str)
        return folder / f".kept-runs-{hashlib.sha256(shape.encode()).hexdigest()[:12]}.cache"

    @staticmethod
    @functools.cache
    def _adapter(name: str) -> TypeAdapter[Any]:
        return TypeAdapter(AgentRun.model_fields[name].annotation)

    @classmethod
    def read(cls, folder: Path) -> dict[str, tuple[FileStamp, AgentRun]]:
        """Each record's file name with what was kept of it; {}: none kept, or unreadable."""
        found: dict[str, tuple[FileStamp, AgentRun]] = {}
        try:
            for name, (stamp, plain, typed, left, stands) in json.loads(cls.path(folder).read_bytes()).items():
                for field, value in typed.items():
                    plain[field] = cls._adapter(field).validate_python(value)
                for field in KeptRun.REPEATED & plain.keys():
                    plain[field] = sys.intern(plain[field])
                if f"{plain['run_id']}.json" == name:   # another's row would list one run twice and hide this one
                    found[name] = FileStamp(*stamp), KeptRun.holding(plain, tuple(left), stands)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}
        return found

    @classmethod
    def write(cls, folder: Path, kept: Mapping[str, tuple[FileStamp, AgentRun | None]]) -> None:
        """What a failed write loses is the next process's time."""
        rows = {}
        for name, (stamp, run) in kept.items():
            if isinstance(run, KeptRun):
                typed = {field: cls._adapter(field).dump_python(value, mode="json") for field, value in run.__dict__.items() if type(value) not in (str, int, float, bool)}
                rows[name] = stamp, {field: value for field, value in run.__dict__.items() if field not in typed}, typed, run.left, run.stands
        path = cls.path(folder)
        with suppress(OSError):
            PRIVATE_FILES.write_text(path, json.dumps(rows, separators=(",", ":")))
            for older in folder.glob(".kept-runs-*.cache"):   # of a build no longer used: a live one writes its own again
                if older != path and time.time() - older.stat().st_mtime > 7 * 86400:
                    older.unlink()


_WHOLE_RECORDS: StampedReads[AgentRun | None] = StampedReads(most=256)


def _whole_record(run_id: str) -> AgentRun | None:
    """`run_id`'s record, read only, the ones asked last kept while their file stands: a list shown again reads nothing."""
    try:
        record = _record_path(run_id)
    except ValueError:   # not a run id: no record
        return None
    return _WHOLE_RECORDS.get(record, (record,), lambda: _read_record(run_id))


#: A record cache nobody read for this long is dropped (`_trim_idle_record_cache`).
RECORD_CACHE_IDLE_SECONDS = 120.0
_cache_read_at = 0.0
_cache_trimmer: threading.Thread | None = None


def _trim_idle_record_cache() -> None:
    """Drop the cache of 5.4k records (118 MB, 23 KB each) once no listing read it for `RECORD_CACHE_IDLE_SECONDS`, and
    return the pages: a dispatcher or a spawn waiter listed the runs once and held it for its life (435 MB at rest,
    three of them, 2026-11-24 when the agents' memory group sat at its ceiling). A poller reading every tick keeps it
    hot; the first listing after the drop re-reads the files (2.6 s for 5.4k records). Ends once it has dropped it."""
    global _cache_trimmer
    while True:
        time.sleep(max(1.0, RECORD_CACHE_IDLE_SECONDS / 4))
        if time.monotonic() - _cache_read_at >= RECORD_CACHE_IDLE_SECONDS:
            with _LISTING_LOCK:
                _LISTING.forget()
                _RECORD_CACHE.clear()
            gc.collect()
            return_free_memory()
            _cache_trimmer = None
            return


def _stat_cached_record(path: Path | os.DirEntry) -> AgentRun | None:
    key = os.fspath(path)
    stamp = FileStamp.at(path)
    if stamp is None:
        _RECORD_CACHE.pop(key, None)
        return None
    hit = _RECORD_CACHE.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    run = _read_record(path.name.removesuffix(".json"))
    run = run if run is None else KeptRun.of(run)
    _RECORD_CACHE[key] = (stamp, run)
    return run


#: How long a kept listing takes the kernel's word on what changed (`_Listing`) before every record is looked at again: what a feed
#: cannot see (a write through a link kept elsewhere). A change it missed is said by the feed itself, and looked at at once.
RECORDS_RELIST_SECONDS = 300.0


class _Listing:
    """The registry's records as last listed, by file name: a poller's next listing looks only at the files the kernel
    names as changed (`FolderChanges`). Listing a folder of 38,000 files and checking 5,700 records took 0.1 to 0.2 s of CPU each
    time, several times every 5 s with nothing moving (2026-11-26). Watched from the second listing on, so a one-shot
    command takes no watch; where none can be had, every listing reads the folder.

    What the pollers ask of the whole history is kept beside it, each part judged again only for a record that moved: the ones that may
    be running (`may_run`), who hangs under whom (`tree_of`), what an ended run reads as (`settled`). 2026-12-23: 7,900 records, nearly all
    ended, were each judged again at every look, a tenth of a core."""

    def __init__(self) -> None:
        self.folder: Path | None = None
        self.changes: FolderChanges | None = None
        self.records: dict[str, AgentRun] = {}
        self.names: list[str] | None = None
        self.ordered: list[AgentRun] | None = None
        self.listed_at: float | None = None
        #: File name -> the record, for those `_may_run` takes but the ones ruled out since (`rule_out`).
        self.may_run: dict[str, AgentRun] = {}
        #: The trees last asked, by their roots (`tree_of`): each file name in them, its run and that run's root, newest first; emptied
        #: when a record comes, goes, hangs elsewhere or starts at another time.
        self.trees: dict[frozenset[str], list[tuple[str, str, str]]] = {}
        #: Run id -> how an ended run reads (`_current`), while no file of its own moves; `moves` counts the looks that found one moved.
        self.settled: dict[str, AgentRun] = {}
        self.moves = 0
        #: Runs read or derived afresh since the file of kept runs was last read or written (`keep`).
        self.unwritten = 0

    def forget(self) -> None:
        if self.changes is not None:
            self.changes.close()
        moves = self.moves
        self.__init__()
        self.moves = moves + 1

    def every(self) -> list[AgentRun]:
        """Every readable record as last looked at, by file name."""
        if self.ordered is None:
            if self.names is None:
                self.names = sorted(self.records)
            self.ordered = [self.records[name] for name in self.names]
        return list(self.ordered)

    def look(self, folder: Path) -> None:
        """Brings what is kept of `folder` up to now."""
        if folder != self.folder:
            self.forget()
            self.folder = folder
        changed = None
        if self.changes is not None and self.listed_at is not None and time.monotonic() - self.listed_at < RECORDS_RELIST_SECONDS:
            changed = self.changes.take()
        if changed is None:
            self._list(folder)
            return
        if changed:
            self.moves += 1
        for path in changed:
            if self.settled:
                self._moved(path.name)
            if self._holds_a_record(path.name):
                self._put(path.name, _stat_cached_record(path))

    def _list(self, folder: Path) -> None:
        if self.listed_at is not None and (self.changes is None or not self.changes.usable):
            self.changes = FolderChanges.watch((folder,))   # before the listing: a write during it is told next time
        elif self.changes is not None:
            self.changes.take()   # this listing covers what it held
        listed_at = time.monotonic()
        self.settled.clear()
        self.moves += 1
        with os.scandir(folder) as scan:
            files = [entry for entry in scan if self._holds_a_record(entry.name)]
        if self.listed_at is None:
            kept = KeptRuns.read(folder)
            for entry in files:
                if entry.name in kept:
                    _RECORD_CACHE.setdefault(entry.path, kept[entry.name])
        known = {key: stamped[0] for key, stamped in _RECORD_CACHE.items()}
        found = {entry.name: run for entry in files if (run := _stat_cached_record(entry)) is not None}
        self.unwritten += sum(known.get(key) != stamp for key, (stamp, _run) in _RECORD_CACHE.items())
        for name in self.records.keys() - found.keys():
            self._put(name, None)
        for name, run in found.items():
            self._put(name, run)
        first, self.listed_at = self.listed_at is None, listed_at
        self.keep()
        if first:
            return_free_memory()   # what reading them all left behind

    def keep(self) -> None:
        """What it holds written for the next process, once worth it (`KeptRuns`)."""
        if self.folder is not None and self.unwritten >= KeptRuns.WORTH:
            self.unwritten = 0
            KeptRuns.write(self.folder, {name: stamped for name in self.records if (stamped := _RECORD_CACHE.get(os.path.join(self.folder, name))) is not None})

    def _put(self, name: str, run: AgentRun | None) -> None:
        """The record `name` as it is now; None: gone."""
        before = self.records.get(name)
        if run is before:
            return
        if run is None:
            del self.records[name]
        else:
            self.records[name] = run
        if run is not None and _may_run(run):
            self.may_run[name] = run
        else:
            self.may_run.pop(name, None)
        if before is None or run is None:
            self.names = None
        if before is None or run is None or _links(before) != _links(run) or before.started_at != run.started_at:
            self.trees.clear()
        self.ordered = None

    def _moved(self, name: str) -> None:
        """A file of a run (`<run id>.<what>`) moved: how it reads is judged again. An id may hold a dot, so every start of the name is one."""
        while "." in name:
            name = name.rpartition(".")[0]
            self.settled.pop(name, None)

    def rule_out(self, run: AgentRun) -> None:
        """`run`, as read, runs no more whatever the next look finds, until its record moves (its process is gone for good)."""
        with _LISTING_LOCK:
            if self.may_run.get(name := f"{run.run_id}.json") is run:
                del self.may_run[name]

    def tree_of(self, root_run_ids: frozenset[str]) -> list[tuple[str, str, str]]:
        """Each record under one of `root_run_ids` (`_tree_of`) as last looked at: (its file name, its run, that run's root), newest first."""
        if (tree := self.trees.get(root_run_ids)) is None:
            if len(self.trees) >= TREES_KEPT:
                self.trees.clear()
            root_of, named = _tree_of(self.every(), root_run_ids), sorted(self.records.items())
            under = sorted(((name, run) for name, run in named if run.run_id in root_of), key=lambda one: one[1].started_at, reverse=True)
            tree = self.trees[root_run_ids] = [(name, run.run_id, root_of[run.run_id]) for name, run in under]
        return tree

    @staticmethod
    def _holds_a_record(name: str) -> bool:
        return name.endswith(".json") and not name.endswith(QUEUE_SUFFIX) and not name.startswith(".")


#: How many sets of roots a listing keeps the trees of (`_Listing.tree_of`): the web's own, and the few a look asks beside it.
TREES_KEPT = 8
_LISTING = _Listing()
#: `_LISTING` is one for the process; its listers (a runner's threads) take turns.
_LISTING_LOCK = threading.RLock()


def _trimmer_left_behind() -> None:
    """A fork holds no trimming thread: its first listing starts one again."""
    global _cache_trimmer
    _cache_trimmer = None
    _LISTING_LOCK.release()


if hasattr(os, "register_at_fork"):   # held across a fork, so none ever starts with the cache half trimmed
    os.register_at_fork(before=_LISTING_LOCK.acquire, after_in_parent=_LISTING_LOCK.release, after_in_child=_trimmer_left_behind)
    Detached.fork_safe.add("record-cache-trim")


@contextmanager
def _listed() -> Iterator[_Listing | None]:
    """The registry's listing, brought up to now, for the block to read under its lock; None: no registry folder. Each listing marks
    the cache read (`_trim_idle_record_cache`): one run's own record read every 100 ms by its dispatcher does not."""
    global _cache_read_at, _cache_trimmer
    _cache_read_at = time.monotonic()
    if _cache_trimmer is None:
        _cache_trimmer = threading.Thread(target=_trim_idle_record_cache, name="record-cache-trim", daemon=True)
        _cache_trimmer.start()
    folder = agents_dir()
    if not folder.is_dir():
        yield None
        return
    with _LISTING_LOCK, pinned_registry():   # the folder checked once, not once per record (~a quarter of a listing, 2026-11-16)
        _LISTING.look(folder)
        yield _LISTING
    _cache_read_at = time.monotonic()   # a cold listing takes seconds: idle counts from its end


def _stored_records(*, may_run: bool = False) -> list[AgentRun]:
    """Every readable run record, by file name, each re-read only when its file moved (`_Listing`); `may_run`: only those `_status_for`
    can read « running » (`_may_run`) and no look ruled out since."""
    with _listed() as listing:
        if listing is None:
            return []
        return [listing.may_run[name] for name in sorted(listing.may_run)] if may_run else listing.every()


def forget(run_id: str) -> bool:
    """Remove a finished run and everything it wrote. False if it is still running, or unknown.

    Nothing could remove a run before, so the panel grew forever — every agent ever spawned stayed
    listed, with its transcript and raw stream on disk. A live run is never forgotten: the record
    is the only handle on the process, so dropping it would leave an agent still working and
    invisible.
    """
    resolved = resolve_run_id(run_id)
    if resolved is None:
        return False
    run = _read_record(resolved)
    if run is None or _status_for(run) in ("starting", "running"):
        return False
    for path in (_record_path(resolved), events_path(resolved),
                 messages_path(resolved), raw_events_path(resolved), stderr_path(resolved),
                 agents_dir() / f"{_safe_run_id(resolved)}{QUEUE_SUFFIX}"):
        try:
            path.unlink()
        except OSError:
            pass  # already gone, or not ours to delete — never fail a cleanup over one file
    return True


def clear_finished() -> list[str]:
    """Forget every run that has stopped; returns the ids removed."""
    return [r.run_id for r in list_runs() if not r.foreign and forget(r.run_id)]


def short_id(run_id: str) -> str:
    """The id `galaius agents list` prints for `run_id`, and the tail of its Claude session's peer name (`AheadLaunch.turn_arguments`)."""
    return run_id[:8]


def resolve_run_id(prefix: str) -> str | None:
    """The full run id a prefix names, or None if it names none or more than one.

    `galaius agents list` prints 8-character ids, so an id copied off the tool's own output has
    to work everywhere an id is taken. Ambiguity resolves to None rather than to a guess: picking
    one at random would stop or message the WRONG agent.
    """
    if not prefix or not _RUN_ID.fullmatch(prefix):
        return None
    if _read_record(prefix) is not None:
        return prefix
    # A stored run's record IS its filename, so a prefix is a directory lookup. Deriving every run
    # instead re-parses every transcript — minutes at a real history's size. Only a prefix naming no
    # stored record (a foreign session galaius did not start) needs the full listing.
    stored = {path.stem for path in agents_dir().glob(f"{prefix}*.json")
              if _RUN_ID.fullmatch(path.stem) and _read_record(path.stem) is not None}
    if prefix in stored:
        return prefix
    if stored:
        return next(iter(stored)) if len(stored) == 1 else None
    # No stored record has it: only a foreign session can, so only those are listed. Deriving every stored run here
    # (`list_runs`) cost minutes and waited on their record locks (2026-11-16, an `agents spawn --for` held 30 min).
    ids = [found.run_id for found in foreign_runs()]
    if prefix in ids:
        return prefix  # an exact id is never ambiguous, even if it prefixes another
    matches = [rid for rid in ids if rid.startswith(prefix)]
    return matches[0] if len(matches) == 1 else None


def children_of(run_id: str) -> list[AgentRun]:
    """The runs a given run spawned — the cross-provider team tree."""
    return [r for r in list_runs() if r.parent_run_id == run_id]
