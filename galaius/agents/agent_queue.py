"""Durable, one-writer continuation queue for one agent run.

The vendor ``queue`` command is not a delivery boundary: it can acknowledge a message and then
lose it when the short-lived CLI process exits. This queue stores only delivery metadata; message
text remains in the recipient transcript. A detached dispatcher owns the provider process until
each queued turn finishes, or the long-lived launcher holding the run's next child does
(`galaius.agents.turns.followup`).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from contextlib import nullcontext, suppress
from pathlib import Path
from uuid import UUID
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal, NamedTuple, Self

from galaius_core import AGENT_IMAGES_MAX, MEDIA_KEY, OWNER_MAKER, AgentRefused, AgentRevisionRef, HandedFile, Refused
from galaius_core.wire import readable
from pydantic import BaseModel, ConfigDict, Field

from galaius.agents.limits import walk
from galaius.agents.limits import fallback, quota, usage_asks
from galaius.agents.limits.ceiling import Ceiling
from galaius.agents.turns import deciding, held_card, parking
from galaius.agents.turns.deciding import Answer, Ask, Host, Rest, Turn
from galaius.agents.catalog.connection import CatalogAuthenticationError, CatalogConnectionError, CatalogOffline
from galaius.agents import registry as reg
from galaius.config.place_rules import PLACE_RULES
from galaius.config.settings import Config
from galaius.config.switches import native_here, native_somewhere, switched
from galaius.config.user import UserConfig
from galaius.account.caller import RUN_VARIABLES, Caller
from galaius.agents.transport.events import AgentEvent, Author, MessageFields, RunCut
from galaius.agents.providers import PROVIDERS, AgentProvider, _safe_process_detail, provider_for
from galaius.agents.catalog.relations import card, heading
from galaius.agents.gateway.directors_thread import DirectorsThread
from galaius import editor_hook
from galaius.inbox_hook import HEADING, OPERATOR
from galaius.host.file_stamp import FileStamp, StampedReads
from galaius.host.front import answers
from galaius.host.processes import SparedMemory, process_started, share_malloc_arenas
from galaius.upgrade.store import Runtime, RuntimeStore, active_interpreter

if TYPE_CHECKING:
    from galaius.agents.turns.revision import RevisionMove
    from galaius.isolation.fence import FenceSpec
    from galaius.agents.run import ContinuationHandle
    from galaius.agents.spawn_line import SpawnLine
    from galaius.machine.editors import EditorConversations

MAX_PENDING = 128
#: How long a message to an ended run waits before each further try at its turn, when the last one did not start
#: (`launch_continuation` raised) or its CLI died having answered and done nothing (`settle`); its length bounds the tries
#: (three in all). This PC tries again by itself: owner 2026-10-26 « i should have no buttons to press and it sohuld
#: simply work ». A refusal waiting cannot change (`_permanent`) is not tried again.
RESUME_BACKOFF: tuple[float, ...] = (5.0, 20.0)
#: How many times ONE turn a provider limit refused is sent again at once, each time on what the refusals before it left open
#: (the table's next unit, `walk`): a loop guard, the walk itself ends it as soon as no unit can run.
LIMIT_FALLBACKS = 6
_POLL_SECONDS = 0.1
#: How long a turn waiting for a place alone goes without a whole look (`_rest_in_line`).
WHOLE_LOOK_SECONDS = 30.0
#: How often a dispatcher looks at a run at work, where it only waits for the turn to end (what is sent meanwhile reaches
#: the turn by its hook): one thread per such run reading its queue and record ten times a second held half a core
#: (2026-11-26, 14 threads).
_WORKING_PAUSE_SECONDS = PLACE_RULES.hub.working_seconds
#: How often the dispatcher reads which runs it was handed (`serve`): ten times a second is a lock, a read and a parse
#: for nothing between hand-offs.
_HUB_LOOK_SECONDS = 0.5
#: Runs whose hand-off to another provider was refused (`fallback.hand_on`) in this dispatcher: their turn goes to their own provider.
_HANDOFF_REFUSED: set[str] = set()
#: Runs whose resting process this dispatcher ended for a message waiting behind it (`_free_resting`): the turn that message
#: opens is told so, once (`FREED_NOTE`).
_FREED: set[str] = set()
#: What a turn opens on when its run's background commands were ended for it (`_free_resting`).
FREED_NOTE = ("[Galaius: this run had given its answer and was only waiting on background commands when the message below came; "
              "they were ended so it is read now. Start again any of them you still need.]")
_DISPATCHER_RECOVERY_TIMEOUT = 30.0

log = logging.getLogger(__name__)


class CorruptQueueStateError(RuntimeError):
    """The durable queue cannot be trusted and was left untouched."""


QueueState = Literal["pending", "running", "handed", "replied", "failed", "cancelled", "uncertain"]
#: `handed`: carried by the run that took over from its own (`relations.succeed`), whose turn has not read it yet: still owed
#: (`_settle_handed`), never told as replied (2026-12-21: two messages read « replied » while their carrier waited for hours).
#: The states of an item waiting or being delivered.
ACTIVE: frozenset[QueueState] = frozenset({"pending", "running"})
#: What a queue file holds only while one of its items is still pending (its state, as written), or a message its person
#: took back is not told yet (`Withdrawn.note`): one this galaius cannot read (`_entries`) included, so until the galaius
#: that wrote it delivers it, the inbox hook starts Python after each tool call to find nothing it reads.
PENDING_MARK = '"pending"'
AttemptState = Literal["replied", "failed", "uncertain"]


class HeldSession(NamedTuple):
    """What was found about the conversation the next turn of a run would write (`QueuedTurn.held_elsewhere`), for its
    queue item `item_id`: the `editor` whose process holds it open (or cannot say), and `refused`, why no turn may start
    beside it; both None: nothing holds it."""

    item_id: str
    editor: EditorConversations | None = None
    refused: Exception | None = None


class QueuedTurn(BaseModel, ABC):
    """What a queued turn does. Each kind owns how it is checked when queued, what its recipient's
    transcript records, what its turn sends, whether a turn already running may read it, and the event
    that accepts its attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: A turn already running may read it at its next step (the inbox hook), when its CLI reads mid-turn
    #: and the run is unfenced; otherwise it is a turn of its own, and what was queued after it waits behind it.
    mid_turn: ClassVar[bool]
    #: Its attempt's error when its turn ended without an event accepting it (`accepts`).
    unaccepted: ClassVar[str]
    #: Its turn resumes its run's provider session under its run's role policy (`launch`), so only a run naming a role, its
    #: session id known, receives it (`check_deliverable`). False: its own launcher resumes it as it was begun.
    policed: ClassVar[bool] = True

    @abstractmethod
    def refusal(self, text: str, provider: AgentProvider) -> str | None:
        """Why it cannot be queued for a run of `provider`; None when it can."""

    @abstractmethod
    def entry(self, text: str, origin: reg.AgentRun | None) -> str | None:
        """What its recipient's transcript records as sent to it by `origin` (None: the person); None: nothing."""

    @abstractmethod
    def prompt(self, run: reg.AgentRun, message_id: str, *, native_images: bool = False, mid_turn: bool = False) -> str | None:
        """What its turn sends to `run` (`mid_turn`: what a turn already running reads of it, `inject`); None when its
        transcript entry is missing. The images it shows are named there as their files (`RunMedia.mentioned`) unless the
        turn carries them itself (`native_images`: `shown`)."""

    def shown(self, run: reg.AgentRun) -> tuple[Path, ...]:
        """The files of the images it shows, in order."""
        return ()

    def lands(self, run: reg.AgentRun, move: "RevisionMove | None" = None) -> AgentRevisionRef | None:
        """The revision of its role `run` takes this turn on; `move`: what a person's message was decided to do (`QueueItem.move`)."""
        return run.agent_ref

    def held_elsewhere(self, run: reg.AgentRun) -> tuple[EditorConversations, AgentRefused] | None:
        """His editor holding open the session `run` continues in place (`machine.agents.continues_in_place`), or whose
        CLI cannot say, with its refusal; None: nothing does. One conversation, one writer: asked for every kind of turn
        before it starts, OUTSIDE the run's record lock (it runs a program). Raises what kept it from being known."""
        # Circular layers: machine imports this module.
        from galaius.machine.agents import continues_in_place
        from galaius.machine.connection.runner import MachineRunner
        if not continues_in_place(run):
            return None   # a copy is its own session: no editor holds it
        runner = MachineRunner()
        for editor in runner.editors(runner.load()):
            if editor.provider.name != run.provider:
                continue
            try:
                editor.refuse_open(UUID(run.provider_session_id or run.run_id), besides=run.pid if run.process_running() else None)
            except AgentRefused as refused:
                return editor, refused
        return None

    def hand_to(self, editor: EditorConversations, refused: AgentRefused, run: reg.AgentRun, prompt: str, message_id: str, sender: str) -> None:
        """`prompt` handed to the process of his `editor` that holds the session, in place of a turn of its own. Here it
        cannot be: raises `refused` — a kind of turn that says nothing else never starts beside his editor (second
        security read 2026-12-21: a queued compaction resumed his session there)."""
        raise refused

    def asks(self) -> bool:
        """Whether its sender becomes a run its recipient works for (`registry.note_asker_locked`), its report owed."""
        return True

    def event_fields(self) -> MessageFields:
        """What its recipient's transcript entry records beside the text."""
        return {}

    def as_report(self) -> Self:
        """It sent as answering an ask of its recipient (`relations.Relation.REPORT`): never an ask itself (`asks`)."""
        return self

    @abstractmethod
    def accepts(self, event: AgentEvent) -> bool:
        """Whether `event`, of its attempt, accepts it."""

    def launch(self, run: reg.AgentRun, prompt: str, *, raw_index: int) -> ContinuationHandle:
        """Its turn of `run`, started on `prompt` while the caller holds `record_lock`: the run's session resumed under
        the policy read now (`CatalogOffline`: that policy cannot be read JUST NOW)."""
        provider, criterion, model, reasoning = _fresh_policy(run)
        # Circular layers: run imports this module (its turns' inbox hook).
        from galaius.agents.gateway import own_chain
        from galaius.agents.run import launch_continuation
        run = own_chain.at_turn(run)
        return launch_continuation(provider, run, run.provider_session_id or run.run_id, prompt, model=model, criterion=criterion,
                                   reasoning=reasoning, raw_index=raw_index, record_locked=True)


#: How much of a hand-back's reports its message carries (`handback`: each report's share; the full ones stay readable).
BRIEF_MAX = 64_000
#: The characters a turn takes inline: a message past it reaches its agent whole as a file the turn names, its opening
#: inline (`MessageTurn.prompt`) — never refused for its length (owner 2026-10-21: « why are you putting these shit
#: limits everywhere ? »).
INLINE_CHARS = 100_000
#: The opening of a filed message its turn shows inline, so the agent knows what it is about to read.
FILED_OPENING = 2_000
#: The most kept files one message hands over.
FILES_PER_MESSAGE = 10


def handed_lines(files: tuple[HandedFile, ...], reader: str | None = None, fence: FenceSpec | None = None) -> str:
    """The lines a message ends with for the kept files it hands over: each key, its name, who made it and from what; none: nothing.
    `reader`: the run they are kept for: a file the person joined is named where it is too (`RunFiles.opened`), so any role reads it at
    once, galaius's tools still starting or not among its own. `fence`: the one that run is in. Its galaius server sees none of the
    kept files, so no `open_file` writes one there: every file is named where the fence shows it, whoever made it."""
    if not files:
        return ""
    lines = ["", "", "Files handed to you, each kept for you under its key "
             f"({'write one into your folder with open_file(key, path)' if fence is None else 'read each where it is, read-only'}):"]
    for file in files:
        made = "the person" if file.story.maker == OWNER_MAKER else f"run {file.story.maker[:8]}"
        origin = f", from {', '.join(file.story.sources)}" if file.story.sources else ""
        replaced = f", replacing {file.story.replaces}" if file.story.replaces else ""
        place = f"  here: {reg.RunFiles.opened(reader, file.key, fence)}" if reader is not None and (fence is not None or file.story.maker == OWNER_MAKER) else ""
        lines.append(f"- {file.key}  {file.name}  (made by {made}{origin}{replaced}){place}")
    return "\n".join(lines)


def filed(run: reg.AgentRun, text: str) -> str:
    """What a turn says in place of `text` it does not carry whole: where the whole text is kept (`reg.filed_message`),
    and its opening."""
    return (f"[This message is {len(text):,} characters, more than one turn takes in at once: it is saved whole in "
            f"{reg.filed_message(run.run_id, text)} — read all of it before you act on it. It opens with:]\n\n{text[:FILED_OPENING]}")


class MessageTurn(QueuedTurn):
    """A message: recorded on its recipient's transcript, read by the turn running when its CLI can."""

    kind: Literal["message"] = "message"
    #: The images it shows, by their name among its run's media (`RunMedia`): its transcript entry names them too.
    media: tuple[Annotated[str, Field(pattern=MEDIA_KEY)], ...] = Field(default=(), max_length=AGENT_IMAGES_MAX)
    #: The characters its turn takes inline (`prompt`): past them, the agent is handed the whole text as a file.
    limit: int = Field(default=INLINE_CHARS, gt=0, exclude_if=lambda value: value == INLINE_CHARS)
    #: The revision of its run's role the turn it starts runs on (`lands`): a spawn's task handed to an agent of the
    #: role started on another one (`spawn_line.Spawn.hand_over`). None: the run's own, or its role's current one
    #: (`turns.revision`). Read by a turn already running (`inject`), it changes nothing: that turn keeps the prompt it
    #: started with.
    agent_ref: AgentRevisionRef | None = Field(default=None, exclude_if=lambda value: value is None)
    #: A one-way note (a report, an ack, a heads-up): read like any message, yet its sender is never owed the turns'
    #: report (`asks`). 2026-10-17: one coordinator listed 9 runs that had only reported to it, and each of its turns
    #: after one woke that run with an empty report.
    fyi: bool = Field(default=False, exclude=True)
    #: The runs whose reports it hands back (`handback._resume`), kept on its transcript entry. A hand-back is never an
    #: ask (`asks`): two runs that once asked each other would otherwise hand back to each other for good.
    #: `fyi` and `reports` act when it is queued (`enqueue_locked`, `event_fields`), never written to the queue file: a
    #: dispatcher running an older galaius cannot read an item with a field it does not know (2026-10-17: a note stuck
    #: in a coordinator's queue cut each of its `galaius agents wait` short, never delivered).
    reports: tuple[str, ...] = Field(default=(), exclude=True)
    #: The keys of the kept files it hands over (`HandedFile`): kept for its recipient when queued (`hand`), named in its text.
    #: Acts when it is queued, never written to the queue file (a dispatcher of an older galaius reads no field it does not know).
    files: tuple[str, ...] = Field(default=(), exclude=True, max_length=FILES_PER_MESSAGE)
    #: What `hand` kept for the recipient, set when queued.
    handed: tuple[HandedFile, ...] = Field(default=(), exclude=True)
    #: Who wrote it and his own part of it, as his server's signed request said (`AgentEvent.by`, `own`), kept on its
    #: transcript entry; as `fyi`, never written to the queue file.
    by: Author | None = Field(default=None, exclude=True)
    own: str = Field(default="", exclude=True)
    mid_turn = True
    unaccepted = "resumed turn ended in an error before it replied; resend explicitly"

    def refusal(self, text: str, provider: AgentProvider) -> str | None:
        """Why it is not sent: nothing in it. Never its length (`prompt` files what one turn does not take in)."""
        return "message must contain text, an image or a file." if not text.strip() and not self.media and not self.files and not self.handed else None

    def hand(self, sender: str, recipient: str) -> Self:
        """This turn with each of its files kept for `recipient` (the sender holds each: ValueError otherwise), what its text names."""
        return self.model_copy(update={"handed": tuple(reg.RunFiles.hand(sender, recipient, key) for key in dict.fromkeys(self.files))})

    def entry(self, text: str, origin: reg.AgentRun | None) -> str | None:
        return text if origin is None else origin.handoff_header() + text

    def prompt(self, run: reg.AgentRun, message_id: str, *, native_images: bool = False, mid_turn: bool = False) -> str | None:
        """Opened by who wrote it and what that writer is to `run` (`relations.heading`); a turn it starts, by where `run`
        stands first (`relations.card`; mid-turn, `inject` adds it after every message it hands over)."""
        message = reg.message_for(run.run_id, message_id)
        if message is None:
            return None
        return "\n\n".join(part for part in (None if mid_turn else card(run), heading(message, run, mid_turn=mid_turn),
                                               self.said(run, message, native_images=native_images)) if part)

    def said(self, run: reg.AgentRun, message: AgentEvent, *, native_images: bool = False) -> str:
        """The words of `message`, its transcript entry, as a turn of `run` takes them: its images and files named, no heading."""
        text = message.text if native_images else reg.RunMedia.mentioned(message.text, self.shown(run))
        return self._inline(run, text + handed_lines(message.files, run.run_id, run.fence))

    def _inline(self, run: reg.AgentRun, text: str) -> str:
        """`text` as its turn takes it: whole up to `limit`, or for a fenced run (its sandbox shows none of galaius's own
        files: the text then goes whole, on the child's stdin); past it, kept whole (`filed`) and named, its opening shown."""
        return text if len(text) <= self.limit or run.fence is not None else filed(run, text)

    def shown(self, run: reg.AgentRun) -> tuple[Path, ...]:
        return tuple(reg.RunMedia.path(run.run_id, name) for name in self.media)

    def accepts(self, event: AgentEvent) -> bool:
        # A turn that ended done answered it, with words or with what it did (2026-10-20: 43 of 1,365 messages in a
        # week read « completed without a reply » on turns that worked and wrote nothing at the end).
        return event.kind == "done" or (event.kind == "text" and bool(event.text.strip()))

    def asks(self) -> bool:
        return not (self.fyi or self.reports)

    def as_report(self) -> Self:
        return self if self.reports else self.model_copy(update={"fyi": True})

    def event_fields(self) -> MessageFields:
        return {"media": self.media, "files": self.handed, "fyi": self.fyi, "reports": self.reports, "by": self.by, "own": self.own}

    def lands(self, run: reg.AgentRun, move: "RevisionMove | None" = None) -> AgentRevisionRef | None:
        return self.agent_ref or (move.lands(run) if move is not None else run.agent_ref)


