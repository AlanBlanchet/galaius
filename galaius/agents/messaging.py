"""Durable message delivery shared by the CLI and MCP agent-send surfaces."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack, nullcontext
from datetime import datetime
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from galaius.account.caller import Caller
from galaius.host.processes import person_opened, process_ancestry, process_program
from galaius_core import refusal_of, Coded, MachineRefusal, ReadsAt, RetractOutcome, StopActor

from galaius.agents import agent_queue
from galaius.agents.catalog import community
from galaius.agents.catalog import relations
from galaius.agents.turns.critic_rounds import CriticRounds, turn_of
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogOffline
from galaius.agents.gateway import own_chain
from galaius.agents.limits import fallback
from galaius.agents.transport.events import Relation
from galaius.agents.policy import PolicyError
from galaius.agents.providers import PROVIDERS, AgentProvider, provider_for
from galaius.agents.run import ModelUnavailable, load_policy, resume_model
from galaius.agents.catalog.connection import RoleAbsent

logger = logging.getLogger(__name__)

DeliveryState = Literal["queued", "replied", "error"]


class Undelivered(Coded[MachineRefusal], RuntimeError):
    """A message its run could not take, a typed refusal saying why."""


class Delivery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: DeliveryState
    text: str
    run_id: str
    #: `error`: why, typed, when a typed refusal said it (`Coded`): the web words it from its code (`Undelivered`).
    refusal: MachineRefusal | None = None
    queue_id: str | None = None
    #: `queued`: when the run's agent reads it (`galaius_core.ReadsAt`); None when not queued.
    reads_at: ReadsAt | None = None
    #: `queued`: the message was queued by an earlier call under the same message id, not by this one.
    repeated: bool = False
    #: The fresh run that took the message because the run it was sent to could not be resumed for a code reason
    #: (`limits.fallback.relaunch_fresh`); None when the run itself holds it.
    relaunched_as: str | None = None

    def taken(self, fallback: str) -> "Delivery":
        """This delivery, or its refusal raised with its words (`fallback` when it said none): `Undelivered` typed, a
        `RuntimeError` when it had no type."""
        if self.state != "error":
            return self
        said = self.text.removeprefix("ERROR: ") or fallback
        raise Undelivered(self.refusal, said) if self.refusal is not None else RuntimeError(said)

    @classmethod
    def queued(cls, run: reg.AgentRun, item: agent_queue.QueueItem, *, repeated: bool = False, waits: str = "") -> "Delivery":
        """`item`, queued for `run` (its lock held), and when its agent reads it: `now` a turn starts on
        it (or, `repeated`, it has read it already), `next_step` the turn running (or the one starting
        on a message ahead of it) reads it after its current tool call, `turn_end` once that turn ends:
        its CLI reads nothing mid-turn, or the run is fenced (the hook cannot claim the message from
        inside the fence). `waits`: what it waits for before its turn can start, said after the delivery line (a link
        to the Galaius service that is down: the message is kept, nothing is refused)."""
        waiting = [other.id for other in agent_queue.items_locked(run.run_id) if other.state in {"pending", "running"}]
        working = item.state == "pending" and ((item.id in waiting and waiting.index(item.id) > 0) or run.working())
        mid_turn = item.turn.mid_turn and agent_queue.reads_next_step(run)
        reads_at: ReadsAt = "now" if not working else "next_step" if mid_turn else "turn_end"
        said = f"Queued for {run.name} ({run.run_id[:8]}), delivery {item.id[:8]}."
        return cls(state="queued", text=f"{said} {waits}".strip(), run_id=run.run_id,
                   queue_id=item.id, reads_at=reads_at, repeated=repeated)

    @classmethod
    def repeat(cls, run_id: str, message_id: str) -> "Delivery | None":
        """The message already queued for `run_id` under `message_id` (its lock held), told as when it
        was queued, or why it was not delivered — or already recorded in its transcript though its queue item is gone
        (one id, one message: delivered again, it records and enqueues nothing); None when there is none."""
        run = reg.get_run(run_id)
        item = next((item for item in agent_queue.items_locked(run_id) if item.message_id == message_id), None) if run is not None else None
        if run is not None and item is None and agent_queue.holds_unreadable_locked(run_id, message_id):
            return cls(state="queued", repeated=True, run_id=run_id,
                       text=f"Already queued for {run.name} ({run_id[:8]}), as an item this galaius cannot read: the galaius that wrote it delivers it.")
        if run is not None and item is None and reg.message_for(run_id, message_id) is not None:
            return cls(state="queued", repeated=True, run_id=run_id, reads_at="now",
                       text=f"Already delivered to {run.name} ({run_id[:8]}) as {message_id}.")
        if run is None or item is None:
            return None
        if item.state in {"failed", "cancelled"}:
            return cls(state="error", text=f"ERROR: {item.error or f'the message was {item.state}'}", run_id=run_id, queue_id=item.id, repeated=True)
        return cls.queued(run, item, repeated=True)


def check_deliverable(run_id: str, *, sender: str | None = None, policed: bool = True):
    """Return the owned recipient or a refusal with its safe alternative; `policed`: the turn resumes the run's provider
    session under its role policy, so the run must name a role and know its session (`QueuedTurn.policed`).

    ``sender`` is the addressing run's own id. An OPERATOR (CLI/panel, no recorded run of their
    own) is never scoped — a human already sees every run it names, the same as `agent_list
    --all-sessions`. An AGENT is scoped to its own conversation the same way `agent_spawn` refuses
    an unrecorded parent (:func:`galaius.agents.run.run_agent`): a run of a DIFFERENT known
    conversation (`reg.same_conversation`: one continued on another surface stays one) is not this
    caller's to resume, even though it already holds the id — a leaked
    or guessed id from another project/session must not become a live channel into it. Unknown
    ownership on either side (no session recorded yet) is never treated as a mismatch.
    """
    resolved = reg.resolve_run_id(run_id)
    run = reg.get_run(resolved) if resolved else None
    if run is None and resolved:
        # Only an editor session galaius did not start lacks a stored record.
        run = next((r for r in reg.foreign_runs() if r.run_id == resolved), None)
    if run is None:
        return None, f"ERROR: no agent run {run_id!r}. Use agent_list to see the run ids."
    if getattr(run, "foreign", False):
        return None, (f"ERROR: {run.name!r} is one of your own editor sessions, not an agent "
                      "galaius started — galaius can watch it, but must not type into it.")
    if sender is not None and run.session_id is not None:
        origin = reg.get_run(sender)
        if origin is not None and not reg.same_conversation(origin, run):
            return None, (f"ERROR: {run.name!r} belongs to a different session; this run cannot "
                          "message across session boundaries.")
    try:
        provider = provider_for(run.provider)
    except ValueError as error:
        return None, f"ERROR: {error}"
    if not provider.can_resume:
        return None, (f"ERROR: the {run.provider!r} CLI cannot continue a session, so a message "
                      "would arrive with no context. Spawn a new agent with agent_spawn instead.")
    if policed and not run.agent:
        return None, "ERROR: this run has no named agent role; it cannot receive a policy-safe continuation."
    if policed and not _session_id(run):
        return None, (f"ERROR: {run.name!r} has no provider session id yet; wait for its first "
                      "thread-start event before sending a message.")
    return run, None


#: What a queued message waits for when this computer's link to the Galaius service is down (`CatalogOffline`): said on
#: the delivery line, so whoever sent it reads that it waits, never that it was refused.
OFFLINE_WAIT = "It waits for this computer's link to the Galaius service, and goes as soon as it is back."


def policy_for_continuation(run, provider: AgentProvider, environment: Mapping[str, str] | None = None):
    """Resolve current policy; dispatcher calls this again immediately before each resume.
    `environment`: the one the resumed turn runs in (credentials decide what can run), this
    process's own when None. `CatalogOffline` passes through: the service holding the run's pinned revision cannot be
    reached JUST NOW, which refuses nothing — its caller waits (`queue_message`, the run's dispatcher).

    ModelUnavailable is the policy's own no: a provider switched off, no criterion, a permission this CLI refuses."""
    try:
        policy = load_policy()
        policy, _ = policy.for_launch(run.agent, reference=run.agent_ref)
        if not policy.provider_active(provider.name):
            raise ModelUnavailable(sentence=policy.off_sentence(provider.name))
        criterion = policy.criterion_for(run.agent)
        if not criterion:
            raise ModelUnavailable(sentence=f"No model criterion for {run.agent!r}; configure it in the agent policy UI")
        if policy.catalog is None and not provider.valid_definition(run.agent):
            raise RoleAbsent(sentence=f"No installed definition for {run.agent!r}")
        try:
            provider.validate_permission_mode(run.permission_mode)
        except ValueError as error:
            raise ModelUnavailable(
                sentence=f"Recorded permission intent {run.permission_mode!r} is not accepted by "
                f"{provider.name!r}; refusing continuation"
            ) from error
        model = resume_model(run, policy, dict(Caller.environ(environment)), provider=provider)[1]
        return policy, criterion, model, policy.effort_for(run.agent, chosen=run.reasoning_set)
    except CatalogOffline:
        raise
    except Coded:
        raise   # typed already (`ModelUnavailable`, `RoleAbsent`): its code stays
    except (PolicyError, ValueError) as error:
        raise ModelUnavailable(sentence=str(error)) from error


def _session_id(run) -> str | None:
    return run.provider_session_id or (provider.session_named(run.run_id) if (provider := PROVIDERS.get(run.provider)) is not None else None)

def deliver_message(
    run_id: str, message: str, *, sender: str | None = None, environment: Mapping[str, str] | None = None, message_id: str | None = None,
    turn: agent_queue.QueuedTurn = agent_queue.MessageTurn(), only_if_idle: bool = False, for_run: str | None = None,
    across_conversations: bool = False, keep_unstarted: bool = False,
) -> Delivery:
    """Record and enqueue one message (`queue_message`); a detached per-run dispatcher performs the resume.
    A message its dispatcher could not start for is cancelled: its caller is told it failed, so it never
    runs later behind that caller's back. `keep_unstarted`: it stays queued instead (the error names its queue item):
    its caller starts that dispatcher again itself (`handback.EndWatch`, whose report no caller would send a second time).

    `environment` is the one the dispatcher and its resumed turn run in, and names the sender
    when `sender` does not (`GALAIUS_RUN_ID`); this process's own when None."""
    delivery = queue_message(run_id, message, sender=sender, environment=environment, message_id=message_id, turn=turn,
                             only_if_idle=only_if_idle, for_run=for_run, across_conversations=across_conversations)
    if delivery.state != "queued" or delivery.relaunched_as is not None:
        return delivery
    refused = start_dispatcher(delivery.run_id, Caller.environ(environment))
    if refused is None:
        return delivery
    if keep_unstarted:
        return Delivery(state="error", text=f"ERROR: {refused}", run_id=delivery.run_id, queue_id=delivery.queue_id)
    if delivery.queue_id is not None and not delivery.repeated:
        agent_queue.mark(delivery.run_id, delivery.queue_id, "cancelled", error=refused)
    return Delivery(state="error", text=f"ERROR: {refused}", run_id=delivery.run_id)


def start_dispatcher(run_id: str, environment: Mapping[str, str]) -> str | None:
    """Make sure run `run_id`'s dispatcher runs (in `environment`; one already running is kept):
    it delivers what is queued for the run. Why it could not start, None when it runs."""
    run = None
    try:
        with reg.record_lock(run_id):
            run = reg.get_run(run_id)
            if run is not None and reg.held(run):
                return None   # nothing to deliver now: whatever holds it hands it on once it no longer does
            agent_queue.ensure_dispatcher_locked(run_id, cwd=(run.cwd if run is not None else None) or ".", environment=dict(environment))
    except (OSError, RuntimeError, ValueError) as error:
        return f"could not start {run.name if run is not None else run_id}'s dispatcher — {error}"
    return None


#: The longest a PERSON's message waits for its run's record lock before `registry.RecordBusy` says what holds it: he
#: waits on the answer (the web gives a send 60 s), and a run wedged by something else must never hold his words without
#: a word (2026-10-26 09:39: never recorded, cut off at 60 s as « send timed out »). An agent's message keeps its caller's own bound.
PERSON_PATIENCE = 20.0
#: The same for an agent's own send (`agent_send`), which would else wait with no word as long as its CLI lets a tool call.
AGENT_PATIENCE = 60.0


def queue_message(
    run_id: str, message: str, *, sender: str | None = None, environment: Mapping[str, str] | None = None, message_id: str | None = None,
    turn: agent_queue.QueuedTurn = agent_queue.MessageTurn(), only_if_idle: bool = False, for_run: str | None = None,
    across_conversations: bool = False,
) -> Delivery:
    """Record one message and enqueue its delivery (`queued`, with its queue id), or say why not;
    whoever called delivers it: the run's dispatcher (`deliver_message`), or a long-lived launcher
    holding the run's next child (`galaius.agents.turns.followup`). `environment` as `deliver_message`'s.
    `message_id`: the id its sender gave it (a request id from the web), kept by its queue item and
    its transcript entry; a message already queued under it is never queued again (`repeated`).
    `only_if_idle`: refused when the run is at work or has a message waiting, read under its lock (a
    spawn handing its task over, `spawn_line.Spawn.hand_over`, starts a new run instead).
    `for_run`: the run it is sent for (`galaius agents spawn --for`), kept on its transcript entry and listed among
    the recipient's `asked_by` as a message from that run would be.
    `across_conversations`: the recipient is the run its role keeps one of (`spawn_line.Spawn.hand_over`, by the role's
    `instances`), picked by the spawn path rather than by an id its sender names: its session is not held to the sender's
    (`check_deliverable`)."""
    environment = dict(Caller.environ(environment))
    speaker = sender or sender_id(environment)
    try:
        with reg.lock_patience(PERSON_PATIENCE) if reg.get_run(speaker) is None else nullcontext():
            return _queue_message(run_id, message, speaker=speaker, environment=environment, message_id=message_id, turn=turn,
                                  only_if_idle=only_if_idle, for_run=for_run, across_conversations=across_conversations)
    except Exception as error:
        def resend(live: str) -> Delivery:
            return queue_message(live, message, sender=sender, environment=environment, message_id=message_id, turn=turn,
                                 only_if_idle=only_if_idle, for_run=for_run, across_conversations=across_conversations)

        if (taken := _relaunched(run_id, message, error, resend, message_id)) is None:
            raise
        return taken


#: Where the fresh runs started for a message are kept, by the run and the message id (`_relaunched`): a retry of the same send, however close
#: behind the first, finds its run there. The newest `RELAUNCHED_KEPT` are kept.
RELAUNCHED = "fault-relaunches"
RELAUNCHED_KEPT = 200


def _relaunched(run_id: str, message: str, error: Exception, resend: Callable[[str], Delivery], message_id: str | None = None) -> Delivery | None:
    """`message` taken by a fresh run of an ended run's role when queueing it raised a bug of this computer's own code
    (`fallback.code_fault`), the run's context and last report carried (`fallback.relaunch_fresh`): a repair that resumes
    nothing, so it never depends on the path that broke (2026-11-22: a resume read a field its model has not; four critic
    reports never reached their makers for a day). None: not such an error, no ended run, or no fresh run could start;
    the error is then the caller's, as it was. Called with no run lock held. Safe under retry: the fresh run is looked up and
    started under one lock, by the send's `message_id` (else the exact message): a send repeated, even while the first still starts,
    reaches the same run (`repeated`), and another message for a replaced run goes to its live successor through `resend`."""
    if not fallback.code_fault(error):
        return None
    run = reg.get_run(reg.resolve_run_id(run_id) or run_id)
    if run is None or run.kind != "process" or run.working():
        return None
    key = f"{run.run_id}:{message_id}" if message_id else None
    carried, live = None, None
    with reg.shared_state(RELAUNCHED) as (raw, replace, _keep):
        try:
            done = json.loads(raw) if raw else {}
        except ValueError:
            done = {}
        fresh = reg.get_run(run.replaced_by.run_id) if run.replaced_by is not None else None
        carried = done.get(key) if key else None
        if carried is None and fresh is not None and fresh.relaunched_from is not None and fresh.relaunched_from.cause == "fault":
            if fresh.task.startswith(f"{message}\n\n[Galaius: you continue run {run.run_id[:8]}"):   # its task opens on the message itself
                carried = fresh.run_id
            else:
                live = relations.live(fresh.run_id)
        if carried is None and live is None:
            logger.error("queueing a message for run %s raised %s: %s; a fresh run of its role takes it", run.run_id[:8], type(error).__name__, error,
                         exc_info=error)
            if (successor := fallback.relaunch_fresh(run, message, error)) is None:
                return None
            if key:
                replace(json.dumps(dict(list(done.items())[-(RELAUNCHED_KEPT - 1):]) | {key: successor}).encode())
            return Delivery(state="queued", run_id=successor, relaunched_as=successor,
                            text=f"{run.name} ({run.run_id[:8]}) could not be resumed ({type(error).__name__}: {str(error)[:200]}): a fresh run of its "
                                 f"role, {successor[:8]}, carries your message and its last report.")
    if carried is not None:
        return Delivery(state="queued", run_id=carried, relaunched_as=carried, repeated=True,
                        text=f"Already carried by the fresh run {carried[:8]} that took {run.name} ({run.run_id[:8]})'s place.")
    return resend(live)


def _queue_message(
    run_id: str, message: str, *, speaker: str, environment: dict[str, str], message_id: str | None,
    turn: agent_queue.QueuedTurn, only_if_idle: bool, for_run: str | None, across_conversations: bool = False,
) -> Delivery:
    """`queue_message`, its sender resolved and its patience for the run's lock set."""
    if message_id is not None:
        with reg.record_lock(recipient := reg.resolve_run_id(run_id) or run_id):
            if (repeat := Delivery.repeat(recipient, message_id)) is not None:
                return repeat
    if reg.get_run(speaker) is not None or reg.is_session_sender(speaker):
        named = reg.resolve_run_id(run_id) or run_id
        run_id = relations.live(named)  # a run handed off: its successor reads it
        if run_id == speaker != named:
            return Delivery(state="error", text=f"ERROR: {named[:8]} handed its work to you: you are the run it would reach.", run_id=named)
        if run_id != named and reg.get_run(run_id) is None and turn.policed:
            # Its successor waits in line, no record yet: recorded on the run named, whose dispatcher adds it to that brief.
            run_id = named
        if reg.get_run(speaker) is not None and turn.policed and not turn.event_fields().get("reports") \
                and (refused := next((why for named in (reg.resolve_run_id(run_id) or run_id, for_run) if named and (why := own_chain.refusal(speaker, named))), None)) is not None:
            return Delivery(state="error", text=f"ERROR: {refused}.", run_id=run_id)
    # His answer to a question of a run handed off since: its successor reads it, the card closes on the run that asked.
    holder = reg.resolve_run_id(run_id) or run_id
    answered = reg.question_answered(holder, message_id) if reg.get_run(speaker) is None else None
    if answered is not None and reg.get_run(taker := relations.live(holder)) is not None:
        run_id = taker
    turn = agent_queue.EditorTurn.taking(turn, reg.get_run(reg.resolve_run_id(run_id) or run_id))
    run, error = check_deliverable(run_id, sender=None if across_conversations else speaker, policed=turn.policed)
    if error:
        return Delivery(state="error", text=error, run_id=run_id)
    assert run is not None
    provider = provider_for(run.provider)
    if refused := turn.refusal(message, provider):
        return Delivery(state="error", text=f"ERROR: {refused}", run_id=run.run_id)
    with ExitStack() as locks:
        for locked_run in sorted({run.run_id, speaker, *((holder,) if answered is not None else ())} - ({speaker} if reg.is_session_sender(speaker) else set())):  # a session outside the runs has no record to lock (and `:` is no file name on Windows)
            locks.enter_context(reg.record_lock(locked_run))
        run = reg.get_run(run.run_id)
        if run is None:
            return Delivery(state="error", text=f"ERROR: no agent run {run_id!r}.", run_id=run_id)
        if only_if_idle and (run.working() or any(item.state in {"pending", "running"} for item in agent_queue.items_locked(run.run_id))):
            return Delivery(state="error", text=f"ERROR: {run.name} is busy.", run_id=run.run_id)
        offline = ""
        try:
            # A PERSON writing to a run that no longer runs IS his « Continuer » (`prepare_continue`): the
            # vendor answers the turn itself, instead of what this PC remembers of an earlier refusal
            # answering for it. Only a person's — an agent's message would ask again on every send
            # (the account switched, then « continue » typed: the button's path
            # was the only one that dropped the memory, so the message was refused « … is in quota cooldown »).
            if reg.get_run(speaker) is None:
                run.prepare_continue()
            # A turn resumed as it was begun (`QueuedTurn.policed` False: an editor conversation's) has no policy to read.
            _, criterion, model, reasoning = policy_for_continuation(run, provider, environment) if turn.policed else (None, None, None, None)
        except Coded as policy_error:
            return Delivery(state="error", text=f"ERROR: {policy_error}", run_id=run.run_id, refusal=refusal_of(policy_error))
        except CatalogOffline:
            # His words are never lost to a link that is down: the message is recorded and waits, and the dispatcher
            # resolves the model again when it starts the turn (`_fresh_policy`, which waits the same way).
            criterion = model = reasoning = None
            offline = OFFLINE_WAIT
        if turn.policed and _session_id(run) is None:
            return Delivery(
                state="error", text="ERROR: provider session identity is unavailable; not queued.",
                run_id=run.run_id,
            )
        if message_id is not None and (repeat := Delivery.repeat(run.run_id, message_id)) is not None:
            return repeat  # queued meanwhile, by another process
        message_id = message_id or secrets.token_hex(16)
        origin = reg.get_run(speaker)
        if isinstance(turn, agent_queue.MessageTurn) and turn.files:
            if origin is None:
                return Delivery(state="error", text="ERROR: only an agent run hands over files by key.", run_id=run.run_id)
            try:
                turn = turn.hand(speaker, run.run_id)
            except ValueError as handed_error:
                return Delivery(state="error", text=f"ERROR: {handed_error}", run_id=run.run_id)
        entry = turn.entry(message, origin)
        kind = None if origin is None or entry is None else relations.relation(origin, run, message, reports=turn.event_fields().get("reports", ()))
        if kind is Relation.REPORT:
            turn = turn.as_report()  # answering an ask: never an ask itself, whatever its sender chose
        # A task for a maker to a run of a critic role is one of its rounds on that maker's work (`CriticRounds`): past the
        # cap an agent's is refused; an answer or a note is no round. The asker is the process's run (`asking_run`).
        rounds = CriticRounds.here()
        task = kind is not Relation.REPORT and not turn.event_fields().get("fyi")
        asker = asking_run() or (speaker if origin is not None else None)
        maker = rounds.maker_of(run.agent, for_run=for_run, asker=asker, critic=run.run_id) if task else None
        asked_in = turn_of(asker)
        if (capped := rounds.refusal(run.agent, maker, asker=asker, turn=asked_in, text=message, critic=run.run_id, named=for_run is not None)) is not None:
            return Delivery(state="error", text=f"ERROR: {capped}", run_id=run.run_id)
        panel = rounds.open_panel(run.agent, maker, asker=asker, turn=asked_in)   # read before it is queued: the critic is at work on it then
        try:
            # The queue intent is durable before either transcript append. A crash after this
            # point leaves a recoverable pending item instead of an invisible message.
            item = agent_queue.enqueue_locked(
                run.run_id, message_id=message_id, sender=speaker, turn=turn,
            )
        except agent_queue.CorruptQueueStateError as queue_error:
            return Delivery(state="error", text=f"ERROR: {queue_error}", run_id=run.run_id)
        if item is None:
            return Delivery(
                state="error", text=f"ERROR: {run.name}'s message queue is full.",
                run_id=run.run_id,
            )
        if speaker == reg.PERSON_SENDER:  # not the runtime's own resume (`reg.SYSTEM_SENDERS`), not a run
            reg.note_hand_resume_locked(run)  # his message answers an ending that needed him
        if run.held_at is not None and (origin is None or (origin.held_at is None and speaker in run.askers)):
            # A person's message (his « Continuer » included), or work from a run it works for that runs, releases a
            # stop's hold: what waited is delivered first, then this. Anything else waits with it.
            reg._merge_record_locked(run.run_id, {"held_at": None})
        if for_run is not None:
            reg.note_asker_locked(run.run_id, for_run)
        rounds.note(run.agent, maker, run.run_id, asker=asker, turn=asked_in, panel=panel)
        if kind is Relation.OTHER and speaker in relations.works_for(reg.get_run(run.run_id) or run):
            kind = Relation.ASKER  # its message asks (`enqueue_locked`): the run now works for it
        recorded_id = None if entry is None else reg.record_message_event_locked(
            from_run=speaker, to_run=run.run_id, text=entry, event_id=message_id, for_run=for_run, relation=kind, **turn.event_fields(),
        )
        if answered is not None and recorded_id is not None:
            reg.settle_question_locked(holder, answered, message)  # his answer to a question it put to him: its card closes
        if entry is not None and recorded_id is None:
            agent_queue.mark_locked(
                run.run_id, item.id, "failed", error="message transcript entry was not recorded",
            )
            return Delivery(
                state="error", text=f"ERROR: could not record the message to {run_id!r}.",
                run_id=run.run_id,
            )
        if run.working() and model is not None:
            if run.model != model or run.requested_criterion != criterion or run.reasoning != reasoning:
                # Informational only. Effective values change when dispatcher starts the turn.
                reg._merge_record_locked(run.run_id, {
                    "pending_model": model,
                    "pending_criterion": criterion,
                    "pending_reasoning": reasoning,
                })
        return Delivery.queued(run, item, waits=offline)


def wait_for_start(delivery: Delivery, *, timeout: float = 10.0, interval: float = 0.2, grace: float = 1.5) -> str | None:
    """Give the detached dispatcher `timeout` seconds to START the resumed turn; the reason when it
    could not, None otherwise.

    The reason is the queue item's own error (policy, catalog, a provider that would not spawn,
    a child that died at once). None means the turn's provider child is alive (its reply follows
    on its own), the item already replied, or the deadline passed with the item still unclaimed —
    the ask stays queued and the run's record tells the rest. What lets `galaius agents send`
    exit 1 within seconds of a refused resume instead of printing "Queued". A child counts as
    started only once it has lived `grace` seconds: one that dies on arrival (a CLI refusing, a
    missing session) is caught here, not reported as queued.
    """
    if delivery.state != "queued" or delivery.queue_id is None:
        return None
    deadline = time.monotonic() + timeout
    alive_since: float | None = None
    while True:
        item = next((i for i in agent_queue.items_seen(delivery.run_id) if i.id == delivery.queue_id), None)
        if item is None:
            return "queued delivery disappeared"
        if item.state in ("failed", "cancelled", "uncertain"):
            agent_queue.heard(item.message_id)
            return item.error or f"queued delivery {item.state}"
        if item.state in ("handed", "replied"):
            return None
        run = reg.get_run(delivery.run_id)
        if item.state == "running" and run is not None and run.process_running():
            alive_since = alive_since if alive_since is not None else time.monotonic()
            if time.monotonic() - alive_since >= grace:
                return None
        else:
            alive_since = None
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def read_by_agent(delivery: Delivery) -> bool:
    """Whether its run's agent may have read it (`agent_queue.READ`): a turn that did not start cleanly may
    still be acting on it, so it is never handed to another run."""
    item = next((item for item in agent_queue.items(delivery.run_id) if item.id == delivery.queue_id), None)
    return item is not None and item.state in agent_queue.READ


#: How long a sender waits for its message to be read, then (in all) for the answer, before it is told where they stand (`_stands`): an
#: agent CLI cuts a tool call with no word for 30 min, and calls it makes one after the other each wait for the one before.
READ_WITHIN = 60.0
ANSWERED_WITHIN = 1500.0


async def _settled(delivery: Delivery) -> agent_queue.QueueItem | None:
    """The item of `delivery` once nothing more comes of it, or as it stands when its sender has waited long enough."""
    waiting = asyncio.ensure_future(agent_queue.wait_for_item(delivery.run_id, delivery.queue_id))
    try:
        await asyncio.wait({waiting}, timeout=READ_WITHIN)
        if not waiting.done() and any(item.id == delivery.queue_id and item.state == "running" for item in agent_queue.items_seen(delivery.run_id)):
            await asyncio.wait({waiting}, timeout=ANSWERED_WITHIN - READ_WITHIN)
        if waiting.done():
            return waiting.result()
        return next((item for item in agent_queue.items_seen(delivery.run_id) if item.id == delivery.queue_id), None)
    finally:
        waiting.cancel()


def _stands(delivery: Delivery, item: agent_queue.QueueItem) -> str:
    """Where a message its recipient has not answered stands, and how its sender gets the answer without waiting here."""
    from galaius.agents.spawn_line import SpawnLine   # noqa: PLC0415 - circular: the line imports this module

    run, to = reg.get_run(delivery.run_id), delivery.run_id[:8]
    brought = reg.get_run(item.sender) is not None and not (isinstance(item.turn, agent_queue.MessageTurn) and item.turn.fyi)
    answer = "Its answer comes to you by itself as a message: go on without it, or end your turn." if brought else f"Read its answer with agent_events({to})."
    if item.state == "running":
        since = f" at {datetime.fromtimestamp(item.started_at):%H:%M}" if item.started_at is not None else ""
        return f"Delivered: {to} read it{since} and is still at work. {answer}"
    if run is not None and run.working():
        why = "it is at work, and reads it at its next step or once its turn ends"
    else:
        why = SpawnLine.here().waits(delivery.run_id) or "its turn is about to start"
    return f"Waiting, not read yet: {why}. The message is kept and its turn starts by itself: never send it again. {answer}"


async def wait_for_reply(delivery: Delivery) -> str:
    """Wait for one durable item and return only the reply after its message anchor; past `READ_WITHIN` unread or `ANSWERED_WITHIN`
    unanswered, where it stands (`_stands`), the delivery still `queued`."""
    if delivery.queue_id is None:
        delivery.state = "error"
        return "ERROR: queued delivery has no persisted queue id."
    try:
        item = await _settled(delivery)
    except agent_queue.CorruptQueueStateError as error:
        delivery.state = "error"
        return f"ERROR: {error}"
    if item is None:
        delivery.state = "error"
        return "ERROR: queued delivery disappeared."
    if item.state in agent_queue.ACTIVE:
        return f"{delivery.text}\n{await asyncio.to_thread(_stands, delivery, item)}"
    if item.state == "cancelled":
        delivery.state = "error"
        return "ERROR: queued delivery was cancelled."
    if item.state == "handed":
        delivery.state = "error"
        return f"ERROR: no reply here: the message is {item.error}; its reply comes from that run."
    if item.state == "failed":
        await asyncio.to_thread(agent_queue.heard, item.message_id)
        delivery.state = "error"
        return f"ERROR: queued delivery failed. {item.error}".strip()
    if item.state == "uncertain":
        delivery.state = "error"
        return f"ERROR: queued delivery is uncertain. {item.error}".strip()
    anchor = item.raw_index
    if anchor is None:
        delivery.state = "error"
        return "ERROR: queued delivery has no persisted attempt anchor; resend explicitly."
    replies = [
        event.text for event in reg.events_from(delivery.run_id, anchor)
        if (event.kind == "text" or (event.kind == "done" and event.final_text)) and event.text.strip() and not event.quiet
    ]
    if not replies:
        delivery.state = "error"
        return "ERROR: resumed agent exited without a reply event."
    delivery.state = "replied"
    origin = reg.get_run(delivery.run_id)
    header = origin.handoff_header() if origin is not None else ""
    return f"{delivery.text}\n{header}{community.shown(origin, replies[-1])}"


def retract(run_id: str, message_id: str, *, by: StopActor | None) -> RetractOutcome:
    """Take back message `message_id` its person sent run `run_id` (owner 2026-11-04 « i wanted to stop / remove that
    message or do something, but i couldn't »): still waiting → never read (`unread`); the one that opened the turn at
    work now → that turn alone stops (`stopped`: what waits behind it stays queued, the run held only when nothing does),
    with the agents it started (under the run, before the next message was read); read otherwise (by a turn at work on
    another ask, or a turn that ended) → `after`. Once read, the run is told at its next step or turn
    (`agent_queue.withdrawn_note_locked`). Asked again: the same outcome, a stop that did not land tried again.
    `stopped` only once its item reads stopped (`agent_queue.WITHDRAWN_STOPPED`); the agents its turn started are swept
    again on each call. `unknown`: no message of that id reached the run here."""
    run_id = reg.resolve_run_id(run_id) or run_id
    with reg.record_lock(run_id):
        run = reg.get_run(run_id)
        if run is None:
            return "unknown"
        record, item, _made = agent_queue.withdraw_locked(run_id, message_id, working=run.working())
        if record is None or item is None:
            return "unknown"
        if record.outcome != "stopped":
            return record.outcome
        current = agent_queue.item_locked(run_id, item.id)
        stopped = current is not None and current.state == "cancelled" and current.error == agent_queue.WITHDRAWN_STOPPED   # by an earlier call
        # Else its own turn still at work (the same attempt): stopped now, under the lock, never a turn claimed since.
        if not stopped and not (current is not None and current.state == "running" and current.attempt_token == item.attempt_token and run.working()
                                and agent_queue.alone_in_turn(current, agent_queue.items_locked(run_id))   # a retry: it read none since
                                and reg.stop(run_id, by=by, expected_lifecycle_token=run.lifecycle_token, item_id=item.id)):
            # Nothing stopped (its turn ended first, or a call cut off before its stop): it reads read, the run told.
            agent_queue.keep_withdrawn_locked(run_id, message_id, record := record.model_copy(update={"outcome": "after"}))
            return record.outcome
        since = item.started_at or record.at
        until = min((other.started_at for other in agent_queue.items_locked(run_id) if other.started_at is not None and other.started_at > since), default=float("inf"))
    # The agents its turn started on it, each under its own lock once the run's is released (sorted locks elsewhere).
    tree = reg.stored_tree(reg.conversation_of(run_id))
    below, frontier = set(), {run_id}
    while frontier:
        frontier = {other.run_id for other in tree if other.parent_run_id in frontier and other.run_id not in below}
        below |= frontier
    for other in tree:
        if other.run_id in below and since <= other.started_at < until and other.working():
            reg.stop(other.run_id, by=by)
    return "stopped"


#: Why a process `systemd-run` started may not send or spawn as no run (`Caller.unowned`).
UNOWNED = ("this command runs in a unit systemd-run started, outside every run: it acts as no run and is not the person. "
           "Run it from your own run, or let the person run it in his terminal.")
#: Said to a process in a scope named for a run that nothing vouches for just now (`Caller.unvouched`).
UNVOUCHED = ("this command runs in a scope named for a run, which this computer's user manager did not vouch for in time and "
             "whose process tree does not lead to that run: it acts as no run and is not the person. Run it again from your own run.")


def no_one() -> str | None:
    """Why the process asking acts as no run and is not the person either (`Caller.unowned`): `UNOWNED`, or `UNVOUCHED`
    when only an answer is missing; None when it is someone."""
    caller = Caller.current()
    if not caller.unowned():
        return None
    return UNVOUCHED if caller.unvouched() else UNOWNED


def sender_id(environment: Mapping[str, str] | None = None) -> str:
    """Who a message from this caller is from: the run it acts as (`Caller`: its run scope first), else an agent CLI's
    session outside galaius's runs (`reg.session_sender`: a coordinator in an editor writing through `galaius agents send`
    is never the person), else the person; a process `systemd-run` started is none of these (`ValueError`, `UNOWNED`)."""
    environ = Caller.environ(environment)
    if (run := environ.get("GALAIUS_RUN_ID")) is not None and run:
        return run
    if environment is None and (refused := no_one()) is not None:
        raise ValueError(refused)
    # Read from the process when it is this one's own (`Asker`: an agent CLI among its ancestors), else from the environment named.
    if Asker.here().outside_runs if environment is None else any(environ.get(name) for name in Caller.THREAD):
        return reg.session_sender(next((value for name in Caller.THREAD if (value := environ.get(name))), ""))
    return reg.PERSON_SENDER


class Asker(BaseModel):
    """Who asks from this process, read from the process alone, never from a variable it could set or clear: `run` the
    run whose scope or process tree it lives in (`Caller.scope_run`, `reg.ancestor_run`); else `session` when it is an
    agent CLI's conversation the person opened himself (`_own_session`: his editor's, his terminal's); else `anonymous`
    when it is any other agent's process outside galaius's runs (an agent CLI under a daemon, an agent conversation's
    variable, a `systemd-run` unit, a process working for every run); else `person`, the person at a terminal (`here`).
    What a gate judges is `asking`: `here`, and the recorded run a process outside every run names by its variable; the
    one reading behind what a start may reach, a role's relation (`spawn_line.Spawn.reach`, `relation_refusal`) and
    `galaius agents require-role` (owner 2026-11-08 « We need to actually control them correctly »). A process of the
    same user can still leave every tree (`setsid` from an editor's agent, then read as the person, whom no relation
    refuses): a guardrail, not a boundary."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["person", "run", "session", "anonymous"]
    #: The run asking (`run`), and the role it asks as: its own, None for a community entry's run or a run of no role;
    #: a `session`'s is `COORDINATOR`.
    run_id: str | None = None
    role: str | None = None
    #: What the process alone reads as (`here`), when its run is named only by its variable (`asking`): the variable holds
    #: it to that run in every gate, and never makes an agent's process that run where being it grants an act (`may_do`).
    outside: Literal["person", "session", "anonymous"] | None = None

    #: The role a session the person opened himself asks as: the one heading his conversations, so every role answering
    #: a coordinator run answers the coordinator he talks to in his editor (owner 2026-12-21 « some of them need to talk to
    #: each other to know things about the projects »; that day three directors refused the editor session he worked in).
    COORDINATOR: ClassVar[str] = "main"

    @classmethod
    def here(cls) -> Asker:
        caller = Caller.current()
        if Caller.serves_none() or caller.unowned():
            return cls(kind="anonymous")
        scoped = Caller.scope_run(caller.pid)
        run = reg.get_run(scoped) if scoped is not None else reg.ancestor_run()
        if run is not None:
            return cls(kind="run", run_id=run.run_id, role=run.agent if run.community is None else None)
        above = cls._agent_above(caller.pid)
        if scoped is None and above is not None and person_opened(above):
            return cls(kind="session", role=cls.COORDINATOR)
        if scoped is not None or caller.in_agent_conversation() or above is not None:
            return cls(kind="anonymous")
        return cls(kind="person")

    @classmethod
    def asking(cls) -> Asker:
        """Who asks a gate from this process, read once at its edge: the one `spawn_line.Spawn.reach` judges and the spawn
        keeps for its relation (`Spawn.relation_refusal`), and the one `galaius agents require-role` answers for. The run
        `asking_run` names asks as that run: the one `here` reads, and, for a process outside every run's scope and tree,
        the run `GALAIUS_RUN_ID` names when it has a record (a process its run let go of stays held to what that run
        does, never read as the person); a run with no record here asks as no role. No run asking: `here`. A process
        that is no one (`no_one`: a unit `systemd-run` started, a scope nothing vouches for) is refused (`ValueError`)."""
        if (refused := no_one()) is not None:
            raise ValueError(refused)
        here = cls.here()
        if (asking := asking_run()) is None:
            return here
        run = reg.get_run(asking)
        return cls(kind="run", run_id=asking, role=run.agent if run is not None and run.community is None else None,
                   outside=here.kind if here.kind != "run" else None)

    def may_do(self, role: str) -> bool:
        """Whether it passes an act reserved to `role` (`galaius agents require-role`): the person, or a run of that role.
        A run named only by its variable (`outside`) passes as that role where the process itself is the person's (he
        gains nothing by naming a run, and is held to its role); an agent's process outside galaius's runs never becomes
        a run by a variable (code-reviewer r1 B1: no variable makes a process the deployer)."""
        if self.outside is None:
            return self.person or self.role == role
        return self.outside == "person" and self.role == role

    @staticmethod
    def _agent_above(pid: int) -> int | None:
        """The nearest agent CLI (`AgentProvider.binary`) among `pid`'s ancestors; None when it has none. In no run's
        tree and running where his own programs run (`person_opened`), it is a session he opened himself: a run's CLI
        lives in its run's scope, the PC runner's and a `systemd-run` unit's in a service."""
        binaries = {provider.binary for provider in PROVIDERS.values()}
        return next((ancestor for ancestor, _ in process_ancestry(pid) if process_program(ancestor) in binaries), None)

    @property
    def person(self) -> bool:
        return self.kind == "person"

    @property
    def outside_runs(self) -> bool:
        """An agent asking from no run of galaius's (`session`, `anonymous`): what it sends is a session's, never the person's."""
        return self.kind in ("session", "anonymous")

    def said(self) -> str:
        """Who it is, in a sentence."""
        if self.run_id is not None:
            run = f"run {reg.short_id(self.run_id)}" + (f" ({self.role})" if self.role else "")
            return run if self.outside in (None, "person") else f"an agent outside galaius's runs, naming {run} by a variable,"
        if self.kind == "session":
            return f"a session the person opened ({self.role})"
        return "the person" if self.person else "an agent outside galaius's runs"


def asking_run() -> str | None:
    """The run asking from this process: the run whose scope it lives in (`Caller.scope_run`: `env -u`, a cleared parent,
    `setsid` change nothing there), else the running run it descends from (`reg.ancestor_run`, where runs have no scope),
    else the run `GALAIUS_RUN_ID` names when it has a record (a process its run let go of: a queue's wake); None for the
    person at a terminal."""
    if Caller.serves_none():
        return None
    if (scoped := Caller.scope_run(Caller.current().pid)) is not None:
        return scoped
    if (run := reg.ancestor_run()) is not None:
        return run.run_id
    sender = sender_id()
    return sender if sender != reg.PERSON_SENDER and reg.get_run(sender) is not None else None


def send_refusal(run_id: str, *, cross_project: bool = False) -> str | None:
    """Why this process (`asking_run`) may not message run `run_id`: the run it reaches (`relations.live`) works for
    another project (`relations.foreign_project`). `cross_project` lifts it at the person's terminal only
    (`relations.person_override_refusal`)."""
    if (refused := no_one()) is not None:
        return refused
    if cross_project:
        return relations.person_override_refusal()
    target = reg.resolve_run_id(run_id)
    return relations.foreign_project(asking_run(), relations.live(target)) if target is not None else None
