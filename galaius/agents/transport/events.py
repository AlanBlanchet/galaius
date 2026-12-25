"""One normalised event shape across every agent provider.

Each vendor CLI streams its own JSON dialect; supervisor and dashboard must not learn all of
them. Providers translate into :class:`AgentEvent`, so a Claude run and a Codex run render
identically, and a new provider costs one adapter, not a new UI.

Unrecognised line becomes ``kind="other"`` rather than dropped — a vendor adding an event type
must never make a run look idle.
"""

from collections import deque
from collections.abc import Iterable, Iterator, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, ClassVar, Literal, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from galaius_core import CompactionTrigger, ContextGauge, HandedFile, TokenCounts, UsageWindow

from galaius.usage_dialects import CountedTokens, OlderTokens


EventKind = Literal[
    "started",     # session is up (id, cwd, tools known)
    "text",        # the agent said something
    "thinking",    # model's own reasoning, kept distinct so a reader can fold it away
    "partial",     # a text block still being written: its text so far (cumulative); its `text` event follows and replaces it
    "tool",        # agent used a tool — the live "what is it doing" line
    "tool_result", # what that tool gave back
    "message",     # one agent addressing another — the edge in a sequence/graph view
    "rate_limit",  # the account's pooled limit spoke; a run can die here
    "done",        # terminal: carries the run's cost and token totals
    "error",       # terminal: it failed
    "prompt",      # what was asked OF the agent — the other half of the conversation
    "check",       # the harness's own end-of-turn review (a Stop hook block), never the operator
    "injected",    # other text the harness put in the agent's input (image note, compaction summary)
    "spawn",       # this agent started a subagent — the team growing a branch
    "interaction", # a provider needs typed human input
    "interaction_resolved", # typed human input was returned to the provider
    "cancelled",   # a turn was interrupted and acknowledged
    "compacted",   # the provider replaced the conversation so far with a summary of it
    "other",       # recognised as valid, not specially handled — never silently dropped
]

class RunCut(StrEnum):
    """What cut a turn short from outside its work, as its program said it (`AgentProvider.cut_of`, on its `error`
    event): each names the moment its runs come back, every run of a tree it cut then resuming by itself
    (`registry.cut_resume`, which also resumes a process cut no program words). An ending none names is the run's own
    failure: « Continuer » alone resumes it."""

    #: Its program's login expired, was revoked or switched to another account: back once signed in again.
    login_lost = "login_lost"
    #: Its provider's usage window refused the turn: back at the reset it named.
    usage_limit = "usage_limit"
    #: Its program could not reach its provider's API at all (DNS, connect, the connection dropped): the vendor said
    #: nothing about the turn, so this is no answer — back after a bounded backoff (`registry.network_resume_at`).
    network_lost = "network_lost"
    #: Its provider's API answered that it could not take the turn now (529 overloaded, 500, 502, 503: Claude Code ends on
    #: « API Error: 529 Overloaded » after its own retries): the vendor never ran the turn, so this is no answer. Back after
    #: a bounded backoff (`registry.overload_resume_at`), on another login or model once one overloaded twice in a row.
    overloaded = "overloaded"


#: Kinds that say nothing about what the AGENT did — the harness's own bookkeeping, kept in the
#: transcript (a reader wants to see it) but never read as the run's own last word.
NOT_ITS_WORK: frozenset[str] = frozenset({"other"})