class CompactionTurn(QueuedTurn):
    """A compaction: its CLI's own command (`AgentProvider.compact_prompt`) as a turn of its own; nobody wrote
    it, so nothing is recorded as sent; its `compacted` event accepts it."""

    kind: Literal["compact"] = "compact"
    mid_turn = False
    unaccepted = "the provider did not compact the conversation"

    def refusal(self, text: str, provider: AgentProvider) -> str | None:
        return self.refused_for(provider.name)

    @staticmethod
    def refused_for(provider: str) -> str | None:
        """Why a run of `provider` cannot compact by its CLI's own command (`AgentProvider.compact_prompt`); None
        when it can: the rule a queued compaction obeys, and every surface saying before a press whether one can."""
        try:
            command = provider_for(provider).compact_prompt
        except ValueError as unknown:
            return str(unknown)
        return f"the {provider!r} CLI cannot compact its conversation." if command is None else None

    def entry(self, text: str, origin: reg.AgentRun | None) -> str | None:
        return None

    def prompt(self, run: reg.AgentRun, message_id: str, *, native_images: bool = False, mid_turn: bool = False) -> str | None:
        return provider_for(run.provider).compact_prompt

    def accepts(self, event: AgentEvent) -> bool:
        return event.kind == "compacted"


class EditorTurn(MessageTurn):
    """A message to a conversation the owner began in his editor and continues from the web (`launch_editor_turn`): read
    by the turn running after its next tool call like any message (its turns carry the inbox hook), else a turn of its own
    once the one before it ended; his words as he wrote them, the copy resumed as it was begun (no role, so no policy,
    and no card of where it stands); refused once this PC's owner turned continuing off (`galaius machine agents --continue off`)."""

    kind: Literal["editor"] = "editor"  # pyright: ignore[reportIncompatibleVariableOverride]
    #: Its folder's marks when sent (`MachineAgents.folder_marks`): the dispatcher's environment is its first caller's,
    #: so a turn in a folder placed from the web carries its own (`PROJECT_SETTINGS_OFF`, `UNTRUSTED_FOLDERS`).
    marks: dict[Annotated[str, Field(max_length=80)], Annotated[str, Field(max_length=32_000)]] = Field(
        default_factory=dict, max_length=8, exclude_if=lambda value: not value)
    #: The person typed these words himself, as the server's signed request said (`AgentMessageSpec.origin`): kept for his
    #: editor, only such a message is handed on as his (`hand_to`). Left out when not: an older dispatcher reads it.
    typed: bool = Field(default=False, exclude_if=lambda value: not value)
    #: The words of it he wrote himself, when the server put others around them (`AgentMessageSpec.own_words`): as `typed`.
    own: str = Field(default="", exclude_if=lambda value: not value)
    policed = False

    @classmethod
    def taking(cls, turn: QueuedTurn, run: reg.AgentRun | None) -> QueuedTurn:
        """`turn` as `run` takes it: a message or a report an agent sends a conversation continued from the editor (a
        process run with no role, `AgentRun.continues_session`: no policy to resume it under) is one of its turns too,
        resumed as it was begun; any other, as it is. 2026-12-09: the agents a conversation had spawned in the editor
        could not report to it once he continued it from the web."""
        if run is None or run.agent is not None or run.continues_session is None or run.kind != "process" or type(turn) is not MessageTurn:
            return turn
        return cls(**{name: getattr(turn, name) for name in MessageTurn.model_fields if name != "kind"})

    def prompt(self, run: reg.AgentRun, message_id: str, *, native_images: bool = False, mid_turn: bool = False) -> str | None:
        """His words as he wrote them; an agent's opened by who wrote it (`relations.heading`)."""
        message = reg.message_for(run.run_id, message_id)
        if message is None:
            return None
        text = self._inline(run, reg.RunFiles.mentioned(message.text if native_images else reg.RunMedia.mentioned(message.text, self.shown(run)), run.run_id, message.files, run.fence))
        return "\n\n".join(part for part in (heading(message, run, mid_turn=mid_turn), text) if part)

    def held_elsewhere(self, run: reg.AgentRun) -> tuple[EditorConversations, AgentRefused] | None:
        """Its words will be kept for the editor's own process, so that editor's hook is there to hand them over first."""
        from galaius.machine.agents import continues_in_place, require_continue
        from galaius.machine.connection.runner import MachineRunner
        if continues_in_place(run):
            require_continue(MachineRunner().load().continue_conversations)
        if (held := super().held_elsewhere(run)) is not None:
            held[0].hooked()
        return held

    def hand_to(self, editor: EditorConversations, refused: AgentRefused, run: reg.AgentRun, prompt: str, message_id: str, sender: str) -> None:
        """Kept for the editor's own process under its sender's heading (the person's only for words the server said he
        typed, an agent's for an agent's; 2026-12-21: an agent's message would have resumed his session beside the editor)."""
        who = editor_hook.AGENT if sender != reg.PERSON_SENDER else editor_hook.PERSON if self.typed else editor_hook.RELAYED
        editor.keep_as(run, prompt, message_id, who=who, own=self.own if who == editor_hook.RELAYED else "")

    def launch(self, run: reg.AgentRun, prompt: str, *, raw_index: int) -> ContinuationHandle:
        # Circular layers: machine and run import this module.
        from galaius.agents.run import launch_editor_turn
        from galaius.machine.agents import require_continue
        from galaius.machine.connection.runner import MachineRunner
        runner = MachineRunner()
        current = runner.load()
        require_continue(current.continue_conversations)
        # A turn an agent's message opens carries no marks of its own (`taking`): its folder's, read now.
        marks = self.marks or runner.folder_marks(current, Path(run.cwd))
        return launch_editor_turn(provider_for(run.provider), run, prompt, environment={**Caller.environ(), **marks}, raw_index=raw_index, record_locked=True)


QueuedTurnValue = Annotated[MessageTurn | EditorTurn | CompactionTurn, Field(discriminator="kind")]


class QueueItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=80)
    message_id: str = Field(min_length=1, max_length=160)
    sender: str = Field(min_length=1, max_length=160)
    turn: QueuedTurnValue = MessageTurn()
    state: QueueState = "pending"
    enqueued_at: float
    started_at: float | None = None
    finished_at: float | None = None
    raw_index: int | None = None
    attempt_token: str | None = Field(default=None, min_length=1, max_length=80)
    #: Tries made again after one did not start or died before answering (`_again_locked`: at most
    #: `len(RESUME_BACKOFF)`). Written only once one was: a dispatcher of an older galaius cannot read an item carrying it
    #: (`_entries`), so it never claims it; the dispatcher that tries it again delivers it.
    attempts: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    #: Turns sent again at once on the next model after the provider refused one for a limit (`_fall_back_locked`: at most
    #: `LIMIT_FALLBACKS`). Written only once one was, like `attempts`.
    fallbacks: int = Field(default=0, ge=0, exclude_if=lambda value: value == 0)
    #: Not claimed before this instant (epoch s): the pause before its next try (`RESUME_BACKOFF`). Cleared at its claim.
    not_before: float | None = Field(default=None, exclude_if=lambda value: value is None)
    #: What its turn waits for before it can start, when it waits for anything: `service` (this computer's link to the
    #: Galaius service is down, so the run's pinned revision cannot be read). Written only while it waits, cleared when
    #: the turn starts, so every reader of the queue (the web through its mirror) says what it waits for in its own words.
    waiting: Literal["service"] | None = Field(default=None, exclude_if=lambda value: value is None)
    #: Since when it has waited that way (epoch s): past `SERVICE_WAIT_SECONDS` the item fails with what the service said.
    waiting_since: float | None = Field(default=None, exclude_if=lambda value: value is None)
    error: str = ""

    def move(self, run: reg.AgentRun) -> "RevisionMove | None":
        """What its turn does to the revision idle `run` is on (`turns.revision.decide`), read before the run's lock is taken: only a
        person's message moves one; None for any other."""
        # Circular layers: the policy it reads imports the registry's callers.
        from galaius.agents.turns.revision import decide
        return decide(run) if self.sender == reg.PERSON_SENDER and isinstance(self.turn, MessageTurn) else None

    def lands(self, run: reg.AgentRun, move: "RevisionMove | None") -> AgentRevisionRef | None:
        """The revision its turn of `run` runs on, `move` being what a person's message there does."""
        return self.turn.lands(run, move if self.sender == reg.PERSON_SENDER else None)

    def begin_locked(self, run: reg.AgentRun, move: "RevisionMove | None") -> reg.AgentRun:
        """`run` as its turn starts, on the revision it `lands` on, while the caller holds `record_lock`."""
        ref = self.lands(run, move)
        return run if ref is None or ref == run.agent_ref else reg.pin_revision_locked(run.run_id, ref) or run

    @property
    def writer(self) -> str:
        """Who sent it, to the run it was sent to: the person, another run, or the launcher itself
        (`registry.LIMIT_RESUME_SENDER`)."""
        if self.sender == reg.PERSON_SENDER:
            return OPERATOR
        if reg.is_session_sender(self.sender):
            return f"an agent session outside galaius's runs ({self.sender[len(reg.SESSION_SENDER_PREFIX):][:8]})"
        origin = reg.get_run(self.sender)
        return f"another agent, {origin.name} (run {self.sender[:8]})" if origin is not None else f"Galaius on this computer ({self.sender})"


def path(run_id: str):
    return reg.agents_dir() / f"{reg._safe_run_id(run_id)}{reg.QUEUE_SUFFIX}"


def _state(run_id: str) -> dict:
    payload = reg._read_private(path(run_id))
    if payload is None:
        return {"version": 1, "items": [], "dispatcher_pid": None}
    try:
        state = json.loads(payload)
    except (TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise CorruptQueueStateError(
            "durable agent queue is corrupt; refusing to claim delivery"
        ) from error
    if not isinstance(state, dict) or state.get("version", 1) != 1:
        raise CorruptQueueStateError("durable agent queue has an unsupported state")
    if not isinstance(state.get("items", []), list):
        raise CorruptQueueStateError("durable agent queue items are corrupt")
    for raw, read in _entries(state):
        if read is None:
            _report_unreadable(run_id, str(raw.get("id")) if isinstance(raw, dict) else repr(raw)[:80])
    pid = state.get("dispatcher_pid")
    token = state.get("dispatcher_token")
    if pid is not None and (type(pid) is not int or pid <= 0):
        raise CorruptQueueStateError("durable agent queue dispatcher identity is corrupt")
    if token is not None and (not isinstance(token, str) or not token or len(token) > 80):
        raise CorruptQueueStateError("durable agent queue dispatcher token is corrupt")
    started = state.get("dispatcher_started")
    if started is not None and (type(started) is not int or started < 0):
        raise CorruptQueueStateError("durable agent queue dispatcher start time is corrupt")
    return state


def _write_state(run_id: str, state: dict) -> None:
    reg._replace_private(path(run_id), json.dumps(state, ensure_ascii=False).encode())


def _entries(state: dict) -> list[tuple[object, QueueItem | None]]:
    """Each item of `state` as written, beside the item this galaius reads from it; None when it cannot: written
    by a newer galaius (a field or turn kind this one does not know yet) or damaged. Such an item stays in the
    file as written, never claimed, changed or dropped here (`_rewrite_locked`): the galaius that wrote it still
    delivers it, and the rest of the queue still works."""
    entries: list[tuple[object, QueueItem | None]] = []
    for raw in state.get("items", []):
        try:
            entries.append((raw, QueueItem.model_validate(raw)))
        except (TypeError, ValueError):
            entries.append((raw, None))
    return entries


@functools.cache
def _report_unreadable(run_id: str, item_id: str) -> None:
    """Say once per process that item `item_id` of run `run_id`'s queue is one this galaius cannot read (`_entries`)."""
    log.warning("agent queue %s: item %s is left as written: this galaius cannot read it (written by a newer one, or damaged)",
                path(run_id), item_id)


def _items(state: dict) -> list[QueueItem]:
    return [item for _, item in _entries(state) if item is not None]


def _waiting(state: dict) -> int:
    """How many items wait or are being delivered (`ACTIVE`, their state as written): those this galaius cannot read too."""
    return sum(isinstance(raw, dict) and raw.get("state") in ACTIVE for raw in state.get("items", []))


def holds_unreadable_locked(run_id: str, message_id: str) -> bool:
    """Whether `message_id` is queued for the run as an item this galaius cannot read (`_entries`), while the
    caller owns the run lock: queued already, by the galaius that wrote it, never to be queued again."""
    return any(item is None and isinstance(raw, dict) and raw.get("message_id") == message_id
               for raw, item in _entries(_state(run_id)))


def _rewrite_locked(run_id: str, state: dict, change: Callable[[QueueItem], QueueItem | None]) -> list[QueueItem]:
    """Apply `change` to each item this galaius reads (None: left as is) and write the queue back when one
    changed; every other item stays exactly as written. The changed items, in queue order."""
    changed: list[QueueItem] = []
    rendered = []
    for raw, item in _entries(state):
        new = None if item is None else change(item)
        if new is not None:
            changed.append(new)
        rendered.append(raw if new is None else new.model_dump(mode="json"))
    if changed:
        state["items"] = rendered
        _write_state(run_id, state)
    return changed


def can_enqueue_locked(run_id: str) -> bool:
    """Check capacity while the recipient lock is held, before writing its transcript."""
    return _waiting(_state(run_id)) < MAX_PENDING


def enqueue_locked(run_id: str, *, message_id: str, sender: str, turn: QueuedTurn = MessageTurn()) -> QueueItem | None:
    """Append one item while the caller owns ``registry.record_lock(run_id)``; the item already queued under
    `message_id` when there is one (one this galaius cannot read is the caller's to look for first:
    `holds_unreadable_locked`); None when the queue is full."""
    state = _state(run_id)
    items = _items(state)
    if any(item.message_id == message_id for item in items):
        return next(item for item in items if item.message_id == message_id)
    if _waiting(state) >= MAX_PENDING:
        return None
    item = QueueItem(
        id=uuid.uuid4().hex,
        message_id=message_id,
        sender=sender,
        turn=turn,
        enqueued_at=time.time(),
    )
    state["version"] = 1
    state["items"] = [*state.get("items", []), item.model_dump(mode="json")]
    _write_state(run_id, state)
    reg.clear_fell_back_locked(run_id)
    if turn.asks():
        reg.note_asker_locked(run_id, sender)
    return item


def enqueue(run_id: str, *, message_id: str, sender: str, turn: QueuedTurn = MessageTurn()) -> QueueItem | None:
    with reg.record_lock(run_id):
        return enqueue_locked(run_id, message_id=message_id, sender=sender, turn=turn)


def _replace_item_locked(run_id: str, item_id: str, **updates) -> QueueItem | None:
    changed = _rewrite_locked(run_id, _state(run_id), lambda item: item.model_copy(update=updates) if item.id == item_id else None)
    return changed[0] if changed else None


def _due(item: QueueItem, now: float | None = None) -> bool:
    """Whether `item`'s pause before its next try (`not_before`) is over."""
    return item.not_before is None or item.not_before <= (time.time() if now is None else now)


def held_locked(run_id: str) -> bool:
    """Whether `run_id` is held (`registry.held`), while the caller owns its lock: what is queued for it waits, no turn of
    it starts."""
    run = reg.get_run(run_id)
    return run is not None and reg.held(run)


def claim_next_locked(run_id: str) -> QueueItem | None:
    """Claim the oldest pending item while the caller owns the run lock, once its pause is over (`_due`); none of a run a
    stop holds (`held_locked`)."""
    state = _state(run_id)
    item = next((item for item in _items(state) if item.state == "pending"), None)
    if item is None or not _due(item) or held_locked(run_id):
        return None
    return _replace_item_locked(
        run_id, item.id, state="running", started_at=time.time(),
        raw_index=reg.raw_line_count(run_id), attempt_token=uuid.uuid4().hex, error="", not_before=None,
    )


def first_active_locked(run_id: str) -> QueueItem | None:
    """The run's first item waiting or being delivered, while the caller owns the run lock."""
    return next((item for item in _items(_state(run_id)) if item.state in ACTIVE), None)


def claim_locked(run_id: str, item_id: str) -> QueueItem | None:
    """Claim `item_id` while the caller owns the run lock, when it is the first item waiting or
    running (one ahead of it is delivered first)."""
    first = first_active_locked(run_id)
    if first is None or first.id != item_id or first.state != "pending" or not _due(first) or held_locked(run_id):
        return None
    return _replace_item_locked(run_id, item_id, state="running", started_at=time.time(),
                                raw_index=reg.raw_line_count(run_id), attempt_token=uuid.uuid4().hex, error="", not_before=None)


def release_locked(run_id: str, item_id: str) -> QueueItem | None:
    """Put a claimed item whose child never received it back in the queue, for the dispatcher."""
    return _replace_item_locked(run_id, item_id, state="pending", started_at=None, raw_index=None, attempt_token=None, error="")


def mark_locked(
    run_id: str, item_id: str, state: QueueState, *, error: str = "",
) -> QueueItem | None:
    """Update one item while the caller owns the recipient lock."""
    return _replace_item_locked(
        run_id, item_id, state=state, finished_at=time.time(), error=error[:500],
    )


def mark(run_id: str, item_id: str, state: QueueState, *, error: str = "") -> QueueItem | None:
    with reg.record_lock(run_id):
        return mark_locked(run_id, item_id, state, error=error)


def cancel_pending_locked(run_id: str) -> None:
    """Cancel all unstarted work. Called by ``registry.stop`` under the run lock."""
    now = time.time()
    _rewrite_locked(run_id, _state(run_id), lambda item: item.model_copy(update={"state": "cancelled", "finished_at": now})
                    if item.state in ACTIVE else None)


#: An item its person took back before it was read (`withdraw_locked`): cancelled with this error.
WITHDRAWN_ERROR = "withdrawn by its sender before it was read"
#: The item a turn opened on, taken back while that turn read it: cancelled with this error as the turn stops (`registry.stop`).
WITHDRAWN_STOPPED = "withdrawn by its sender while its turn read it: that turn stopped"
#: The longest quote of a withdrawn message its run's next turn is shown (`withdrawn_note_locked`).
WITHDRAWN_QUOTE = 300


class Withdrawn(BaseModel):
    """A message its person took back (`messaging.retract`), kept under its run's queue file's `withdrawn` by message id:
    how far it had got (`galaius_core.RetractOutcome` but `unknown`), when, and whether the run is told. The queue file
    carries no text: what it said is read from the run's transcript when the run is told. A galaius older than this key
    leaves it as written (`_state` reads only its own keys)."""

    model_config = ConfigDict(extra="forbid")

    outcome: Literal["unread", "stopped", "after"]
    at: float
    #: `pending` until a turn of the run is told (`withdrawn_note_locked`): written as `PENDING_MARK`, so a turn at work
    #: reads it at its next step (the inbox hook); `told` once one was; `none` when nothing was read (`unread`).
    note: Literal["pending", "told", "none"]


def _withdrawn(state: dict) -> dict[str, Withdrawn]:
    """The messages taken back, by message id, as `state` keeps them; an entry this galaius cannot read is skipped."""
    kept = state.get("withdrawn")
    found: dict[str, Withdrawn] = {}
    for message_id, raw in (kept.items() if isinstance(kept, dict) else ()):
        try:
            found[str(message_id)] = Withdrawn.model_validate(raw)
        except (TypeError, ValueError):
            continue
    return found


def withdrawn_seen(run_id: str) -> dict[str, Withdrawn]:
    """The messages to `run_id` its person took back, by message id, read WITHOUT its lock (safe as `items_seen`)."""
    return _withdrawn(_state(run_id))


def keep_withdrawn_locked(run_id: str, message_id: str, record: Withdrawn) -> None:
    """`record` kept for `message_id` under the queue file's `withdrawn`, while the caller owns the run lock."""
    state = _state(run_id)
    state["withdrawn"] = {**(state.get("withdrawn") if isinstance(state.get("withdrawn"), dict) else {}), message_id: record.model_dump(mode="json")}
    _write_state(run_id, state)


def opened_turn(item: QueueItem, items: list[QueueItem]) -> bool:
    """Whether `item` opened its turn (the dispatcher claimed it), rather than being read by a turn already at work on
    another item (`inject`): no other item had started before it and was still going when it started."""
    return item.started_at is not None and not any(
        other.id != item.id and other.started_at is not None and other.started_at < item.started_at
        and (other.finished_at is None or other.finished_at > item.started_at) for other in items)


def alone_in_turn(item: QueueItem, items: list[QueueItem]) -> bool:
    """Whether no message was read after `item` (`inject`, or a later turn): stopping the turn `item` opened then stops
    nothing but what he took back."""
    return not any(other.id != item.id and other.started_at is not None and item.started_at is not None and other.started_at > item.started_at
                   for other in items)


def withdraw_locked(run_id: str, message_id: str, *, working: bool) -> tuple[Withdrawn | None, QueueItem | None, bool]:
    """Take message `message_id` back from the run's queue while the caller owns the run lock: still pending → cancelled
    (`WITHDRAWN_ERROR`), never read (`unread`); never attempted (failed or cancelled before a turn took it) → `unread`; the
    one that opened the turn at work now, no other message read by it since (`working`: the run's process is at work) →
    `stopped`, its stop the caller's (a
    stop that does not happen makes it `after`: `keep_withdrawn_locked`); anything else read → `after`, the run told at
    its next step or turn. Returns its record, the item it was, and whether this call made it (False: taken back before,
    the same record). (None, None, False): no message of that id reached this queue."""
    state = _state(run_id)
    items = _items(state)
    item = next((queued for queued in items if queued.message_id == message_id), None)
    if (kept := _withdrawn(state).get(message_id)) is not None:
        return kept, item, False
    if item is None:
        return None, None, False
    now = time.time()
    if item.state == "pending":
        _replace_item_locked(run_id, item.id, state="cancelled", finished_at=now, error=WITHDRAWN_ERROR)
        record = Withdrawn(outcome="unread", at=now, note="none")
    elif item.started_at is None:
        record = Withdrawn(outcome="unread", at=now, note="none")
    else:
        stops = item.state == "running" and working and opened_turn(item, items) and alone_in_turn(item, items)
        record = Withdrawn(outcome="stopped" if stops else "after", at=now, note="pending")
    keep_withdrawn_locked(run_id, message_id, record)
    return record, item, True


def withdrawn_note_locked(run_id: str) -> str:
    """What the run is told of the messages its person took back since it was last told (owner 2026-11-04 « i wanted to
    stop / remove that message »), each then marked told; "" when none. While the caller owns the run lock."""
    state = _state(run_id)
    untold = {message_id: kept for message_id, kept in _withdrawn(state).items() if kept.note == "pending"}
    if not untold:
        return ""
    lines = []
    for message_id, kept in sorted(untold.items(), key=lambda pair: pair[1].at):
        said = reg.message_for(run_id, message_id)
        text = " ".join((said.text if said is not None else "").split())
        quote = text if len(text) <= WITHDRAWN_QUOTE else f"{text[:WITHDRAWN_QUOTE - 1]}…"
        lines.append(f"- « {quote} »" + (" — the turn working on it was stopped." if kept.outcome == "stopped" else ""))
        state["withdrawn"][message_id] = kept.model_copy(update={"note": "told"}).model_dump(mode="json")
    _write_state(run_id, state)
    return withdrawn_note(lines)


def withdrawn_note(quotes: list[str]) -> str:
    """What a run is told of messages its person took back, one quote line each (`withdrawn_note_locked`, a session's)."""
    return (f"[Taken back by {OPERATOR}: do not act on it any further and do not answer it; what you already did on it stays as "
            "it is unless they ask.]\n" + "\n".join(quotes))


def reads_next_step(run: reg.AgentRun) -> bool:
    """Whether a turn running on `run` reads a mid-turn message at its next step (`inject`, through the inbox hook): its
    CLI reads mid-turn and the run is unfenced (the hook cannot claim a message from inside the fence)."""
    return run.fence is None and provider_for(run.provider).reads_mid_turn


def next_step_read(run: reg.AgentRun) -> QueueItem | None:
    """The message the turn running on `run` reads at its next step, in `inject`'s order: its first pending item, when
    that is a mid-turn kind and `reads_next_step`; None when what waits for it is read only once that turn ends."""
    first = next((item for item in items(run.run_id) if item.state == "pending"), None)
    return first if first is not None and first.turn.mid_turn and reads_next_step(run) else None


def items(run_id: str) -> list[QueueItem]:
    with reg.record_lock(run_id):
        return items_locked(run_id)


#: The queues last watched (`items_seen`), each while its file stands.
_SEEN: StampedReads[tuple[QueueItem, ...]] = StampedReads(most=256)


def items_seen(run_id: str) -> list[QueueItem]:
    """The run's queue as last written, read WITHOUT its lock: for a caller that only watches it (`messaging.wait_for_start`).
    Safe because the file is only ever replaced whole (`_write_state`): a reader sees the queue before a write or after it,
    never half of one — and a watcher must never wait on a holder that may never let go (2026-10-26: a send queued, then
    waited on its run's wedged lock until its caller cut it off). Read again only once that file moved: a long conversation keeps
    a hundred items, each checked again every second by its dispatcher and by the page showing it."""
    file = path(run_id)
    return list(_SEEN.get(file, (file,), lambda: tuple(_items(_state(run_id)))))


def item(run_id: str, item_id: str | None) -> QueueItem | None:
    with reg.record_lock(run_id):
        return item_locked(run_id, item_id)


def item_locked(run_id: str, item_id: str | None) -> QueueItem | None:
    """Item `item_id` of the run's queue while the caller owns the run lock (None: there is none)."""
    return next((queued for queued in _items(_state(run_id)) if queued.id == item_id), None)


def items_locked(run_id: str) -> list[QueueItem]:
    """The run's queue items while the caller owns the run lock."""
    return _items(_state(run_id))


def _set_dispatcher_locked(
    run_id: str, pid: int | None, token: str | None = None, started: int | None = None, kind: deciding.Kind | None = None,
) -> None:
    state = _state(run_id)
    state["dispatcher_pid"] = pid
    state["dispatcher_token"] = token
    state["dispatcher_started"] = started
    if kind is not None:   # kept once it let the run go: which program the run's last turns went through
        state["dispatcher_kind"] = kind
    _write_state(run_id, state)


def resuming(run_id: str) -> bool:
    """Whether this PC is bringing run `run_id` back for a message it holds: an item waiting or in flight in its queue
    (`ACTIVE`, as written), and the dispatcher that drains it alive (`_dispatcher_matches`) or that item in its pause
    before another try (`not_before`). Read without the run lock
    (the queue file is replaced whole): what a reader of the run says (`registry._status_for`), never a claim. A queue
    holding nothing active costs one read of its bytes."""
    payload = reg._read_private(path(run_id))
    if payload is None or (b'"pending"' not in payload and b'"running"' not in payload):
        return False
    try:
        state = json.loads(payload)
    except ValueError:
        return False
    if not isinstance(state, dict) or not isinstance(items := state.get("items"), list):
        return False
    active = [raw for raw in items if isinstance(raw, dict) and raw.get("state") in ACTIVE]
    # One in its pause before another try is coming back whoever delivers it: a galaius restarted meanwhile has no
    # dispatcher for it until its runner recovers the queue (`FollowUps.recover`), and the try that failed is not the run's
    # ending. Past its pause and `SETTLE_GAP_SECONDS`, only a live dispatcher says so.
    pausing = any(isinstance(after := raw.get("not_before"), (int, float)) and time.time() < after + reg.SETTLE_GAP_SECONDS for raw in active)
    return bool(active) and (pausing or _dispatcher_matches(state))


def dispatcher_running_locked(run_id: str) -> bool:
    """Whether run `run_id`'s recorded dispatcher still runs, while the caller owns the run lock."""
    return _dispatcher_matches(_state(run_id))


def _dispatcher_matches(state: dict) -> bool:
    """Whether the dispatcher `state` records is still that very process: alive, and started when
    it was recorded to (a bare pid may since name an unrelated process). Where the system gives no
    start time (`process_started` is None) no dispatcher is ever trusted: one is started."""
    pid, token, started = (state.get(key) for key in ("dispatcher_pid", "dispatcher_token", "dispatcher_started"))
    return (
        isinstance(pid, int) and bool(token) and started is not None
        and reg._alive(pid) and process_started(pid) == started
    )


class Hub(BaseModel):
    """The PC's dispatcher process (`serve`), as the one that started it recorded it."""

    model_config = ConfigDict(frozen=True)
    pid: int
    #: Its start time (`process_started`): a pid alone may since name another process.
    started: int | None
    token: str = Field(min_length=1, max_length=80)
    #: The interpreter it runs (`active_interpreter` when it started): once a newer runtime is active, a new one starts
    #: for the runs handed on from then, and this one ends with the runs it has.
    interpreter: str
    #: Which program it is; None: an older galaius wrote this.
    kind: deciding.Kind | None = None

    def program(self) -> deciding.Kind:
        return self.kind or deciding.kind(self.pid)


class Hubs(BaseModel):
    """`reg.shared_state(HUB)`: the dispatcher new runs are handed to, and the runs each one serving drains."""

    current: Hub | None = None
    #: The native one beside it, where only some runs go to one (`Config.native_for`): it takes those, `current` the others.
    native: Hub | None = None
    #: When a native one was last found gone with runs still handed to it: for `NATIVE_ASIDE_SECONDS` the Python one takes every run.
    native_failed: float | None = None
    runs: dict[str, tuple[str, ...]] = {}

    def taking(self) -> tuple[Hub, ...]:
        """Those a new run may be handed to."""
        return tuple(hub for hub in (self.current, self.native) if hub is not None)

    def native_aside(self) -> bool:
        return self.native_failed is not None and time.time() - self.native_failed < NATIVE_ASIDE_SECONDS


#: The registry-wide state naming this PC's dispatcher (`Hubs`).
HUB = PLACE_RULES.hub.state
#: How long a native dispatcher that died at work is not started again: what it left goes on in the Python one meanwhile.
NATIVE_ASIDE_SECONDS = 3600.0
#: How long the dispatcher waits with no run left before it ends (one more message soon reuses it).
HUB_IDLE_SECONDS = PLACE_RULES.hub.idle_seconds


def _serving_tokens() -> frozenset[str] | None:
    """The token of every dispatcher process running now (`deciding.serving_token`), read from the process list; None where
    that cannot be read (no `/proc`)."""
    try:
        entries = [entry.name for entry in os.scandir("/proc") if entry.name.isdigit()]
    except OSError:
        return None
    found: set[str] = set()
    for name in entries:
        with suppress(OSError):
            if (token := deciding.serving_token(Path(f"/proc/{name}/cmdline").read_bytes().split(b"\0"))) is not None:
                found.add(token)
    return frozenset(found)


def _without_dead(hubs: Hubs, keep: str) -> Hubs:
    """`hubs` less the runs handed to a dispatcher that is gone (killed, a restart of the PC: its `leave_when_done` never ran),
    `keep` and the current one aside: 48 of them (247 run entries) had piled up in a day, each read by every dispatcher every
    half second."""
    serving = _serving_tokens()
    if serving is None:
        return hubs
    alive = serving | {keep} | {hub.token for hub in hubs.taking()}
    return hubs.model_copy(update={"runs": {token: runs for token, runs in hubs.runs.items() if token in alive}})


def _hub_change(change: Callable[[Hubs], Hubs]) -> Hubs:
    """Apply `change` to the dispatchers' state under its lock; an unreadable state is kept aside and read as none."""
    with reg.shared_state(HUB) as (raw, write, keep_aside):
        try:
            hubs = Hubs.model_validate_json(raw) if raw else Hubs()
        except ValueError:
            keep_aside()
            hubs = Hubs()
        changed = change(hubs)
        if changed != hubs:
            write(changed.model_dump_json().encode())
        return changed


def _runs_still(hub: Hub) -> bool:
    return hub.started is not None and reg._alive(hub.pid) and process_started(hub.pid) == hub.started


def lost_hub() -> str | None:
    """The token of a dispatcher of this PC that is gone with runs still handed to it (`revive_orphans` hands them to another);
    None while each runs, or left none."""
    try:
        seen = Hubs.model_validate_json(reg.shared_state_seen(HUB) or b"{}")
    except ValueError:
        return None   # kept aside by the next change
    return next((hub.token for hub in seen.taking() if seen.runs.get(hub.token) and not _runs_still(hub)), None)


def _serving(hub: Hub | None, native: str | None) -> bool:
    """Whether `hub` is still that very process, on the runtime active now (`_dispatcher_matches`'s rule), and of the kind to
    start now (`native`, `_native_program`): the switch changed, or the program come after its runtime (`upgrade.native`), new runs
    go to a new dispatcher and this one ends with those it has."""
    return hub is not None and _runs_still(hub) and hub.interpreter == active_interpreter() and (hub.program() == "native") == (native is not None)


def ensure_dispatcher_locked(run_id: str, *, cwd: str = ".", environment: Mapping[str, str] | None = None) -> int:
    """Hand run `run_id` to this PC's dispatcher while the caller owns the run lock, starting it (in `environment`,
    this process's own when None) when none serves on the active runtime; its pid. The run's queue records it
    (`dispatcher_pid`/`token`/`started`) until it drained the run (`dispatch`). One dispatcher takes every run, or two where only
    some go to the native one (`Hubs.native`)."""
    state = _state(run_id)
    if _dispatcher_matches(state):
        return state["dispatcher_pid"]

    wanted = _native_program(run_id)

    def hand(hubs: Hubs) -> Hubs:
        nonlocal handed_to
        failed = [hub for hub in hubs.taking() if hub.kind == "native" and hubs.runs.get(hub.token) and not _runs_still(hub)]
        if failed:   # what it left is found in each run's own queue (`revive_orphans`)
            hubs = hubs.model_copy(update={"native_failed": time.time(), "current": None if hubs.current in failed else hubs.current,
                                           "native": None if hubs.native in failed else hubs.native})
            log.warning("the native dispatcher ended with runs handed to it: the Python one takes them, and every run for %d s", NATIVE_ASIDE_SECONDS)
        native = None if hubs.native_aside() else wanted
        slot = "native" if native is not None and not switched("agent_native_dispatcher") else "current"
        hub: Hub | None = getattr(hubs, slot)
        if not _serving(hub, native):
            token = uuid.uuid4().hex
            interpreter = active_interpreter()
            # In a scope of its own, naming no run: it serves every run of this PC, never the one whose message started it.
            served = {name: value for name, value in (environment or os.environ).items() if name not in RUN_VARIABLES}
            kind, process = _start_hub(token, native, cwd=cwd, environment=served)
            hub = Hub(pid=process.pid, started=process_started(process.pid), token=token, interpreter=interpreter, kind=kind)
            hubs = _without_dead(hubs, token)
        handed_to = hub
        handed = hubs.runs.get(hub.token, ())
        return hubs.model_copy(update={slot: hub, "runs": {**hubs.runs, hub.token: handed if run_id in handed else (*handed, run_id)}})

    handed_to: Hub | None = None
    _hub_change(hand)
    hub = handed_to
    _set_dispatcher_locked(run_id, hub.pid, hub.token, hub.started, hub.program())
    return hub.pid


def _native_program(run_id: str | None = None) -> str | None:
    """The active runtime's program when it is the dispatcher to start for run `run_id` (None: whichever comes; `rust/front`, `hub
    serve`): asked for (`agent_native_dispatcher`, `native_for`) and held by that runtime; None: the Python one (`serve`)."""
    run = reg.get_run(run_id) if run_id is not None and native_somewhere("agent_native_dispatcher") else None
    if not native_here("agent_native_dispatcher", cwd=run.cwd if run is not None else None, run_id=run_id):
        return None
    # Circular layers: spawn_line imports run (its turns' inbox hook) and machine_agents, both of which import this module.
    from galaius.agents.spawn_line import native_program

    return program if (program := native_program()) is not None and answers(program, "hub", "serve") else None


def _native_hub(program: str, token: str) -> list[str]:
    """The command of the PC's native dispatcher `token` (`_native_program`)."""
    from galaius.agents.spawn_line import SpawnLine   # circular: `_native_program`

    return deciding.native_command(program, token, SpawnLine.here().gates().model_dump_json(), active_interpreter(), Ceiling.shared_score())


def _start_hub(token: str, native: str | None, *, cwd: str, environment: Mapping[str, str]) -> tuple[deciding.Kind, subprocess.Popen]:
    """The PC's dispatcher `token` started, and which: the program `native`, else this module's own (`serve`)."""
    options = {"cwd": cwd, "environment": environment, "contain": True, "shared": True}
    if native is not None:
        return "native", reg.start_detached(_native_hub(native, token), **options)
    return "python", reg.start_participant("galaius.agents.agent_queue", "--serve", token, **options)


def _drained_locked(run_id: str, token: str | None) -> None:
    """Run `run_id` is no longer the dispatcher `token`'s, while the caller owns the run lock: its queue stops naming it
    and it leaves the runs handed to it, both at once, so a message queued next hands it on again."""
    # Circular layers: spawn_line imports run (its turns' inbox hook) and machine_agents (the web's runs), which import this module.
    from galaius.agents.spawn_line import SpawnLine

    if _state(run_id).get("dispatcher_token") == token:
        _set_dispatcher_locked(run_id, None)
    SpawnLine.here().let_go(run_id)  # a turn it waited a place for will not start: its place is free
    if token is not None:
        _hub_change(lambda hubs: hubs.model_copy(update={"runs": {
            key: tuple(run for run in runs if key != token or run != run_id) for key, runs in hubs.runs.items()}}))


def serve(token: str, working: dict[str, threading.Thread] | None = None) -> None:
    """This PC's dispatcher `token` where the native one is not asked for (`_start_hub`): drains each run handed to it (`ensure_dispatcher_locked`), each in a thread of
    its own (`dispatch`; `working`: those a resumed one already started, `_resumed`). It ends once it has none left: at
    once when it is no longer the current one (a newer runtime's took over), else after `HUB_IDLE_SECONDS`, deciding
    under the state's lock, so a run handed to it meanwhile is never lost. While every thread only waits, it parks
    (`_park`)."""
    working = working if working is not None else {}
    idle_since = time.monotonic()
    while True:
        try:
            idle_since = _serve_once(token, working, idle_since)
            if idle_since is not None:
                _park(token, working)
        except (OSError, ValueError, RuntimeError) as error:
            # The runs it drains carry on in their threads: a failed read of the shared state ends none of them.
            log.warning("agent dispatcher %s: %s", token[:8], error)
        if idle_since is None:
            return
        time.sleep(_HUB_LOOK_SECONDS)


def _park(token: str, working: dict[str, threading.Thread]) -> None:
    """Hand this process to the native keeper once every thread has only waited for `HUB_IDLE_SECONDS` (`parking`),
    where the active runtime holds it; the keeper execs this dispatcher back (`--resume`). Asked at every look of
    `serve`: nothing is read until the threads are quiet."""
    with parking.PARKING.gate:
        quiet = parking.PARKING.kept(token, set(working), set(), after=HUB_IDLE_SECONDS)
    if quiet is None:
        return
    # Circular layers: spawn_line imports run (its turns' inbox hook) and machine_agents, both of which import this module.
    from galaius.agents.spawn_line import SpawnLine, native_program

    if (program := native_program()) is None:
        parking.PARKING.never()   # this runtime holds no keeper: it stays as it is
        return
    command = SpawnLine.here().keeper(program, quiet)
    with parking.PARKING.gate:
        raw = reg.shared_state_seen(HUB)
        handed = set(Hubs.model_validate_json(raw).runs.get(token, ())) if raw else set()
        if parking.PARKING.kept(token, set(working), handed, after=HUB_IDLE_SECONDS) == quiet:
            parking.PARKING.hand_over(quiet, command)


def _start(run_id: str, token: str, resumed: tuple[str, ContinuationHandle] | None = None) -> threading.Thread:
    # Not a daemon: the process ends only once each run it took is settled.
    thread = threading.Thread(target=dispatch, args=(run_id, token) if resumed is None else (run_id, token, resumed), name=f"dispatch-{run_id[:8]}")
    thread.start()
    return thread


def _resumed(kept: parking.Kept) -> dict[str, threading.Thread]:
    """The threads of a dispatcher taking itself back from its keeper: each kept turn waited on again, each queued run
    looking again for its place."""
    # Circular layers: run imports this module (its turns' inbox hook).
    from galaius.agents.run import adopt_continuation

    working = {turn.run_id: _start(turn.run_id, kept.token, (turn.item_id, adopt_continuation(turn))) for turn in kept.turns}
    return working | {run_id: _start(run_id, kept.token) for run_id in kept.queued}


def _serve_once(token: str, working: dict[str, threading.Thread], idle_since: float) -> float | None:
    """One look of the dispatcher `token` at the runs handed to it (`serve`), starting a thread for each new one;
    `working`, its threads by run, updated here. Its idle start from now on; None once it is to end."""
    for run_id in [run_id for run_id, thread in working.items() if not thread.is_alive()]:
        del working[run_id]

    def leave_when_done(hubs: Hubs) -> Hubs:
        current = hubs.current is not None and hubs.current.token == token
        if working or hubs.runs.get(token) or (current and time.monotonic() - idle_since < HUB_IDLE_SECONDS):
            return hubs
        return hubs.model_copy(update={"current": None if current else hubs.current,
                                       "runs": {key: runs for key, runs in hubs.runs.items() if key != token}})

    hubs = _hub_change(leave_when_done)
    if token not in hubs.runs and not working:
        return None
    handed = hubs.runs.get(token, ())
    for run_id in handed:
        if run_id not in working:
            working[run_id] = _start(run_id, token)
    return time.monotonic() if handed or working else idle_since


EXPIRED_ERROR = "expired: not delivered within {hours:g} h, nothing was about to start a turn of its run; an ended run is not woken for an old message, send it again if it still holds"
#: What an in-flight message reads past `reg.CUT_RESUME_WINDOW` once its turn is found to have begun: its run's own resume no longer comes.
TOO_OLD_TO_RESUME = "its turn was cut after it began, and it is too old for its run to resume by itself: « Continuer » continues it"


#: Where an agent's message that expired unread waits for the look that tells the run that sent it (`handback.tell_undelivered`).
UNDELIVERED = "undelivered-messages"
#: How long one waits there for a run to tell before it is dropped, and how many are kept.
UNDELIVERED_KEPT_SECONDS = 86400.0
UNDELIVERED_KEPT = 200


class Undelivered(BaseModel):
    """One message of run `sender` to run `run_id` that expired unread (`_expire_old_locked`), queued at `enqueued_at` and
    dropped at `expired_at` for `error`."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    message_id: str
    sender: str
    enqueued_at: float
    expired_at: float
    error: str = ""


def undelivered(raw: bytes | None) -> list[Undelivered]:
    """`UNDELIVERED` as written; an unreadable file, or entry, reads as none."""
    try:
        entries = json.loads(raw) if raw else []
    except ValueError:
        return []
    found = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            found.append(Undelivered.model_validate(entry))
        except ValueError:
            continue
    return found


def _note_undelivered(run_id: str, item: QueueItem, now: float, error: str) -> None:
    """Write down that `item`, a run's message to `run_id`, ended unread (expired, refused, given up): the next look tells who sent it. Called under
    `run_id`'s lock, as `CriticRounds.note` writes its own state under one."""
    with reg.shared_state(UNDELIVERED) as (raw, write, _keep):
        kept = [entry for entry in undelivered(raw) if reg.awake_since(entry.expired_at, now=now) <= UNDELIVERED_KEPT_SECONDS and entry.message_id != item.message_id]
        kept.append(Undelivered(run_id=run_id, message_id=item.message_id, sender=item.sender, enqueued_at=item.enqueued_at, expired_at=now, error=error))
        write(json.dumps([entry.model_dump() for entry in kept[-UNDELIVERED_KEPT:]]).encode())


def heard(message_id: str) -> None:
    """Its sender, still waiting on it, was just answered why message `message_id` ended unread: no look tells it a second time."""
    if any(entry.message_id == message_id for entry in undelivered(reg.shared_state_seen(UNDELIVERED))):
        with reg.shared_state(UNDELIVERED) as (raw, write, _keep):
            write(json.dumps([entry.model_dump() for entry in undelivered(raw) if entry.message_id != message_id]).encode())


def _unread_locked(run_id: str, item: QueueItem, error: str) -> None:
    """`item`, which no turn will read, is `failed` with `error`, and the run that sent it told so (`handback.tell_undelivered`), while the
    caller owns the run lock."""
    now = time.time()
    _replace_item_locked(run_id, item.id, state="failed", finished_at=now, error=error, waiting=None, waiting_since=None)
    if reg.get_run(item.sender) is not None:
        _note_undelivered(run_id, item, now, error)


def _expire_old_locked(run_id: str, now: float, bound: float) -> bool:
    """Every message of `run_id` still pending after `bound` seconds of this computer on (its queueing) is `failed` with `EXPIRED_ERROR`, while the
    caller owns the run lock: his own reads it as not delivered (`failed_items`) and a caller still waiting on it reads the
    failure (`messaging`). A person's is also logged and put in the run's transcript, where the CLI and the editor read it
    (`reg.note_error_locked`), its run read as failed when he wrote it within `reg.CUT_RESUME_WINDOW`; a run's is written down
    (`_note_undelivered`) and told to it at the same look (`handback.tell_undelivered`): 2026-12-10, a critic's verdict and a coordinator's message to an ended maker both expired
    and nobody was told.

    A message already in flight (`running`) is not this bound's: its run was cut with its process and comes back with the
    cut resume, inside `reg.CUT_RESUME_WINDOW`, which continues it (`dispatch` classifies what its turn did first, so what it
    acted on is not done twice). Past that window the run does not come back by itself: the attempt's events say whether the
    turn began (`replied`, said so) or not (`failed`, expired)."""
    hours, expired = bound / 3600, False
    for item in _items(_state(run_id)):
        # While this computer was on (`reg.awake_since`): switched off or asleep, nothing could start the turn that reads it. 2027-01-01:
        # after 29 h off, every message that waited was dropped as « expired after 29.1 h ».
        age = reg.awake_since(item.started_at or item.enqueued_at, now=now)
        if item.state == "pending" and age > bound:
            error = EXPIRED_ERROR.format(hours=hours)
        elif item.state == "running" and age > reg.CUT_RESUME_WINDOW:
            events = _attempt_events(run_id, item)
            if any(item.turn.accepts(event) or event.kind == "tool" for event in events):
                _replace_item_locked(run_id, item.id, state="replied", finished_at=now, waiting=None, waiting_since=None, attempt_token=None,
                                     error=TOO_OLD_TO_RESUME)
                continue
            error = EXPIRED_ERROR.format(hours=reg.CUT_RESUME_WINDOW / 3600)
        else:
            continue
        _replace_item_locked(run_id, item.id, state="failed", finished_at=now, waiting=None, waiting_since=None, attempt_token=None, error=error)
        expired = True
        log.warning("agent queue: message %s from %s to run %s not delivered, expired after %.1f h (%s)", item.message_id, item.sender, run_id, age / 3600, item.state)
        if item.sender == reg.PERSON_SENDER:
            said = f"Your message was not delivered: it waited {age / 3600:.1f} h with no running dispatcher. Send it again if it still holds."
            run = reg.get_run(run_id)
            if age <= reg.CUT_RESUME_WINDOW and run is not None and not run.process_running() and not reg.self_resuming(run):
                reg.fail_turn_locked(run_id, said, now=now)   # what he asked today failed: his conversation says so wherever it is listed
            else:
                reg.note_error_locked(run_id, said, now=now)
        elif reg.get_run(item.sender) is not None:
            _note_undelivered(run_id, item, now, error)
    return expired


def _carried(run_id: str, item: QueueItem) -> tuple[QueueState, str] | None:
    """What became of `item`, `handed` to the runs that took over from `run_id`: `replied` once one of them read it, `pending` when
    the last ended or went without reading it; None while it waits in line or works. Called under no run's lock."""
    from galaius.agents.catalog import relations   # noqa: PLC0415 — circular: relations reads this module's items

    carriers = relations.handled_by(run_id)[1:]
    for carrier in carriers:
        sent = next((other for other in items_seen(carrier) if other.message_id == item.message_id), None)
        if sent is not None:   # sent on to a run already on record: its own queue says
            if sent.state in ("replied", "uncertain"):
                return "replied", f"read by run {carrier[:8]}, which took over"
            return None if sent.state in (*ACTIVE, "handed") else (sent.state, sent.error)
    for carrier in carriers:   # held in no queue: in the brief of the run that spoke
        if reg.raw_events_path(carrier).exists() and reg.model_spoke_in(carrier):
            return "replied", f"read by run {carrier[:8]}, which took over"
    if carriers and reg.in_line(carriers[-1]):
        return None
    last = reg.get_run(carriers[-1]) if carriers else None
    if last is not None and (last.working() or reg.self_resuming(last)):
        return None
    return "pending", "the run that took over ended before it read it"


def _settle_handed(run_id: str) -> None:
    """Settle each `handed` message of `run_id` whose carrier read it, or ended without (`_carried`): owed again then, at most
    `LIMIT_FALLBACKS` times, `failed` with the reason past that."""
    for item in [item for item in items_seen(run_id) if item.state == "handed"]:
        if (became := _carried(run_id, item)) is None:
            continue
        state, said = became
        with reg.record_lock(run_id):
            if (now := item_locked(run_id, item.id)) is None or now.state != "handed":
                continue
            if state == "pending" and item.fallbacks < LIMIT_FALLBACKS:
                _replace_item_locked(run_id, item.id, state="pending", started_at=None, finished_at=None, raw_index=None, attempt_token=None,
                                     fallbacks=item.fallbacks + 1, error="")
            else:
                _replace_item_locked(run_id, item.id, state="failed" if state == "pending" else state, finished_at=time.time(), error=said)


def _taken_over(run: reg.AgentRun, item: QueueItem) -> bool:
    """Whether the run that took over from `run` is the one to read `item`: it waits in line, or is on record and `item` is no
    person's (his message to a run is that run's to answer)."""
    from galaius.agents.catalog import relations   # noqa: PLC0415 — circular: relations reads this module's items

    taker = relations.live(run.run_id)
    return taker != run.run_id and (reg.in_line(taker) or (item.sender != reg.PERSON_SENDER and reg.get_run(taker) is not None))


def _join_successor(run: reg.AgentRun, item: QueueItem, prompt: str) -> str | None:
    """`item`, a message `run` cannot take, given to the run that already took over from it, never to one more copy of the same work:
    added to its brief while it waits in line, else sent on to it from the same sender. That run's id; None when there is none, or it
    cannot take it either. Called under no run's lock. 2026-12-21: three messages to one cut run had made three copies of it."""
    from galaius.agents import messaging   # noqa: PLC0415 — circular: messaging and the line import this module
    from galaius.agents.catalog import relations   # noqa: PLC0415
    from galaius.agents.spawn_line import SpawnLine   # noqa: PLC0415

    taker = relations.live(run.run_id)
    if taker == run.run_id:
        return None
    if item.sender in reg.SYSTEM_SENDERS and relations.exists(taker):
        return taker   # this computer's own « go on »: the work goes on there already
    if SpawnLine.here().add_to_brief(taker, prompt):
        return taker
    sent = reg.message_for(run.run_id, item.message_id)
    if sent is None or reg.get_run(taker) is None:
        return None
    delivery = messaging.deliver_message(taker, sent.text, sender=item.sender, message_id=item.message_id, turn=item.turn, across_conversations=True)
    if delivery.state != "queued":
        log.warning("agent queue %s: message %s could not join run %s: %s", path(run.run_id), item.message_id, taker[:8], delivery.text[:300])
        return None
    return taker


def revive_orphans(*, expired: set[str] | None = None) -> list[str]:
    """Hand to a dispatcher again every run whose queue holds a message pending or in flight and whose dispatcher is gone: a
    power-off or a crash took it, and until the next message to that run nothing delivered what waited (2026-11-23: a tester's report
    to 3ef08f32 pending 7 h while the run read `done`, the owner's own message too). Only a message younger than
    `Config.agent_message_expiry_hours`: an older one expires (`_expire_old_locked`), since an ended run never starts by itself
    (2026-11-24: the first sweep woke 11 runs for messages pending since 10-26). The run reads `starting` meanwhile
    (`begin_resume_locked`) like any run coming back for a message. The run ids revived; a queue that cannot be read is left alone.
    `expired` gathers the runs a message to which expired here: the hand-back watch reads each again (`handback.EndWatch`) and
    tells who sent it (`handback.tell_undelivered`): 2026-12-05, a maker's question to its tester expired and the tester's verdict
    reached it 36 h later."""
    from galaius.agents.spawn_line import SpawnLine   # noqa: PLC0415 — circular: spawn_line imports run, which imports this module

    bound, line = Config().agent_message_expiry_hours * 3600, SpawnLine.here()
    revived: list[str] = []
    for queue_file in sorted(reg.agents_dir().glob(f"*{reg.QUEUE_SUFFIX}")):
        payload = reg._read_private(queue_file)
        run_id = queue_file.name.removesuffix(reg.QUEUE_SUFFIX)
        if payload is not None and b'"handed"' in payload:
            try:
                _settle_handed(run_id)
                payload = reg._read_private(queue_file)
            except (OSError, RuntimeError, ValueError, CorruptQueueStateError):
                log.warning("agent queue %s: could not settle what its successor carries", queue_file, exc_info=True)
        if payload is None or not any(f'"{state}"'.encode() in payload for state in ACTIVE):
            continue
        try:
            with reg.record_lock(run_id):
                state = _state(run_id)
                run = reg.get_run(run_id)
                if run is None or reg.held(run) or not any(item.state in ACTIVE for item in _items(state)):
                    continue   # held (its process may still end): what waits goes once it is held no more (`dispatch`)
                if _dispatcher_matches(state):
                    # Alive, yet it never brought the run's gone process back within the bound: its message expires all the same, or
                    # the run reads « coming back » (`resuming`) for as long as that dispatcher lives, never settled, resumed nor
                    # reported (2026-12-05: 03173abd's maker's message, a dispatcher alive 18 h that never started its turn).
                    # One whose turn waits in line, for a place or held (memory, a usage limit), is no such message: it starts when that
                    # clears, however long, and its sender is told (`report_slow`). 2026-12-24: messages dropped after
                    # 2 h, told « its dispatcher was gone », their turns waiting in a full line or held.
                    if not run.process_running() and not line.waits_in_line(run_id) and _expire_old_locked(run_id, time.time(), bound) and expired is not None:
                        expired.add(run_id)
                    continue
                if _expire_old_locked(run_id, time.time(), bound) and expired is not None:
                    expired.add(run_id)
                if not any(item.state in ACTIVE for item in _items(_state(run_id))):
                    continue
                reg.begin_resume_locked(run_id)
                ensure_dispatcher_locked(run_id, cwd=run.cwd or ".")
            revived.append(run_id)
        except (OSError, RuntimeError, ValueError, CorruptQueueStateError):
            log.warning("agent queue %s: could not hand its waiting message to a dispatcher", queue_file, exc_info=True)
    return revived


def _ask_held(run: reg.AgentRun, item: QueueItem) -> HeldSession:
    """`QueuedTurn.held_elsewhere` for the dispatcher, the run's record lock free (up to a minute on a CLI that does not
    answer, and that run's other writers go on). A check that failed is a refusal: the session may be held."""
    try:
        held = item.turn.held_elsewhere(run)
    except Exception as error:  # noqa: BLE001 - whatever it raised, starting a turn beside a held conversation is not the answer
        log.warning("agent queue %s: whether an editor holds the conversation of item %s is unknown", path(run.run_id), item.id, exc_info=True)
        return HeldSession(item_id=item.id, refused=error)
    return HeldSession(item_id=item.id) if held is None else HeldSession(item_id=item.id, editor=held[0], refused=held[1])


def _hand_over(held: HeldSession, run: reg.AgentRun, item: QueueItem, prompt: str) -> str | None:
    """`item` handed to the process holding its conversation (`QueuedTurn.hand_to`); None when it was, else why not."""
    try:
        if held.editor is None:
            raise held.refused
        item.turn.hand_to(held.editor, held.refused, run, prompt, item.message_id, item.sender)
    except Exception as error:  # noqa: BLE001 - as `_ask_held`
        log.warning("agent queue %s: item %s starts no turn beside the editor and was not handed to it: %s", path(run.run_id), item.id, error)
        return _safe_process_detail(str(error)) or type(error).__name__
    return None


def ensure_dispatcher(run_id: str, *, cwd: str = ".") -> int:
    with reg.record_lock(run_id):
        return ensure_dispatcher_locked(run_id, cwd=cwd)


def inbox_hook(run_id: str) -> str:
    """The command a turn of `run_id` runs after each of its tool calls (`galaius.inbox_hook`): it
    hands the turn every message sent to it meanwhile (`inject`). It runs after EVERY tool call, so
    where a POSIX shell runs it, the shell itself looks for a pending item in the queue file and
    starts Python only when there is one: nothing waiting costs a `grep`, never an interpreter."""
    command = reg.hook_command("galaius.inbox_hook", run_id, str(path(run_id)))
    if sys.platform == "win32":
        return command
    return f"if grep -qs {shlex.quote(PENDING_MARK)} {shlex.quote(str(path(run_id)))}; then exec {command}; fi"


def inject(run_id: str) -> list[str]:
    """Every message still pending for `run_id`, handed to the turn running now, each opening with
    who wrote it (`relations.heading`), then where the run stands (`relations.card`): each claimed as an attempt of that turn, anchored here, so
    the turn's own reply settles it (`dispatch` classifies it once the turn ends, as it does an
    attempt whose dispatcher died). What it says is never sent a second time; a message whose
    transcript entry is missing fails as `dispatch` fails it. A message its person took back that this turn read is
    said here too (`withdrawn_note_locked`), with nothing else pending."""
    said = []
    with reg.record_lock(run_id):
        run = reg.get_run(run_id)
        if run is None or not run.working():
            return []
        anchor = reg.raw_line_count(run_id)
        for item in _items(_state(run_id)):
            if item.state != "pending":
                continue
            if not item.turn.mid_turn:
                break  # a turn of its own once this one ends; what was sent after it waits behind it
            text = item.turn.prompt(run, item.message_id, mid_turn=True)
            if text is None:
                _unread_locked(run_id, item, "message transcript entry is missing")
                continue
            _replace_item_locked(run_id, item.id, state="running", started_at=time.time(), raw_index=anchor, attempt_token=uuid.uuid4().hex, error="", not_before=None)
            said.append((item, text))
    # The person's words first and where it stands last: hook context opening with the person's own heading is theirs
    # (`inbox_hook.NOTE`), and the agents' messages after it keep the order they came in.
    persons = HEADING.format(who=OPERATOR)
    with reg.record_lock(run_id):
        note = withdrawn_note_locked(run_id)   # one he took back, read by this turn: told at its next step
    if not said and not note:
        return []
    # After the messages: hook context opening with the person's own heading is theirs (`inbox_hook.NOTE`).
    # Where it stands is a role run's: a conversation continued from his editor is resumed as it was begun (`EditorTurn`).
    stands = [card(run, mid_turn=True)] if not said or any(item.turn.policed for item, _ in said) else []
    return [*sorted((text for _, text in said), key=lambda text: not text.startswith(persons)), *([note] if note else []), *stands]


#: What a turn has read of the messages sent to it: handed to that turn, or a turn opened on it.
READ: frozenset[QueueState] = frozenset({"running", "replied", "uncertain"})


def read_ids(run_id: str) -> list[str]:
    """The message ids (`QueueItem.message_id`) its agent has read (`READ`, or handed to a turn its provider never responded
    to), the latest read first."""
    read = [item for item in items_seen(run_id) if item.state in READ or item.error == NO_RESPONSE]
    return [item.message_id for item in sorted(read, key=lambda item: item.started_at or item.enqueued_at, reverse=True)]


#: What an item is settled with when its turn got no response from its provider and did nothing (`registry.no_response`): read by
#: that turn, still to answer. It is no message that never reached its agent (`failed_items`): the run's next turn answers it.
NO_RESPONSE = "the model did not respond"
#: How the id of a run's own « answer it now » opens (`MachineAgents.resume_paused`): it asks nothing by itself.
RETRY_ID = "no-response-"


def unanswered_locked(run_id: str) -> list[QueueItem]:
    """The messages of `run_id` no turn answered, oldest first, while the caller owns its lock: each opened a turn its provider
    never responded to (`NO_RESPONSE`), and no turn has replied since (`_answered_locked`)."""
    return [item for item in _items(_state(run_id)) if _still_asks(item)]


def _still_asks(item: QueueItem) -> bool:
    return item.state == "failed" and item.error == NO_RESPONSE and not item.message_id.startswith(RETRY_ID)


def _unanswered_words_locked(run: reg.AgentRun, opening: QueueItem) -> str | None:
    """What the turn `opening` starts reads ahead of its own message when the turn before it got no response: that it did nothing, and
    each message it left unanswered, whole; None: nothing is. One turn then answers them all. His same words sent again are said once."""
    words = {opening.message_id: said.text} if (said := reg.message_for(run.run_id, opening.message_id)) is not None else {}
    asked: list[str] = []
    for item in unanswered_locked(run.run_id):
        message = reg.message_for(run.run_id, item.message_id)
        if message is None or message.text in words.values() or not isinstance(item.turn, MessageTurn):
            continue
        words[item.message_id] = message.text
        asked.append("\n\n".join(part for part in (heading(message, run, mid_turn=False), item.turn.said(run, message)) if part))
    retry = opening.message_id.startswith(RETRY_ID)
    if run.task and reg.no_response(run) and not any(event.kind == "done" for event in reg.StreamReader(run.run_id)):
        # Its first brief, which no message carried, is unanswered too.
        asked.insert(0, reg.RunMedia.mentioned(run.task, tuple(reg.RunMedia.path(run.run_id, name) for name in run.media)))
    if retry:   # its own words are the line
        return "\n\n".join(asked) or None
    return "\n\n".join((reg.NO_RESPONSE_BRIEF, *asked, NEXT_MESSAGE)) if asked else None


#: What stands between the messages a turn takes up again and the one that opened it.
NEXT_MESSAGE = "And the message that came since, to answer in this same turn:"


def _answered_locked(run_id: str) -> None:
    """A turn of `run_id` replied, while the caller owns its lock: it answered what the turns before it left unanswered
    (`_unanswered_words_locked`), so none is answered again."""
    _rewrite_locked(run_id, _state(run_id), lambda item: item.model_copy(update={"state": "replied", "error": ""}) if _still_asks(item) else None)


def _superseded_locked(run_id: str, item: QueueItem) -> bool:
    """Whether `item`, this computer's own « answer it now », is let go for a message that came after it, while the caller owns the
    run lock: that message's turn takes the unanswered ones up (`_unanswered_words_locked`), so one turn answers all."""
    if not item.message_id.startswith(RETRY_ID) or not any(
            other.state == "pending" and other.id != item.id and isinstance(other.turn, MessageTurn) for other in _items(_state(run_id))):
        return False
    _replace_item_locked(run_id, item.id, state="cancelled", finished_at=time.time(), error="a later message's turn answers what it asked")
    return True


def failed_items(run_id: str) -> list[QueueItem]:
    """The person's messages its run could not open a turn for, or whose turn ended before it replied (`failed`), the
    latest first: what the web says was not delivered, and sends again ahead of his next message (`rearm_locked`). Never one its
    agent was handed and the model did not respond to (`NO_RESPONSE`)."""
    failed = [item for item in items_seen(run_id) if item.state == "failed" and item.sender == reg.PERSON_SENDER and item.error != NO_RESPONSE]
    return sorted(failed, key=lambda item: item.finished_at or item.enqueued_at, reverse=True)


def rearm_locked(run_id: str, message_id: str) -> QueueItem | None:
    """The person's failed message under `message_id` (`failed_items`) put back, pending, in its place in the queue, while
    the caller owns the run lock: its turn is tried again ahead of what was queued after it. None: no such item."""
    item = next((item for item in items_locked(run_id) if item.message_id == message_id and item.state == "failed"
                 and item.sender == reg.PERSON_SENDER), None)
    if item is None:
        return None
    return _replace_item_locked(run_id, item.id, state="pending", started_at=None, finished_at=None, raw_index=None, attempt_token=None,
                                attempts=0, fallbacks=0, not_before=None, waiting=None, waiting_since=None, error="")


#: What an item handed to the process of his editor is settled with (`dispatch`): no turn of its run read it.
KEPT_THERE = "kept for the conversation open in the editor"


def queue_kept(run_id: str, message_id: str, *, typed: bool, own: str) -> bool:
    """The message `message_id` of run `run_id`'s transcript, kept for his editor and unread as that editor closed, waits for a
    turn of the run like any message (`EditorTurn`, still held to « one writer » as its turn starts); its caller starts the
    dispatcher. Asked again, it is queued once. False: the run's queue is full."""
    with reg.record_lock(run_id):
        message = reg.message_for(run_id, message_id)
        if message is None:
            log.warning("run %s holds no message %s any more: nothing to open", run_id[:8], message_id)
            return True
        item = next((item for item in items_locked(run_id) if item.message_id == message_id), None)
        if item is None:   # it came while the editor held the session: kept at once, never queued
            sender = message.from_run or reg.PERSON_SENDER
            item = enqueue_locked(run_id, message_id=message_id, sender=sender, turn=EditorTurn(media=tuple(message.media), typed=typed, own=own))
        elif item.state == "replied" and item.error == KEPT_THERE:   # handed to that editor from the queue: back in its place
            item = _replace_item_locked(run_id, item.id, state="pending", started_at=None, finished_at=None, raw_index=None, attempt_token=None,
                                        attempts=0, fallbacks=0, not_before=None, waiting=None, waiting_since=None, error="")
    return item is not None


#: How long a dispatcher waits before trying a turn again whose pinned revision its service could not be reached for
#: (`CatalogOffline`): the link is back in seconds to minutes, and nothing is refused meanwhile.
SERVICE_POLL_SECONDS = 10.0
#: How long one turn may wait that way before the cause counts as no passing one and the item fails with it: a link that
#: never comes back (a wrong address, DNS) must say so rather than hold his message for ever.
SERVICE_WAIT_SECONDS = 30 * 60.0


def _fresh_policy(run: reg.AgentRun):
    # Circular layers: messaging imports this module (enqueue), and run imports it too (the inbox
    # hook); imported only in the detached child.
    from galaius.agents.messaging import policy_for_continuation, provider_for

    provider = provider_for(run.provider)
    _, criterion, model, reasoning = policy_for_continuation(run, provider)
    return provider, criterion, model, reasoning


def _attempt_events(run_id: str, item: QueueItem) -> list[AgentEvent]:
    """The events of the attempt `item` records (from its `raw_index` on, `reg.events_from`: read in the attempt's size,
    never the run's); none when it records none."""
    return [] if item.raw_index is None else reg.events_from(run_id, item.raw_index)


def _classify_attempt(item: QueueItem, attempt_events: list[AgentEvent]) -> tuple[AttemptState, str]:
    """Classify one persisted provider attempt from its events (`_attempt_events`) without treating exit as acceptance
    (`QueuedTurn.accepts`)."""
    if item.raw_index is None:
        return "uncertain", "resumed turn has no persisted attempt anchor; resend explicitly"
    accepted = any(item.turn.accepts(event) for event in attempt_events)
    terminal = next(
        (event for event in reversed(attempt_events) if event.kind in {"done", "error"}),
        None,
    )
    if terminal is not None and terminal.kind == "done" and accepted:
        return "replied", ""
    if terminal is not None:
        return "failed", item.turn.unaccepted
    return "uncertain", "resumed turn acceptance was not confirmed; resend explicitly"


def _said_line(said: AgentEvent | None) -> str:
    """An attempt's own last words as one line a reader can act on: the text of the event it ENDED on (its `error`, or
    the `done` carrying its result), newlines folded, text written for a program dropped (`readable`), credentials
    redacted and clipped (`_safe_process_detail`). "" when that event said nothing, or when the attempt ended on no
    event of its own — the exit code and the child's stderr are then all there is.

    A turn that died saying « Prompt is too long · automatic compaction failed » recorded « resumed provider exited 1 »
    alone, and a page reading that said the tool had stopped at once without a word (product-critic 2026-10-23, ~25
    items): what the provider itself said last outranks the number its CLI exited with.
    """
    if said is None or said.kind not in ("error", "done"):
        return ""
    words = readable(" ".join((said.text or "").split()))
    return _safe_process_detail(words) if words else ""


def _permanent(error: Exception) -> bool:
    """A resume refused for a reason waiting cannot change, so never tried again (`dispatch`): the policy's own no
    (`ModelUnavailable`: a provider switched off, no criterion, no definition, a permission this CLI refuses, no model
    clearing the criterion, the catalog refusing this computer's access), a coded refusal (`Refused`: a subscription
    refused or at its cap), a folder that cannot be put back (`FolderUnrecoverable`), a conversation that cannot start again (`CannotStartAgain`). A catalog request that failed
    otherwise (an HTTP 5xx) is a passing cause, whatever wraps it; every other error is tried again."""
    # Circular layers: run imports this module (its turns' inbox hook).
    from galaius.agents.run import ModelUnavailable
    from galaius.agents.gateway.own_chain import CannotStartAgain
    from galaius.agents.run_folder import FolderUnrecoverable

    chain: list[BaseException] = []
    cause: BaseException | None = error
    while cause is not None and cause not in chain:
        chain.append(cause)
        cause = cause.__cause__ or cause.__context__
    if any(isinstance(cause, CatalogConnectionError) and not isinstance(cause, CatalogAuthenticationError) for cause in chain):
        return False
    return isinstance(error, (ModelUnavailable, Refused, FolderUnrecoverable, CannotStartAgain))


def _no_model(error: Exception) -> bool:
    """A resume refused because no model could run it: its person is told (`held_card.note_refused`), for nothing starts it again."""
    # Circular layers, as above.
    from galaius.agents.run import NoModel
    return isinstance(error, NoModel)


def _again_locked(run_id: str, item: QueueItem, why: str) -> bool:
    """Put `item` back in the queue for another try once its pause (`RESUME_BACKOFF`) is over, while the caller owns the
    run lock; the run keeps reading at work (`registry.begin_resume_locked`). False once its tries are spent."""
    if item.attempts >= len(RESUME_BACKOFF):
        return False
    pause = RESUME_BACKOFF[item.attempts]
    _replace_item_locked(run_id, item.id, state="pending", started_at=None, raw_index=None, attempt_token=None, error="",
                         attempts=item.attempts + 1, not_before=time.time() + pause, waiting=None, waiting_since=None)
    reg.begin_resume_locked(run_id)
    log.warning("agent queue %s: item %s tried again in %g s (try %d of %d): %s", path(run_id), item.id, pause,
                item.attempts + 2, len(RESUME_BACKOFF) + 1, why)
    _hand_on_locked(run_id)
    return True


def _login_cut(run: "reg.AgentRun", said: str) -> bool:
    """Whether `said`, the last word of a turn of `run`, is its program saying its login was refused (`AgentProvider.cut_of`)."""
    program = PROVIDERS.get(run.provider)
    return program is not None and bool(said.strip()) and program.cut_of(said) is RunCut.login_lost


def _say_handover_locked(run: "reg.AgentRun", why: "walk.LeftWhy | None", provider: str, login: UUID | None) -> None:
    """The one line `run`'s conversation shows when its turn goes on on another login or program (`walk.handover_line`), while the
    caller owns its lock: never a silent move, never a « no answer » under his message."""
    if why is None:
        return
    try:
        reg.record_message_event_locked(from_run=reg.HANDOVER_SENDER, to_run=run.run_id, text=walk.handover_line(run, why, provider, login))
    except (OSError, ValueError) as error:
        log.warning("agent queue %s: its hand-over line was not written: %s", path(run.run_id), error)


def _fall_back_locked(run_id: str, item: QueueItem, run: "reg.AgentRun | None", refusal: str) -> bool:
    """A provider LIMIT refused the turn `item` before it answered or acted: the same turn is sent again at once, and its
    model is chosen anew with that refusal remembered (`quota.remember`: benched until the vendor's stated reset), so it runs
    on the next model, then the next login — never failed or parked for the reset (owner 2026-11-20 « We should NEVER stop the
    user request and instead use a fallback »). False once `LIMIT_FALLBACKS` are spent: no model of the run's logins answers.
    The caller owns the run lock."""
    if item.fallbacks >= LIMIT_FALLBACKS:
        return False
    if run is not None and quota.classify(refusal) is None and _login_cut(run, refusal):
        # Its login refused (expired, revoked): paused here as `registry.finish` pauses it, the same turn asked of his next login or
        # program at once (owner 2026-12-09 « there must be no ways to not be able to use the subscriptions »).
        quota.pause_login(run.provider, "login_lost", subscription=run.subscription_id, said=refusal)
        if walk.cannot_step(run):
            return False
    elif run is not None and (kind := quota.classify(refusal)) is not None:
        quota.remember(kind, run.provider, run.model, said=refusal, subscription=run.subscription_id, login=run.login)
        if walk.cannot_step(run):
            return False   # every unit of its table is shut, or the refusal shut none: never asked of the same one again, it ends saying what the vendor said
        if run.model:
            named = quota.Refusal.read(refusal, now=time.time())
            reg.note_fell_back_locked(run_id, reg.FellBack(model=run.model, pool=(named.pool or None) if named else None,
                                                           resets_at=named.reopens_at if named else None))
    _replace_item_locked(run_id, item.id, state="pending", started_at=None, raw_index=None, attempt_token=None, error="",
                         fallbacks=item.fallbacks + 1, not_before=time.time() + 1.0, waiting=None, waiting_since=None)
    reg.begin_resume_locked(run_id)
    log.warning("agent queue %s: item %s sent again on the next model (fallback %d of %d): %s", path(run_id), item.id,
                item.fallbacks + 1, LIMIT_FALLBACKS, refusal[:200])
    _hand_on_locked(run_id)
    return True


def _uncertain_locked(run_id: str, item: QueueItem, events: list[AgentEvent], error: str) -> tuple[AttemptState | None, str]:
    """What becomes of a turn whose dispatcher went away (a power-off) with no end recorded, while the caller owns the run lock:
    delivered once or reported, never left « uncertain » for someone to notice (some messages
    stayed so). One that answered or acted (`settle`'s own test: its tool calls would run twice) was taken: it is `replied`,
    the run's own resume continues it. One that did neither is sent again by the same tries as any turn that died saying nothing
    (`_again_locked`: state None, the item is pending again); once those are spent it `failed`, which its sender reads."""
    if any(item.turn.accepts(event) or event.kind == "tool" for event in events):
        return "replied", "its turn was cut after it began; the run's own resume continues it"
    if _again_locked(run_id, item, "its turn was cut before it answered or acted"):
        return None, ""
    return "failed", f"its turn was cut {len(RESUME_BACKOFF) + 1} times before it answered"


def _give_up_locked(run_id: str, item: QueueItem, error: str) -> None:
    """`item`, whose tries are spent, is `failed` with `error` and somebody hears it, while the caller owns the run lock: the run
    that sent it (`handback.tell_undelivered`), and whoever reads this one, which failed too unless its work is another run's now
    (2026-12-22 to 24: six messages to a run ended so, told to nobody)."""
    _unread_locked(run_id, item, error)
    run = reg.get_run(run_id)
    if run is not None and not run.process_running() and (item.sender == reg.PERSON_SENDER or run.taken_by is None):
        reg.fail_turn_locked(run_id, error)


def settle(run_id: str, item: QueueItem, code: int) -> None:
    """Record how the attempt `item` ended once its provider child exited with `code`: replied, failed or uncertain.
    One whose CLI exited non-zero is replied when its turn answered all the same; tried again (`_again_locked`) when it
    died having answered and done nothing; refused by a provider limit before it did anything, it is sent again at once on
    the next model (`_fall_back_locked`), failed only once none answers; else failed, and a child that died saying nothing fails the run's turn."""
    if _settle_unanswered(run_id, item):
        return
    events = _attempt_events(run_id, item)
    attempt_state, attempt_error = _classify_attempt(item, events)
    # A limit is the vendor's word on the result line, whatever the exit code (the CLI's recorded refusals all exit 1; a wrapper or a
    # CLI version that exits 0 on one must not leave it as the turn's reply).
    said = events[-1] if events else None
    limited = said is not None and said.kind == "error" and quota.classify(said.text) is not None
    if (code or limited) and attempt_state != "replied":
        # The provider's own last word in this attempt (a quota refusal, a vendor error, a compaction that failed)
        # outranks the exit code; a child that died saying nothing gets the exit code and its stderr as the run's last line.
        error = f"resumed provider exited {code}"
        if words := _said_line(said):
            error += f": {words}"
        elif detail := reg.read_stderr(run_id, 500):
            error += f": {_safe_process_detail(detail)}"
        stopped = code in (-signal.SIGTERM, 128 + signal.SIGTERM)
        # A turn that answered, or acted (a commit, a message, a deploy) before it died, is never sent again: its
        # tool calls would run twice.
        # (The provider's own refusal, a synthetic text or a `done` carrying it, is no answer.)
        answered = any((item.turn.accepts(event) and not (event.text and quota.classify(event.text) is not None)) or event.kind == "tool"
                       for event in events)
        if not limited and said is not None and said.kind == "error" and (cut := reg.get_run(run_id)) is not None and _login_cut(cut, said.text):
            limited = True   # a refused login is a refusal of that login like a limit: the same turn goes on elsewhere (`_fall_back_locked`)
        # Its provider went silent on a turn that had begun (one that had not is settled above): that turn's own failure, not sent again.
        silent = said is not None and said.kind == "error" and (ended := reg.get_run(run_id)) is not None and provider_for(ended.provider).gave_no_response(said.text)
        if limited and not (stopped or answered) and (refused := reg.get_run(run_id)) is not None:
            usage_asks.read_for_resume(refused, refused=True)   # outside the lock: the walk below judges every login read
        with reg.record_lock(run_id):
            current = item_locked(run_id, item.id)
            if current is None or current.state != "running":
                return
            if limited and not (stopped or answered) and _fall_back_locked(run_id, current, reg.get_run(run_id), said.text):
                return
            if not (stopped or answered or limited or silent) and _again_locked(run_id, current, error):
                return
            _replace_item_locked(run_id, item.id, state="failed", finished_at=time.time(), error=error)
            if not stopped and (said is None or said.kind != "error" or not said.text.strip()):
                reg.fail_turn_locked(run_id, error, exit_code=code)
            reg.end_resume_locked(run_id)
        return
    with reg.record_lock(run_id):
        current = item_locked(run_id, item.id)
        if current is not None and current.state == "running":
            _replace_item_locked(run_id, item.id, state=attempt_state, finished_at=time.time(), error=attempt_error)
            if attempt_state == "replied" and isinstance(item.turn, MessageTurn):
                _answered_locked(run_id)
        reg.end_resume_locked(run_id)


def _settle_unanswered(run_id: str, item: QueueItem) -> bool:
    """`item` settled as unanswered (`NO_RESPONSE`) when the turn it opened got no response from its provider and did nothing: the run
    is then a cut one, which comes back by itself (`registry.cut_resume`) or on the next message, its turn taking `item` up again;
    never sent again here, beside that. False: another ending, this one's own to settle."""
    run = reg.get_run(run_id)   # it still reads `starting` here, `item` in flight: its stream alone says how its turn ended, never its status
    if run is None or run.stopped_by is not None or run.held_at is not None or not reg.no_response(run):
        return False
    with reg.record_lock(run_id):
        current = item_locked(run_id, item.id)
        if current is not None and current.state == "running":
            _replace_item_locked(run_id, item.id, state="failed", finished_at=time.time(), error=NO_RESPONSE)
        reg.end_resume_locked(run_id)
    return True


def _hand_on_locked(run_id: str) -> None:
    """Make sure a dispatcher delivers what is queued for `run_id` again (the launcher that settled it may be no
    dispatcher: `galaius.agents.turns.followup`). One that cannot start leaves it pending, for the next sender or waiter."""
    run = reg.get_run(run_id)
    try:
        ensure_dispatcher_locked(run_id, cwd=(run.cwd if run is not None else None) or ".")
    except (OSError, RuntimeError, ValueError) as error:
        log.warning("agent queue %s: no dispatcher for the item sent again: %s", path(run_id), error)


def _free_resting(run_id: str) -> bool:
    """End the process `run_id` rests in (`reg.resting`: its answer given, only what it left running behind it keeps it up)
    when a message waits that no step of a turn will read there, so that message opens the next turn now instead of when
    those background commands end; that turn is told (`FREED_NOTE`). True when it ended one. Outside the run's lock."""
    run = reg.get_run(run_id)
    if run is None or reg.held(run) or not any(item.state == "pending" and _due(item) for item in items_seen(run_id)):
        return False
    if not (reg.resting(run) and reg.end_resting(run)):
        return False
    log.info("agent queue %s: its run rested on background commands with a message waiting: process %s ended", path(run_id), run.pid)
    _FREED.add(run_id)
    return True


def _files_as_read(run_id: str) -> dict[str, FileStamp | None]:
    """What a whole look at `run_id`'s next turn reads that another process writes: its queue, its record, the settings."""
    return {str(file): FileStamp.at(file) for file in (path(run_id), reg._record_path(run_id), UserConfig.PATH)}


def _rest_in_line(run_id: str, line: "SpawnLine", read: dict[str, FileStamp | None], seconds: float) -> None:
    """`run_id`'s turn, held for a place alone, asleep until it is worth a whole look again (`dispatch`: the model table it walks,
    the logins, its record): once `line` says its place came (`SpawnLine.still_waits`, asked every `seconds`) or one of its files is
    no longer the one that look `read` (`_files_as_read`), and every `WHOLE_LOOK_SECONDS` all the same. 2026-12-23: the whole look
    every `seconds` held an eighth of a core per waiting turn, for as long as it waited."""
    until = time.monotonic() + WHOLE_LOOK_SECONDS
    while True:
        parking.PARKING.rest(run_id, seconds)
        if time.monotonic() >= until or _files_as_read(run_id) != read or not line.still_waits(run_id):
            return


def _settled(run_id: str, claimed: QueueItem | None, lifecycle: ContinuationHandle) -> None:
    """Wait for the turn `lifecycle` runs for item `claimed`, parkable meanwhile (`parking`), then settle it (`_settle_ended`)."""
    if claimed is not None:
        with suppress(ValueError):   # its error output already closed: the turn ended
            parking.PARKING.running(parking.Turn(run_id=run_id, item_id=claimed.id, pid=lifecycle.process.pid, raw_index=lifecycle.raw_index,
                                                 lifecycle_token=lifecycle.lifecycle_token, stderr_fd=lifecycle.stderr_file.fileno()),
                                    ended=lifecycle.completed.is_set)
    # A turn that answered and stays up for what it left running reads nothing queued behind it: ended for the next one.
    while not lifecycle.completed.wait(_WORKING_PAUSE_SECONDS):
        with suppress(OSError, ValueError):
            _free_resting(run_id)
    _settle_ended(run_id, claimed, lifecycle.wait())


def _settle_ended(run_id: str, claimed: QueueItem | None, code: int) -> None:
    """What became of `claimed`, its turn ended with `code`; None: its item left the queue meanwhile, so only the run's resume ends."""
    if claimed is not None:
        settle(run_id, claimed, code)
    else:
        with reg.record_lock(run_id):
            reg.end_resume_locked(run_id)


def dispatch(run_id: str, dispatcher_token: str | None = None, resumed: tuple[str, ContinuationHandle] | None = None) -> None:
    """Drain one run serially (a thread of the dispatcher `dispatcher_token`, `serve`); safe to call again after a
    dispatcher crash. `resumed`: the item (its id) and turn this process kept while parked, waited on first."""
    if resumed is not None:
        item_id, lifecycle = resumed
        try:
            _settled(run_id, item(run_id, item_id), lifecycle)
        except BaseException:
            _let_go(run_id, dispatcher_token)
            raise
    while (rest := look(run_id, dispatcher_token)).kind != "drained":
        try:
            rest.here()
        except BaseException:
            _let_go(run_id, dispatcher_token)
            raise


def _let_go(run_id: str, dispatcher_token: str | None) -> None:
    """The run its look ended by an error for: drained under the lock where one found nothing left, let go here."""
    with reg.record_lock(run_id):
        _drained_locked(run_id, dispatcher_token)


def look(run_id: str, dispatcher_token: str | None = None) -> Rest:
    """What run `run_id` needs now, done: its next turn started, an ended one's messages settled, its work handed on, until
    all that is left is to wait. What for."""
    try:
        held: HeldSession | None = None
        move: RevisionMove | None = None
        while True:
            known, held = held, None   # what the pass before asked is for this one alone: asked again before any later turn
            ask: tuple[reg.AgentRun, QueueItem] | None = None   # likewise asked after the lock (`_ask_held`), before the item is claimed
            recover: tuple[QueueItem, reg.AgentRun] | None = None
            handoff: tuple[QueueItem, reg.AgentRun, str] | None = None   # made after the lock (`fallback.hand_on`: the spawn takes it)
            handed_to: tuple["walk.LeftWhy | None", str, UUID | None] = (None, "", None)   # why and where it goes, said once the successor took it
            working = rests = False   # its turn runs in a process this dispatcher does not wait on: looked at after the lock (`_free_resting`)
            faulted: tuple[QueueItem, reg.AgentRun, str, Exception] | None = None   # likewise (`fallback.relaunch_fresh`)
            pause, nap = _POLL_SECONDS, 0.0
            rest: Rest | None = None   # what it waits for when no turn starts; None: another look after `pause`
            if known is None and (stopped := reg.get_run(run_id)) is not None and not stopped.working():
                usage_asks.read_for_resume(stopped)   # outside every lock: it may ask the server and a program
                opens = next((item for item in items_seen(run_id) if item.state == "pending"), None)
                move = opens.move(stopped) if opens is not None else None   # before the lock too: it reads the kept catalog
            with reg.record_lock(run_id):
                state = _state(run_id)
                queued_items = _items(state)
                pending = next((item for item in queued_items if item.state == "pending"), None)
                running = next((item for item in queued_items if item.state == "running"), None)
                run = reg.get_run(run_id)
                if pending is None and running is None:
                    _drained_locked(run_id, dispatcher_token)
                    return DRAINED
                if run is None:
                    cancel_pending_locked(run_id)
                    return DRAINED
                if running is None and not run.working() and reg.held(run):
                    # A stop holds it: what waits is delivered once a person releases it (`messaging`), by the
                    # dispatcher his message hands it to. Another account's: once that account is back (`revive_orphans`).
                    _drained_locked(run_id, dispatcher_token)
                    return DRAINED
                if run.working():
                    item, pause, working = None, _WORKING_PAUSE_SECONDS, True
                    rests = pending is not None
                elif running is not None:
                    # The previous dispatcher may have died after the provider child finished but
                    # before it could persist the item's terminal state. Inspect the transcript
                    # before replaying the message.
                    recover = (running, run)
                    item = None
                elif _superseded_locked(run_id, pending):
                    continue
                elif not _due(pending):
                    # Its pause before the next try (`RESUME_BACKOFF`); the run reads at work meanwhile (`_again_locked`).
                    item, pause = None, max(pending.not_before - time.time(), _POLL_SECONDS)
                else:
                    # Circular layers: spawn_line imports run (its turns' inbox hook) and machine_agents (the web's runs),
                    # both of which import this module.
                    from galaius.agents.spawn_line import POLL_SECONDS, SpawnLine
                    from galaius.machine.agents import continues_in_place

                    # His message is this PC's from now: the run reads at work through its wait for a place or for the
                    # service and every try, until its turn starts or its last try fails.
                    step = walk.open_for(run)   # where the table's first unit that can run is: its login, before the turn is begun
                    left = walk.left_why(run, step) if step is not None else None
                    if step is not None and step.unit.provider == run.provider:
                        before = run
                        run = reg.carry_to(run, step.unit.login)
                        if run.subscription_id != before.subscription_id:
                            _say_handover_locked(before, left, step.unit.provider, step.unit.login)
                    run = reg.begin_resume_locked(run_id) or run
                    if step is not None and (fell := walk.fell_from(run, step)) is not None:
                        reg.note_fell_back_locked(run_id, fell)   # the run says which model a limit kept from this turn
                    # A turn the table moves to another program starts none here: its successor takes a place of its own, and what holds this
                    # run's login (the window that shut it) holds nothing of it (an automatic resume waited on that hold for ever).
                    # Nor does one another run took over from: its work goes on there, never twice (`_join_successor`).
                    moves = step is not None and step.unit.provider != run.provider and run_id not in _HANDOFF_REFUSED
                    moving = isinstance(pending.turn, MessageTurn) and (moves or _taken_over(run, pending))
                    # A resumed turn is a run at work like a spawn: it waits for a place on this computer.
                    line = SpawnLine.here()
                    with nullcontext(True) if moving else line.resuming(run) as admitted:
                        pause = _POLL_SECONDS if admitted else POLL_SECONDS
                        if not admitted:
                            read = _files_as_read(run_id)
                            rest = Rest(kind="line", read=read, here=functools.partial(_rest_in_line, run_id, line, read, pause)
                                        if line.waits_only_for_a_place(run_id) else functools.partial(time.sleep, pause))
                        if admitted and continues_in_place(run) and (known is None or known.item_id != pending.id):
                            ask = (run, pending)
                        item = claim_next_locked(run_id) if admitted and ask is None else None
                        if item is not None:
                            prompt = item.turn.prompt(run, item.message_id)
                            # Handed to his editor, it is read under its sender's heading: what this run is owed is no word of
                            # theirs, and waits for its own next turn.
                            owes = prompt is not None and isinstance(item.turn, MessageTurn) and (known is None or known.refused is None)
                            if owes and (note := withdrawn_note_locked(run_id)):
                                prompt = f"{note}\n\n{prompt}"
                            if owes and (unanswered := _unanswered_words_locked(run, item)):
                                prompt = f"{prompt}\n\n{unanswered}" if item.message_id.startswith(RETRY_ID) else f"{unanswered}\n\n{prompt}"
                            if owes and run_id in _FREED:
                                _FREED.discard(run_id)
                                prompt = f"{FREED_NOTE}\n\n{prompt}"
                            if prompt is None:
                                _unread_locked(run_id, item, "message transcript entry is missing")
                                reg.end_resume_locked(run_id)
                                item = None
                            elif known is not None and known.refused is not None:
                                # Another process holds its conversation (his editor): handed to that process, no turn
                                # started here — or, where that could not be done, failed with the reason; never beside it.
                                why = _hand_over(known, run, item, prompt)
                                _replace_item_locked(run_id, item.id, state="replied" if why is None else "failed", finished_at=time.time(),
                                                     error=KEPT_THERE if why is None else why,
                                                     waiting=None, waiting_since=None)
                                reg.end_resume_locked(run_id)
                                item = None
                            elif moving:
                                # The table's first unit that can run is another program's: it takes the conversation on (`fallback`).
                                handoff, item = (item, run, prompt), None
                                handed_to = (left, step.unit.provider, step.unit.login) if step is not None else handed_to
                            else:
                                try:
                                    run = item.begin_locked(run, move)
                                    lifecycle = item.turn.launch(run, prompt, raw_index=item.raw_index or 0)
                                    if item.waiting is not None:   # it waited for the service: its turn started now
                                        item = _replace_item_locked(run_id, item.id, waiting=None, waiting_since=None) or item
                                except CatalogOffline as offline:
                                    # This computer's link to the Galaius service is down, so the run's pinned revision
                                    # cannot be read JUST NOW: his message keeps its place and this dispatcher tries it
                                    # again (a link outage of some minutes refused what its person wrote). Past
                                    # `SERVICE_WAIT_SECONDS` of it the cause is no longer a passing one: the item fails
                                    # with what the service said, so nothing waits for ever (code-reviewer r1 S4).
                                    since = item.waiting_since or time.time()
                                    if time.time() - since >= SERVICE_WAIT_SECONDS:
                                        detail = _safe_process_detail(str(offline))
                                        _unread_locked(run_id, item, detail)
                                        reg.fail_turn_locked(run_id, f"resume refused: {detail}")
                                        item = None
                                    else:
                                        log.info("agent queue %s: waiting for the Galaius service before the turn: %s", path(run_id), offline)
                                        _replace_item_locked(run_id, item.id, state="pending", started_at=None, attempt_token=None,
                                                             waiting="service", waiting_since=since)
                                        item, pause = None, SERVICE_POLL_SECONDS
                                        nap = pause   # asked no sooner, whatever comes
                                except Exception as error:
                                    detail = _safe_process_detail(str(error))
                                    if fallback.code_fault(error) and type(item.turn) is MessageTurn and run.kind == "process":
                                        # A bug of this computer's own code: waiting never changes it, the same resume would raise
                                        # again. A fresh run of the role takes the message at once, after the lock.
                                        log.error("agent queue %s: item %s resume raised %s: %s", path(run_id), item.id, type(error).__name__,
                                                  error, exc_info=error)
                                        faulted = (item, run, prompt, error)
                                    # Tried again by this PC after a pause, unless waiting cannot change it (`_permanent`).
                                    # Its tries spent, the run itself reads failed, with the reason: a message to an ended
                                    # run whose resume cannot start otherwise leaves it "done" and its sender watching a
                                    # message "delivered" forever.
                                    elif _permanent(error) or not _again_locked(run_id, item, f"resume refused: {detail}"):
                                        _unread_locked(run_id, item, detail)
                                        reg.fail_turn_locked(run_id, f"resume refused: {detail}")
                                        if _no_model(error):
                                            held_card.note_refused(run_id)
                                    item = None
            if ask is not None:
                held = _ask_held(*ask)
                continue
            if handoff is not None:
                handed, stopped, waiting_message = handoff
                joined, unjoined = None, ""
                try:
                    joined = _join_successor(stopped, handed, waiting_message)
                except Exception as error:  # noqa: BLE001 - tried again, then said: it ended this thread, the message left as in flight
                    log.exception("agent queue %s: item %s could not be given to the run that took over", path(run_id), handed.id)
                    unjoined = f"{type(error).__name__}: {_safe_process_detail(str(error))}"
                # Taken over by a run that cannot be messaged yet (its session is starting): tried again, never one more copy of the work.
                taken = joined is None and _taken_over(stopped, handed)
                successor = joined if joined is not None or taken else fallback.hand_on(stopped, waiting_message)
                with reg.record_lock(run_id):
                    if successor is not None:
                        if joined is None:
                            _say_handover_locked(stopped, *handed_to)
                        _replace_item_locked(run_id, handed.id, state="handed", error=f"carried by run {successor[:8]}, which took over")
                    elif taken:
                        why = "the run that took over from it could not be reached" + (f": {unjoined}" if unjoined else "")
                        if not _again_locked(run_id, handed, why):
                            _give_up_locked(run_id, handed, why)
                    else:
                        if not _taken_over(stopped, handed):   # taken over meanwhile: its next look joins that run
                            _HANDOFF_REFUSED.add(run_id)   # its turn is asked of its own provider after all: the vendor is the one that knows
                        _replace_item_locked(run_id, handed.id, state="pending", started_at=None, raw_index=None, attempt_token=None, error="")
                    reg.end_resume_locked(run_id)
                continue
            if faulted is not None:
                stuck, stuck_run, said, fault = faulted
                successor = _join_successor(stuck_run, stuck, said) or fallback.relaunch_fresh(stuck_run, said, fault)
                with reg.record_lock(run_id):
                    if successor is not None:
                        _replace_item_locked(run_id, stuck.id, state="handed", waiting=None, waiting_since=None,
                                             error=f"carried by run {successor[:8]}: its resume raised {type(fault).__name__}")
                    else:   # no fresh run could start either: the run reads failed with the reason, its sender told
                        detail = _safe_process_detail(str(fault))
                        _unread_locked(run_id, stuck, detail)
                        reg.fail_turn_locked(run_id, f"resume refused: {detail}")
                    reg.end_resume_locked(run_id)
                continue
            if recover is not None:
                recovered_item, _ = recover
                if _settle_unanswered(run_id, recovered_item):
                    continue
                recovered_events = _attempt_events(run_id, recovered_item)
                attempt_state, attempt_error = _classify_attempt(recovered_item, recovered_events)
                with reg.record_lock(run_id):
                    current = item_locked(run_id, recovered_item.id)
                    if current is not None and current.state == "running":
                        if cut := attempt_state == "uncertain":
                            attempt_state, attempt_error = _uncertain_locked(run_id, current, recovered_events, attempt_error)
                        if cut and attempt_state == "failed":
                            _give_up_locked(run_id, current, attempt_error)
                        elif attempt_state is not None:
                            _replace_item_locked(
                                run_id, current.id, state=attempt_state,
                                finished_at=time.time(), error=attempt_error,
                            )
                            if attempt_state == "replied" and isinstance(current.turn, MessageTurn):
                                _answered_locked(run_id)
                    if attempt_state is not None:
                        reg.end_resume_locked(run_id)
                continue
            if rests:
                with suppress(OSError, ValueError):
                    if _free_resting(run_id):
                        pause = _POLL_SECONDS
            if item is None:
                if rest is None and not working and pause <= _POLL_SECONDS:
                    time.sleep(pause)
                    continue
                return rest or Rest.later(pause, "working" if working else "later", nap=max(_WORKING_PAUSE_SECONDS, nap))
            return Rest(kind="turn", here=functools.partial(_settled, run_id, item, lifecycle),
                        turn=Turn(run_id=run_id, item_id=item.id, pid=lifecycle.process.pid, raw_index=lifecycle.raw_index,
                                  lifecycle_token=lifecycle.lifecycle_token))
    except BaseException:
        _let_go(run_id, dispatcher_token)
        raise


#: What a look at a run with nothing left to deliver answers.
DRAINED = Rest(kind="drained")


def decide(ask: Ask) -> Answer:
    """What the native dispatcher asks of one run (`deciding`), done here and answered: the look its thread would take in `serve`."""
    # Circular layers: spawn_line and run import this module.
    from galaius.agents.run import ended_continuation
    from galaius.agents.spawn_line import SpawnLine

    for noted, name in _CARRIED:
        (noted.add if name in ask.carry else noted.discard)(ask.run_id)
    try:
        if ask.kind == "free":
            _free_resting(ask.run_id)
            rest = None
        else:
            if ask.kind == "ended" and ask.turn is not None:
                lifecycle = ended_continuation(ask.turn, ask.code, ask.stderr)
                _settle_ended(ask.run_id, item(ask.run_id, ask.turn.item_id), lifecycle.wait())
            rest = look(ask.run_id, ask.token)
    except Exception:  # noqa: BLE001 - one run's look never ends the others': that run is let go, as its thread's end lets it go
        log.exception("agent queue %s: its look ended by an error", path(ask.run_id))
        rest = DRAINED
    return Answer(run_id=ask.run_id, rest=rest, carry=tuple(name for noted, name in _CARRIED if ask.run_id in noted),
                  gates=SpawnLine.here().gates().model_dump(mode="json"))


#: What one look at a run leaves for its next, whichever decider takes it (`Answer.carry`).
_CARRIED = ((_HANDOFF_REFUSED, "handoff_refused"), (_FREED, "freed"))


def _start_again(run_id: str, item_id: str) -> QueueItem | None:
    """A dispatcher started for `run_id`, whose own is gone; when none can, item `item_id` settled with the reason, else None."""
    try:
        ensure_dispatcher(run_id)
    except (reg.RecordBusy, CorruptQueueStateError):
        raise
    except (OSError, RuntimeError, ValueError) as error:
        return _not_taken(run_id, item_id, f"dispatcher recovery failed: {str(error)[:400]}", "dispatcher recovery failed; resend explicitly")
    return None


def _not_taken(run_id: str, item_id: str, unread: str, cut: str) -> QueueItem | None:
    """Item `item_id` settled where no dispatcher takes it: `failed` as `unread` while pending, `uncertain` as `cut` once in flight."""
    with reg.record_lock(run_id):
        found = item_locked(run_id, item_id)
        if found is None or found.state not in ACTIVE:
            return found
        state, error = ("failed", unread) if found.state == "pending" else ("uncertain", cut)
        return mark_locked(run_id, item_id, state, error=error)


async def _with_its_lock(write: Callable[[str, str], QueueItem | None], run_id: str, item_id: str) -> QueueItem | None:
    """`write` on a worker thread, its waits for the run's record lock bounded (`reg.RecordBusy`)."""
    with reg.lock_patience(_DISPATCHER_RECOVERY_TIMEOUT):
        return await asyncio.to_thread(write, run_id, item_id)


async def wait_for_item(run_id: str, item_id: str) -> QueueItem | None:
    """Item `item_id` once nothing more comes of it (None: it is gone). It only watches (`items_seen`): the tool server waits here in the
    one loop that serves every agent of this computer, and a record lock another process holds stopped them all (2026-12-24, 62 s); what
    takes the lock, a dispatcher started again, does on a thread."""
    lost_at: float | None = None
    asked = False
    while True:
        current = next((found for found in items_seen(run_id) if found.id == item_id), None)
        if current is not None and _still_asks(current) and (run := reg.get_run(run_id)) is not None and (
                run.status in ("starting", "running", "waiting") or reg.self_resuming(run)):
            await asyncio.sleep(1.0)   # the model did not respond, and this computer asks it again: no answer to give yet
            continue
        if current is None or current.state not in ACTIVE:
            return current
        try:
            if _dispatcher_matches(_state(run_id)):
                lost_at, asked = None, False
            else:
                lost_at = time.monotonic() if lost_at is None else lost_at
                if not asked:
                    if (settled := await _with_its_lock(_start_again, run_id, item_id)) is not None:
                        return settled
                    asked = True
                elif time.monotonic() - lost_at >= _DISPATCHER_RECOVERY_TIMEOUT:
                    return await _with_its_lock(lambda *of: _not_taken(*of, "dispatcher did not claim delivery; resend explicitly",
                                                                       "dispatcher did not finish delivery; resend explicitly"), run_id, item_id)
        except reg.RecordBusy:   # whoever holds the record may be starting its turn: looked at again
            log.info("agent queue %s: its record is held, its dispatcher asked again at the next look", path(run_id))
        await asyncio.sleep(_POLL_SECONDS)


def main() -> None:
    if len(sys.argv) in {3, 5} and sys.argv[1] == "--serve" and (len(sys.argv) == 3 or sys.argv[3] == "--resume"):
        Caller.serve_none()   # it serves every run of the PC, never as the run whose message started it
        # Started by a galaius older than the active runtime, which knows this module alone: the native one takes its place, unless it
        # was set aside (said once whoever started this one let the state's lock go).
        if len(sys.argv) == 3 and (native := _native_program()) is not None and not _hub_change(lambda hubs: hubs).native_aside():
            command = _native_hub(native, sys.argv[2])
            os.execv(command[0], command)
        Ceiling.keep_shared()  # every run's messages and resumed turns go through this process
        RuntimeStore.default().register(Runtime.own(), os.getpid())  # a run can outlive an upgrade: its runtime stays until it ends
        SparedMemory.keep()  # a thread per run: its own arena each would keep every run's peak
        serve(sys.argv[2], _resumed(parking.Kept.model_validate_json(sys.argv[4])) if len(sys.argv) == 5 else None)
        return
    if len(sys.argv) == 2 and sys.argv[1] == "--decide":
        host = Host.taking_streams()
        Caller.serve_none()   # as `--serve`
        RuntimeStore.default().register(Runtime.own(), Host.holder())  # the dispatcher starts its next deciders here: it stays until that ends
        share_malloc_arenas()
        host.serve(decide)
        return
    if len(sys.argv) in {3, 4} and sys.argv[1] == "--dispatch":
        # What a galaius that predates `serve`, still running on this PC (an MCP server started before an upgrade),
        # starts on the active runtime for one run: it drains that run alone, as it expects. Goes once no runtime
        # registered on a PC predates `serve` (`RuntimeStore`).
        RuntimeStore.default().register(Runtime.own(), os.getpid())
        dispatch(sys.argv[2], sys.argv[3] if len(sys.argv) == 4 else None)
        return
    if len(sys.argv) == 3 and sys.argv[1] == "--inject":
        if said := inject(sys.argv[2]):
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n\n---\n\n".join(said)}}), flush=True)
            DirectorsThread.told(sys.argv[2])
        return
    raise SystemExit("usage: python -m galaius.agents.agent_queue --serve TOKEN [--resume STATE] | --decide | --dispatch RUN_ID [TOKEN] | --inject RUN_ID")


if __name__ == "__main__":
    # Through the module every other one imports, never this second copy of it: its `MessageTurn` is no turn of theirs. 2026-12-21
    # to 24: every message sent on to a run that had taken over was refused by `QueueItem` there, and ended its thread.
    from galaius.agents.agent_queue import main as served
    served()