def instant(value: Any) -> float | None:
    """An absolute epoch second, from a number or an ISO-8601 string; None for anything else.

    A naive timestamp is read as UTC: every vendor observed writes an offset, and guessing
    this machine's zone for one that does not would move the moment by hours.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        # Epoch seconds, not milliseconds and not a duration that wandered into this field.
        return float(value) if value > 1e9 else None
    if isinstance(value, str):
        with suppress(ValueError):
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return (moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)).timestamp()
    return None


def stream_lines(text: str) -> list[str]:
    """The lines of a JSON-lines stream. Only a newline ends one: `str.splitlines` also splits on
    U+2028, U+2029 and U+0085, which JSON leaves unescaped inside strings, cutting an event in two."""
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    return [line.removesuffix("\r") for line in lines]


def model_spoke(line: dict) -> bool:
    """A raw stream line the MODEL wrote — Claude: an assistant line the CLI did not write itself (`<synthetic>`); Codex: an
    item or a finished turn. A Codex error item is the CLI's own warning, and an `allowed` rate-limit line no proof either:
    Claude Code opens with one for the five-hour pool and refuses on the very next line."""
    kind = line.get("type")
    item = line.get("item")
    if kind == "turn.completed" or (kind in ("item.started", "item.completed") and isinstance(item, dict)
                                    and item.get("type") != "error"):
        return True
    message = line.get("message")
    return kind == "assistant" and isinstance(message, dict) and message.get("model") not in (None, "<synthetic>")


InteractionKind = Literal[
    "command_approval", "file_change_approval", "user_input", "permission_approval"
]
InteractionFieldKind = Literal["choice", "text", "boolean"]
EventStatus = Literal[
    "starting",
    "running",
    "waiting",
    "completed",
    "failed",
    "cancelled",
    "provider_failed",
    "interaction_required",
    "unknown",
]
_INTERACTION_KEY = r"^[A-Za-z0-9._:@+-]+$"
_UNSAFE_INTERACTION_KEYS = frozenset({".", "..", "__proto__", "prototype", "constructor"})


#: Who a message from the person (the CLI, the web) is from, on its queue item and message event (`from_run`).
PERSON_SENDER = "operator"
#: Who wrote a message sent as the person (`AgentEvent.by`), as his server's signed request says (`AgentMessageSpec.origin`):
#: `person` he typed it, or it carries words of his; `program` anything else (a prompt his server composed, a meeting's
#: lines). Only `person` words are read as what he said.
Author = Literal["person", "program"]
#: Who a message from an agent CLI's session outside galaius's runs is from (a coordinator in an editor, writing through
#: `galaius agents send`): `session:<its conversation id>`, never the person (`PERSON_SENDER`). A reader tells it from a run
#: and from the person by this prefix alone.
SESSION_SENDER_PREFIX = "session:"


def is_session_sender(sender: str | None) -> bool:
    """Whether `sender` names an agent CLI's session outside galaius's runs (`session_sender`)."""
    return bool(sender) and sender.startswith(SESSION_SENDER_PREFIX)


def session_sender(session_id: str) -> str:
    """The sender of a message written from the agent CLI session `session_id` outside galaius's runs (the id its CLI tells
    its commands, `Caller.THREAD`; "" when it tells none)."""
    return SESSION_SENDER_PREFIX + (session_id or "unknown")


class InteractionField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=160, pattern=_INTERACTION_KEY)
    kind: InteractionFieldKind
    label: str = Field(min_length=1, max_length=500)
    required: bool = True
    options: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.key in _UNSAFE_INTERACTION_KEYS:
            raise ValueError("interaction field key is unsafe")
        if self.kind == "choice":
            if (
                not self.options
                or len(self.options) != len(set(self.options))
                or any(not option.strip() for option in self.options)
            ):
                raise ValueError("choice fields require unique nonblank options")
        elif self.options:
            raise ValueError("only choice fields may declare options")
        return self


class ConversationInteraction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=160)
    kind: InteractionKind
    title: str = Field(min_length=1, max_length=500)
    fields: list[InteractionField] = Field(min_length=1)
    disclosure: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_fields(self) -> Self:
        keys = [field.key for field in self.fields]
        if len(keys) != len(set(keys)):
            raise ValueError("interaction field keys must be unique")
        return self

    def validate_submission(
        self, values: Mapping[str, object]
    ) -> dict[str, str | bool]:
        fields = {field.key: field for field in self.fields}
        if set(values).difference(fields):
            raise ValueError("interaction submission has unknown fields")
        if any(field.required and field.key not in values for field in self.fields):
            raise ValueError("interaction submission is missing required fields")
        validated: dict[str, str | bool] = {}
        for key, value in values.items():
            field = fields[key]
            if field.kind == "boolean":
                if type(value) is not bool:
                    raise ValueError("interaction boolean field has the wrong value kind")
                validated[key] = value
                continue
            if not isinstance(value, str):
                raise ValueError("interaction string field has the wrong value kind")
            if field.kind == "choice" and value not in field.options:
                raise ValueError("interaction choice is outside its advertised options")
            if field.kind == "text" and not value.strip():
                if field.required:
                    raise ValueError("required interaction text must not be blank")
                continue
            validated[key] = value
        return validated


#: The context gauge fields shared by :class:`AgentEvent` and the run record (`AgentEvent.gauge_onto` folds them).
CONTEXT_FIELDS: tuple[str, ...] = tuple(ContextGauge.model_fields)


class _UsageCheckpoint(BaseModel):
    usage: dict[str, TokenCounts]
    cost_usd: float | None


class PartialBlocks(BaseModel):
    """The text blocks a vendor stream is writing, folded from its delta lines into `partial` events.

    A delta line carries a few words; a reader wants the block's text so far, a few times a second, and a mirror that
    holds every delta (quadratic in the block's length) would outgrow the answer it follows. A block's text is therefore
    reported again once it has grown by a step (a sixth of its length, between `MIN_STEP` and `MAX_STEP` characters;
    its first words at once): a function of the stream's lines alone, so a re-read of the same stream gives the same
    events. Blocks are keyed by their message and place among that message's text blocks (`key`): the `text` event that
    closes a block (`close`) carries the key too, which is how a reader pairs the two."""

    MIN_STEP: ClassVar[int] = 80
    MAX_STEP: ClassVar[int] = 600
    #: Past this length a block is no longer reported: a reader clips a bubble there.
    LIMIT: ClassVar[int] = 20_000
    #: A block opening with a bracket is a stamp or a « no reply » until its bracket closes: held, never shown half-written.
    BRACKET_WAIT: ClassVar[int] = 60

    #: Text blocks opened so far per message id (the next one's place), and closed ones.
    opened: dict[str, int] = Field(default_factory=dict)
    closed: dict[str, int] = Field(default_factory=dict)
    #: A message's content index -> the key of the text block there.
    places: dict[str, str] = Field(default_factory=dict)
    #: A key -> the text so far, and how much of it was last reported.
    text: dict[str, str] = Field(default_factory=dict)
    reported: dict[str, int] = Field(default_factory=dict)

    @staticmethod
    def key(message: str, place: int) -> str:
        return f"{message}:{place}"

    def delta(self, message: str, index: int, words: str) -> tuple[str, str] | None:
        """The block at content `index` of `message` grown by `words`: its key and text so far when that is to be
        reported now, else None."""
        slot = f"{message}#{index}"
        if (key := self.places.get(slot)) is None:
            key = self.places[slot] = self.key(message, self.opened.get(message, 0))
            self.opened[message] = self.opened.get(message, 0) + 1
        text = self.text[key] = self.text.get(key, "") + words
        stripped = text.strip()
        if not stripped or len(text) > self.LIMIT or (stripped.startswith("[") and "]" not in stripped and len(stripped) < self.BRACKET_WAIT) or stripped == NO_REPLY:
            return None
        grown = len(text) - self.reported.get(key, 0)
        if key in self.reported and grown < min(max(len(text) // 6, self.MIN_STEP), self.MAX_STEP):
            return None
        self.reported[key] = len(text)
        return key, text

    def close(self, message: str) -> str:
        """The key of the next text block `message` closes (its `assistant` line), its state spent."""
        place = self.closed[message] = self.closed.get(message, 0)
        self.closed[message] += 1
        key = self.key(message, place)
        self.text.pop(key, None)
        self.reported.pop(key, None)
        self.places = {slot: held for slot, held in self.places.items() if held != key}
        return key


class UsageLedger(BaseModel):
    """One vendor stream's usage reports folded into per-event figures whose SUM is the truth.

    Vendors report usage twice over, and neither report alone can be summed per line:

    - LIVE figures (``observe``): a per-message usage the vendor may repeat — Claude re-sends
      one message's usage on every content-block line. Counted once per message key, so a
      running run shows its consumption before it ends.
    - CHECKPOINTS (``settle``): the vendor's authoritative CUMULATIVE counters per model
      (Claude ``result.modelUsage`` + ``total_cost_usd``, Codex ``turn.completed.usage``),
      including internal calls no live line shows. On a resumed session the vendor may restore
      its counters from an earlier invocation, or restart them from zero.

    A checkpoint event carries what the counters grew (``cumulative - restored baseline``) beyond
    the live figures counted since the last checkpoint, never below zero per field: streamed
    messages and vendor counters are each a LOWER bound of real use — a killed process's
    messages were really processed even when the next process's restored counters lost them,
    and counted twice when those counters kept them. The baseline is the newest earlier checkpoint the new report still covers once
    the invocation's own exactly-known part (``local``, keyed by ``primary``) is removed — a
    restored counter can only have grown from it — or that it repeats exactly (one process
    printing its counters once per queued turn); else zero. A single line parsed on its own is
    a stream of one line.
    """

    #: Checkpoint key the invocation-local figure belongs to — the session's main model.
    primary: str | None = None
    #: The window the CLI said this turn compacts below (Claude's context request), until the turn's result: there
    #: it wins over the model's own window (`result.modelUsage`); the next turn asks again or reads the model's.
    window: int | None = None
    #: The compaction window a recorded turn was launched with (galaius's line ahead of the CLI's, `TURN_LINE`), until
    #: the turn's result: what caps the model's own window when the turn did not ask.
    compact_window: int | None = None
    seen: set[str] = Field(default_factory=set)
    live: TokenCounts = TokenCounts()
    checkpoints: list[_UsageCheckpoint] = Field(default_factory=list)
    #: Thinking tokens its CLI estimated for the turn in progress (Claude's `thinking_tokens` lines, their deltas
    #: summed: each thinking stretch restarts its own running total); the turn's end settles them (`settle_thinking`).
    thinking: int = 0
    #: The thread's reasoning counter as last reported (Codex `reasoning_output_tokens`, cumulative per thread).
    reasoning: int = 0
    #: The text blocks the stream is writing (`partial` events).
    blocks: PartialBlocks = Field(default_factory=PartialBlocks)

    def think(self, delta: object) -> None:
        """One live thinking estimate's growth; a figure that is no count is not one."""
        if isinstance(delta, int) and not isinstance(delta, bool) and delta > 0:
            self.thinking += delta

    def settle_thinking(self, turn: object) -> int | None:
        """The thinking a turn's end settles: its CLI's own count for the turn, else what was estimated while it
        ran; None when neither was reported. The estimate is spent either way."""
        estimated, self.thinking = self.thinking, 0
        if isinstance(turn, int) and not isinstance(turn, bool) and turn >= 0:
            return turn
        return estimated or None

    def reasoned(self, cumulative: object) -> int | None:
        """What a cumulative reasoning counter grew since its last report (one that went backwards restarted)."""
        if not isinstance(cumulative, int) or isinstance(cumulative, bool) or cumulative < 0:
            return None
        grown = cumulative - self.reasoning if cumulative >= self.reasoning else cumulative
        self.reasoning = cumulative
        return grown

    def observe(self, key: str | None, usage: TokenCounts) -> TokenCounts:
        """A live figure; none when this message's usage was already counted."""
        if key is not None:
            if key in self.seen:
                return TokenCounts()
            self.seen.add(key)
        self.live += usage
        return usage

    def settle(
        self, cumulative: dict[str, TokenCounts], cost_usd: float | None,
        local: TokenCounts = TokenCounts(),
    ) -> tuple[TokenCounts, float | None]:
        """This checkpoint's share of the stream's truth: tokens and API-equivalent cost."""

        def restored_from(past: _UsageCheckpoint) -> bool:
            if cost_usd is not None and past.cost_usd is not None \
                    and cost_usd < past.cost_usd - 1e-9:
                return False
            if past.usage == cumulative:
                return True  # one process reporting again (queued turns), nothing grew
            return all(key in cumulative and cumulative[key].covers(usage + local if key == self.primary else usage)
                       for key, usage in past.usage.items())

        baseline = next(
            (past for past in reversed(self.checkpoints) if restored_from(past)),
            _UsageCheckpoint(usage={}, cost_usd=None),
        )
        grown = sum((usage - baseline.usage.get(key, TokenCounts()) for key, usage in cumulative.items()), TokenCounts())
        cost = None if cost_usd is None else cost_usd - (baseline.cost_usd or 0.0)
        self.checkpoints.append(_UsageCheckpoint(usage=cumulative, cost_usd=cost_usd))
        delta, self.live = grown - self.live, TokenCounts()
        return delta, cost


class Relation(StrEnum):
    """What a message's sender is to the run reading it (`relations.relation`), recorded on the message."""

    #: It answers what the reader asked it (the reader is its parent, or asked it): read, never answered.
    REPORT = "report"
    #: A report that still needs the reader (`relations.needs_answer`): answered in the reader's turn.
    REPORT_ASKING = "report_asking"
    #: The reader works for it: its parent, or a run that asked it.
    ASKER = "asker"
    #: Neither: the reader's report still goes to whoever it works for.
    OTHER = "other"


class MessageFields(TypedDict, total=False):
    """What a message's transcript entry records beside its text and its two ends (`AgentEvent`'s fields of the name)."""

    media: tuple[str, ...]
    files: tuple[HandedFile, ...]
    for_run: str | None
    fyi: bool
    reports: tuple[str, ...]
    relation: Relation | None
    by: Author | None
    own: str


class AgentEvent(OlderTokens, ContextGauge):
    """A single thing that happened inside an agent run, provider-agnostic."""

    kind: EventKind
    #: Stable normalized identity. Provider replay is ignored by this key, never by text equality.
    event_id: str = ""
    #: Monotonic within one run after normalization; provider order is retained separately below.
    sequence: int | None = None
    #: Stable provider-side cursor/item identity when one exists.
    provider_cursor: str = ""
    parent_event_id: str | None = None
    turn_id: str | None = None
    #: The discrete run this event describes. For collaboration events this is the child run.
    agent_run_id: str | None = None
    text: str = ""
    session_id: str | None = None
    tool: str | None = None
    #: Compact rendering of the tool's arguments. A view showing "used Bash" without the
    #: command is a status line, not a transcript — this is what makes it readable.
    tool_input: str = ""
    #: Vendor's tool_use id, carried on BOTH the call and its result. Summarised event is
    #: clipped by design; this is the stable key a viewer uses to pull the FULL input/output
    #: for one call out of the raw stream — prefix-matching breaks on two identical commands.
    tool_id: str = ""
    #: For a "started": the tools its provider's session says it has (Claude's `init` line), by the names its transcript calls
    #: them (`mcp__server__tool`); () when the provider says none (Codex), left out then. Never a guess from the role's list.
    available_tools: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: For a "message": which run sent it, which received it. Both sides record the same
    #: exchange, so a sequence view can draw the arrow from either transcript.
    from_run: str | None = None
    to_run: str | None = None
    #: For a "message": the run it was sent for, when its sender passes on another run's ask (`galaius agents spawn
    #: --for`: a job queue waking its worker for the run that queued the job). Left out when None.
    for_run: str | None = Field(default=None, exclude_if=lambda value: value is None)
    #: For a "message": a one-way note (`agent_queue.MessageTurn.fyi`), never an ask its recipient's turns answer
    #: (`relations.owed`). Left out when False.
    fyi: bool = Field(default=False, exclude_if=lambda value: not value)
    #: For a "message": the runs whose reports it hands back (`handback._resume`); each such run's latest ask from its
    #: recipient is answered by it (`relations.owed`). Left out when empty.
    reports: tuple[str, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: For a "message": what its sender was to its recipient when sent (`relations.relation`), the line its recipient
    #: reads it under (`relations.heading`). Left out when None (the person, the launcher).
    relation: Relation | None = Field(default=None, exclude_if=lambda value: value is None)
    #: For a "message" sent as the person (`PERSON_SENDER`): who wrote it, where his server said (`Author`). Left out when
    #: None: sent from his terminal, by a sender that does not say, or recorded before this was kept; read as his.
    by: Author | None = Field(default=None, exclude_if=lambda value: value is None)
    #: The words of it he wrote himself when his server put others around them (`AgentMessageSpec.own_words`). Left out
    #: when empty: all of `text`.
    own: str = Field(default="", exclude_if=lambda value: not value)
    #: For a "prompt" or a "message": the images it showed, by their name among its run's media (`RunMedia`).
    media: tuple[str, ...] = ()
    #: For a "message": the kept files it handed over by key (`HandedFile`: key, name, story), each now kept for its recipient too.
    files: tuple[HandedFile, ...] = Field(default=(), exclude_if=lambda value: not value)
    #: Where this sits in the vendor's raw stream — for a MESSAGE, how many raw lines existed
    #: when sent. Vendor writes no timestamps, so this lets a message show where it actually
    #: happened, not dumped after every reply it caused.
    raw_index: int | None = None
    # API-equivalent cost estimates usage VALUE, not billed spend. Charge path and account
    # impact remain separate typed facts; subscription usage may be included, limited, credited, or charged.
    cost_usd: float | None = None
    #: The tokens it counted. Summed over a run's events they give the run's totals: a checkpoint event carries only
    #: what live events had not yet counted. Left out when it reports none.
    usage: CountedTokens
    raw_type: str = ""
    #: For an "error": what cut its turn from outside its work (`RunCut`); left out when None.
    cut: RunCut | None = Field(default=None, exclude_if=lambda value: value is None)
    interaction: ConversationInteraction | None = None
    status: EventStatus | None = None
    #: True when a terminal event itself carries the provider's final response (Claude
    #: structured output), not only a stop reason. Media execution must prefer this over an
    #: earlier free-form assistant block.
    final_text: bool = False
    #: For a "text" or a "done": exactly `NO_REPLY`, in a turn only its harness opened (`WakeReply`): read
    #: as no answer by every reader (no bubble, no notice, never a last line: its ending summarises « done »). Left out when False.
    quiet: bool = Field(default=False, exclude_if=lambda value: not value)
    #: For a "done" or "error": its program says a background task's end opened this turn (Claude Code's `result.origin`),
    #: whatever lines precede it: a Bash task, a Monitor's event. Left out when False.
    woken: bool = Field(default=False, exclude_if=lambda value: not value)
    #: When galaius FIRST OBSERVED this line, not when the agent produced it — vendor writes
    #: no timestamp, we watch the stream, so this is the one honestly-available clock. Lets a
    #: view tell a working agent from a stopped one, order a conversation, and fire a message
    #: animation once at the right moment instead of guessing.
    at: float | None = None
    #: A `rate_limit` event's usage windows as the vendor reported them (`AgentProvider.usage`).
    windows: tuple[UsageWindow, ...] = ()
    #: A `compacted` event's trigger and its context size before (None when the provider does not say);
    #: its `context_tokens` is the size it left.
    compaction: CompactionTrigger | None = None
    compacted_from: int | None = None

    @property
    def his_words(self) -> str | None:
        """For a "message" sent as the person: the words of it he wrote himself; None when a program wrote it (`by`)."""
        return None if self.by == "program" else self.own or self.text

    @classmethod
    def _older(cls, data: dict[str, Any]) -> dict[str, Any]:
        """A line an older runtime wrote kept its rate-limit windows under `usage`."""
        if isinstance(windows := data.get("usage"), list | tuple):
            return {**{key: item for key, item in data.items() if key != "usage"}, "windows": windows}
        return data

    @model_validator(mode="after")
    def _one_compaction(self) -> Self:
        if self.kind == "compacted":
            self.compactions = 1
        return self

    def gauge_onto(self, gauge: ContextGauge) -> dict[str, int | None]:
        """What this event changes of a run's context `gauge`: the size and window it reports (newest
        wins), its compactions and settled thinking added; a compaction sets the size it left, None when its CLI
        did not say (never the stale size from before it)."""
        updates: dict[str, int | None] = {field: value for field in ("context_tokens", "context_window") if (value := getattr(self, field)) is not None}
        if self.compactions:
            updates |= {"context_tokens": self.context_tokens, "compactions": gauge.compactions + self.compactions}
        if self.thinking_tokens is not None:
            updates["thinking_tokens"] = (gauge.thinking_tokens or 0) + self.thinking_tokens
        return updates

    def summary(self, viewer: str | None = None) -> str:
        """One line for a supervisor row — what this agent is doing right now."""
        if self.quiet:
            # Nothing for anyone to read, yet its turn ended: left silent, the line would fall back to the turn's start.
            return "done" if self.kind == "done" else ""
        if self.kind == "tool":
            return f"using {self.tool}" if self.tool else "using a tool"
        if self.kind == "rate_limit":
            return self.text or "rate limited"
        if self.kind == "message":
            return self._message_summary(viewer)
        if self.kind == "interaction":
            return "waiting for input"
        if self.kind == "interaction_resolved":
            return "input answered"
        if self.kind == "cancelled":
            return "cancelled"
        if self.kind == "compacted":
            return "context compacted"
        if self.kind == "done":
            return "done"
        if self.kind == "check":
            return "end-of-turn check"
        if self.kind == "injected":
            return ""  # harness bookkeeping says nothing about what the agent is doing
        if self.kind == "error":
            return self.text or "failed"
        return " ".join(self.text.split())[:120]

    def _message_summary(self, viewer: str | None) -> str:
        """A message, from the reading agent's point of view.

        Used to render "→ <to_run>" always, so a message the agent RECEIVED showed an arrow
        pointing at its own id — indistinguishable from the agent-to-agent traffic the panel
        exists to show, while showing none of it. Direction is relative to whoever is reading;
        the other end is named, not hashed.
        """
        body = (self.text or "")[:80]
        if not self.to_run:
            return body
        if viewer and self.to_run == viewer:
            return f"← {_who(self.from_run)}: {body}"
        if viewer and self.from_run == viewer:
            return f"→ {_who(self.to_run)}: {body}"
        return f"{_who(self.from_run)} → {_who(self.to_run)}: {body}"


def its_work(event: AgentEvent, run_id: str) -> bool:
    """Whether `event` is about run `run_id`'s own work (`ending_of`): neither harness bookkeeping (`NOT_ITS_WORK`) nor a
    message it sent."""
    return event.kind not in NOT_ITS_WORK and not (event.kind == "message" and event.from_run == run_id)


def received(event: AgentEvent, run_id: str) -> bool:
    """Whether `event` is a message sent to run `run_id` (`answered_line` steps over them)."""
    return event.kind == "message" and event.to_run == run_id


def ending_of(events: list[AgentEvent], run_id: str) -> AgentEvent | None:
    """Run `run_id`'s own ending — its newest event about its own work, when that event is terminal.

    Trailing harness bookkeeping (`NOT_ITS_WORK`) is stepped over: a vendor writing a background
    task change or a notification AFTER its result line left a turn that ended cleanly looking
    cut off, and the panel said it was interrupted. So is a message it sent once that line was
    written: no turn of its model writes after its result, so it is its report carried to its
    parent (the hand-back), and read as work it left every answered child « lost » (2026-10-16).
    A message sent mid-turn is followed by that turn's own events, never by its result line."""
    said = next((event for event in reversed(events) if its_work(event, run_id)), None)
    return said if said is not None and said.kind in ("done", "error") else None


#: The events that show a turn's model at work: its words, its reasoning, a tool, a question, an agent started.
PRODUCED: frozenset[str] = frozenset({"thinking", "partial", "text", "tool", "tool_result", "interaction", "spawn"})


#: The `raw_type` of a line its program shows as nothing in particular (`other`) that is its model's work all the same (Codex: its
#: reasoning, a call to an MCP server, a web search).
MODEL_ITEM = "model item"


class TurnOutput:
    """Whether the newest turn of a stream produced anything, folded as its events come (`feed`).

    A turn opens at a `started` line after an ending: a program that reconnects says `error` within one turn (Codex:
    « Reconnecting... 1/1 (…) ») and one may say `started` again within it, so neither alone forgets a tool already called.
    A turn whose program went without an ending is never forgotten either: read as having produced, it is not run again."""

    def __init__(self) -> None:
        self._acted, self._words, self._ended = False, None, False

    def feed(self, event: AgentEvent) -> None:
        if event.kind == "started" and self._ended:
            self._acted, self._words = False, None
        worked = event.kind in PRODUCED or event.raw_type == MODEL_ITEM
        self._ended = event.kind in ("done", "error") or (self._ended and event.kind != "started" and not worked)
        if event.kind == "text" and self._words is None:
            self._words = event.text.strip() or None
        elif worked and (event.kind != "text" or event.text.strip()):
            self._acted = True

    def produced(self, ending: str) -> bool:
        """`ending`: what its error said. A program writes that sentence as an assistant's text just before (Claude Code): no output."""
        return self._acted or (self._words is not None and self._words != ending.strip())


def answered_line(events: list[AgentEvent], run_id: str) -> int | None:
    """The raw stream line of its newest turn's answer: `ending_of` when it is "done", stepping over the messages sent to
    it since (a message starts no turn until that turn's own events follow it). None mid-work, on an error, or for an
    ending read from no raw stream."""
    ending = ending_of([event for event in events if not received(event, run_id)], run_id)
    return ending.raw_index if ending is not None and ending.kind == "done" else None


def _who(run_id: str | None) -> str:
    """A run's name, for a reader. `PERSON_SENDER` is a person, not a run; an id we can't resolve
    falls back to its short form, not a bare empty string.

    Reads the stored record DIRECTLY, not through ``list_runs``: that derives each run's
    `last` line, which summarises an event, which asks who it was from — a loop that recursed
    until the stack ran out.
    """
    if not run_id:
        return "?"
    if run_id == PERSON_SENDER:
        return PERSON_SENDER
    if is_session_sender(run_id):
        return f"session {run_id[len(SESSION_SENDER_PREFIX):][:8]}"
    # Deliberately local: registry imports AgentEvent from this module, so a module-level
    # import would create the events<->registry cycle before either side declared its models.
    from galaius.agents import registry as reg

    if (said := reg.SYSTEM_SENDERS.get(run_id)) is not None:
        return said

    run = reg._read_record(run_id)
    return run.name if run is not None else run_id[:8]


#: The whole reply of a turn that has nothing for its reader: an agent hook asks for it when only reports owing no reply
#: opened the turn (a provider refuses an empty final reply).
NO_REPLY = "[no reply]"

#: How the text the harness itself writes as a user turn opens (Claude Code's notice that a background task ended, its reminders): input
#: of the harness, never something he typed (`injected`), and the opener of a turn only it woke (`WakeReply`).
HARNESS_INPUT = ("<task-notification", "<system-reminder")


class WakeReply:
    """Marks `quiet` the `NO_REPLY` reply of each turn of run `run_id` that only its harness opened: nothing reached
    that turn but `Relation.REPORT` messages and `HARNESS_INPUT` lines, no prompt typed, or its program says a
    background task's end opened it (`AgentEvent.woken`) and nothing else reached it while it ran.

    A message reaches a turn when it is handed to it, never when it is written: `handed` gives, for each message queued
    for the run, the raw line it was handed at (None: not yet; `first`: where the events read begin). Handed before a
    turn starts it opens that turn, unless the turn ends woken: it then waits for the next (a resume first runs the
    notices a former process left). Handed while a turn runs, it joins it. A message no queue holds reaches the turn it
    is written in.

    The program's word comes with the ending, so in a turn the stream shows starting, a `NO_REPLY` reply that word alone
    decides is held, then given just before the ending: what a reader following the events already has is never changed
    under it. A turn cut before its ending gives it as written once the next one starts (shown, never hidden); one still
    open keeps it."""

    def __init__(self, run_id: str, handed: Mapping[str, int | None] | None = None, first: int = 0) -> None:
        self.run_id = run_id
        self.queued: Mapping[str, int | None] = handed or {}
        #: (raw line, message id) of each queued message handed from `first` on that the stream has not reached yet.
        self.coming = deque(sorted((line, message) for message, line in self.queued.items() if line is not None and line >= first))
        #: Each queued message written to it so far: True for a report.
        self.reports: dict[str, bool] = {}
        #: What the stream itself shows reaching this turn. None: nothing; True: only its harness; False: anything else.
        self.reports_only: bool | None = None
        #: Queued messages (True: a report) handed before this turn started, while it ran up to its last output, since it.
        self.openers: list[bool] = []
        self.within: list[bool] = []
        self.recent: list[bool] = []
        #: The stream showed this turn start and not end yet.
        self.started = False
        #: This turn's `NO_REPLY` replies whose opener only its ending says.
        self.held: list[AgentEvent] = []

    def _harness_only(self, *messages: list[bool]) -> bool | None:
        """`reports_only` with the queued `messages` counted in."""
        reached = [report for group in messages for report in group]
        if self.reports_only is False or not all(reached):
            return False
        return True if self.reports_only or reached else None

    def mark(self, event: AgentEvent) -> tuple[AgentEvent, ...]:
        """The events `event` lets a reader have, in order: none while it is held, held ones ahead of it once decided."""
        if event.kind != "message" and event.raw_index is not None:
            while self.coming and self.coming[0][0] <= event.raw_index:
                report = self.reports.get(self.coming.popleft()[1], False)
                (self.recent if self.started else self.openers).append(report)
        if event.kind in ("text", "partial", "thinking", "tool", "tool_result"):
            self.within, self.recent = self.within + self.recent, []
        elif event.kind == "started" and self.started:  # the turn before was cut: what it never answered opens this one
            self.openers, self.recent = self.recent, []
        silent = event.kind in ("text", "done") and event.text.strip() == NO_REPLY
        if_woken = self._harness_only(self.within, self.recent) is not False
        if_not = self._harness_only(self.openers, self.within, self.recent) is True
        if event.kind == "text" and silent and self.started and if_woken and not if_not:
            self.held.append(event)
            return ()
        ends = event.kind in ("done", "error", "cancelled")
        by_task = ends and event.woken and (bool(self.held) or if_woken)
        if silent and (by_task or if_not):
            event = event.model_copy(update={"quiet": True})
        released: list[AgentEvent] = []
        if ends or event.kind == "started":
            released = [reply.model_copy(update={"quiet": True}) if by_task else reply for reply in self.held]
            self.held, self.started = [], not ends
        if ends:
            self.reports_only, self.within, self.recent = None, [], []
            if not event.woken:
                self.openers = []
        elif event.kind == "prompt":
            self.reports_only = False
        elif event.kind == "injected" and event.text.lstrip().startswith(HARNESS_INPUT):
            self.reports_only = self.reports_only is not False
        elif event.kind == "message" and event.to_run == self.run_id and event.from_run != self.run_id:
            if event.event_id in self.queued:
                self.reports[event.event_id] = event.relation is Relation.REPORT
            else:
                self.reports_only = self.reports_only is not False and event.relation is Relation.REPORT
        return (*released, event)

    @classmethod
    def marked(cls, run_id: str, events: Iterable[AgentEvent], handed: Mapping[str, int | None] | None = None,
               first: int = 0) -> Iterator[AgentEvent]:
        """`events` of run `run_id`, in their stream's order, each reply of a quiet wake marked (`mark`)."""
        wake = cls(run_id, handed, first)
        return (given for event in events for given in wake.mark(event))
