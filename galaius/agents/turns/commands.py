"""What a short `galaius agents …` command that writes does and prints, once for its two callers: the command line (`galaius.cli`), and
this computer's tool server for a native `galaius` (`rust/front`, `agents::ask`), which asks it instead of starting a Python process.

The server runs it as its caller (`Caller`: that process's environment, folder and scope), as it runs that caller's tools."""

import asyncio
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Annotated, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from galaius_core import MachineRefusal, RefusedLine

from galaius.account.caller import Caller
from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.gateway.directors_thread import Ask, AskRefused, HardToUndo, directs
from galaius.agents.policy import PolicyError
from galaius.agents.providers import provider_for
from galaius.agents.run import load_policy, run_agent
from galaius.agents.spawn_line import Admission, Continued, Spawn, SpawnLine
from galaius.agents.turns import call_title
from galaius.machine.peer import overflow

#: How long, in seconds, the command line watches a new agent for its vendor's refusal (`--quota-window`).
QUOTA_WINDOW = 20.0
_MESSAGE_ID = re.compile(r"[A-Za-z0-9._:-]{1,160}")


class Printed(BaseModel):
    """What a command prints on its output, and its exit code."""

    model_config = ConfigDict(frozen=True)

    out: str = ""
    err: str = ""
    code: int = 0


class NotSent(ValueError):
    """What goes with a message cannot be had: its words are the refusal."""


def refused_lines(sentence: str, refusal: MachineRefusal | None) -> str:
    """A refusal as whoever runs the command reads it: its `ERROR:` line, then, typed, its reason as one `RefusedLine`."""
    said = f"ERROR: {sentence}" if not sentence.startswith("ERROR: ") else sentence
    return said if refusal is None else f"{said}\n{RefusedLine(refusal=refusal).model_dump_json()}"


def _said(text: str, code: int = 0) -> Printed:
    return Printed(out=f"{text}\n", code=code)


def new_work_title(title: str | None, *, fyi: bool) -> str:
    """The title of the new work a message gives (`call_title.asked`), "" for any other message, which owes none. ValueError: why it is refused."""
    held = call_title.asked(title, of_agent=False)
    if held and fyi:
        raise ValueError("a note (fyi) gives no work: leave out its title")
    return held


def given_message(run_id: str, message: str, ask: str | None, concerns: Sequence[str], hard_to_undo: HardToUndo | None, deliver: Callable[[str], messaging.Delivery]) -> messaging.Delivery:
    """`message` sent to run `run_id` by `deliver`, as new work with an `ask` in the directors' thread when it gives any (`Ask.given`, a start's
    own way): those it concerns are asked their word once it has it. ValueError: why the ask is refused, nothing sent."""
    held, asker = reg.resolve_run_id(run_id), messaging.Asker.asking()
    run = reg.get_run(relations.live(held)) if held is not None else None
    role = run.agent if run is not None and run.community is None else None
    if not ask and not concerns and not hard_to_undo and (asker.role != asker.COORDINATOR or role is None):
        return deliver(message)
    try:
        policy = load_policy()
    except PolicyError:
        if ask or concerns or hard_to_undo:
            raise AskRefused("the company's agents cannot be read now: the ask is not written, nothing was sent") from None
        return deliver(message)
    if concerns and not ask and not hard_to_undo:   # directors it had not named, for the work that run already has
        added = Ask.joined(asker, policy, role, run.run_id if run is not None else run_id, concerns)
        delivery = deliver(message)
        if delivery.state == "error":
            return delivery
        asked = added.gather(delivery.run_id, asker)
        return delivery.model_copy(update={"text": f"{delivery.text} Asked for a word on entry {added.seq}: {', '.join(asked) or 'nobody new, each was asked already'}."})
    written, said = Ask.given(asker, policy, role, message, ask, concerns, hard_to_undo, message=True)
    delivery = deliver(said)
    if delivery.state == "error":
        return delivery
    if written is not None:
        written.gather(delivery.run_id, asker)
        return delivery.model_copy(update={"text": f"{delivery.text}{written.left_out(delivery.run_id)}"})
    elif asker.run_id is not None and directs(policy, role, asker.COORDINATOR):
        return delivery.model_copy(update={"text": f"{delivery.text} {Ask.NEW_WORK}"})
    return delivery


def send(run_id: str, message: str, *, fyi: bool = False, cross_project: bool = False, message_id: str | None = None, ask: str | None = None, concerns: Sequence[str] = (), hard_to_undo: HardToUndo | None = None,
         title: str | None = None, beside: Callable[[str], Mapping[str, tuple]] | None = None) -> Printed:
    """`galaius agents send`. `beside`: the pictures and files that go with the message (`MessageTurn`'s `media`, `handed`), kept with the run
    it is given (`relations.live`), which opens them; `NotSent` when they cannot be. `title`: the message gives new work, called that on
    the record of the run that takes it (`reg.call_titled`)."""
    try:
        title = new_work_title(title, fyi=fyi)
    except ValueError as error:
        return _said(f"ERROR: {error}", code=1)
    if message_id is not None and not _MESSAGE_ID.fullmatch(message_id):
        return _said("ERROR: --message-id takes 1 to 160 letters, digits, '.', '_', ':' or '-'.", code=1)
    if (resolved := reg.resolve_run_id(run_id)) is None and (waiting := SpawnLine.here().describe(run_id)) is not None:
        return _said(f"ERROR: {run_id} has not started ({waiting}); send once it runs.", code=1)
    if (refused := messaging.send_refusal(run_id, cross_project=cross_project)) is not None:
        return _said(f"ERROR: {refused}", code=1)
    try:
        carried = beside(relations.live(resolved)) if beside is not None and resolved is not None else {}
    except NotSent as error:
        return _said(f"ERROR: {error}", code=1)
    try:
        if title and message_id is None:
            message_id = uuid.uuid4().hex   # the title is kept by the message that gave it
        # A person's send waits a bounded time for the run (`messaging.PERSON_PATIENCE`) and watches its turn start without
        # its lock: the web runs this command and gives it 60 s, past which it tells him « send timed out » with no reason
        # (a run's record lock had been wedged for hours).
        delivery = given_message(run_id, message, ask, concerns, hard_to_undo,
                                 lambda said: messaging.deliver_message(run_id, said, message_id=message_id, turn=agent_queue.MessageTurn(fyi=fyi, **carried)))
        if title and delivery.state != "error":
            reg.call_titled(delivery.run_id, title, message_id)
        refused = messaging.wait_for_start(delivery)
    except reg.RecordBusy as busy:
        return _said(f"ERROR: {busy}; the message was not recorded, send it again.", code=1)
    except AskRefused as refusal:
        return _said(f"ERROR: {refusal}", code=1)
    if refused is not None:
        return _said(f"ERROR: the resumed turn did not start: {refused}", code=1)
    waiting = SpawnLine.here().waits(delivery.run_id) if delivery.state == "queued" else None
    if delivery.state == "error":
        return _said(refused_lines(delivery.text, delivery.refusal), code=1)
    return _said(f"{delivery.text} Its turn: {waiting}" if waiting else delivery.text)


class Said(NamedTuple):
    """Where a command that goes on says its lines."""

    out: Callable[[str], object]
    err: Callable[[str], object]


#: Starts the agent: `starts(runner, registered)`, `runner` standing for `run_agent`, `registered(run_id)` called once its id is said.
Starts = Callable[[Callable[..., Awaitable], Callable[[str], None]], Awaitable[None]]


def start(said: Said, *, session_id: str | None, parent_run_id: str | None, **asked) -> Starts | None:
    """`galaius agents spawn` up to its agent's process (`asked`: a `Spawn`'s fields): None when all is said already, a run of the role
    having taken the task (`Spawn.hand_over`), another computer, or the line; else what starts it, the caller choosing where that runs.
    The run id is the last line said, whatever comes before. Refused: `ValueError` or `RuntimeError`, its words the reason."""
    with reg.session_context(session_id, parent_run_id=parent_run_id, cli_harness=True) as owner:
        if owner is None:
            said.err("Session unknown: pass --session-id for conversation-scoped listings.")
        if (provider := asked.get("provider")) is not None:
            provider_for(provider)  # an unknown name is refused here, never by a waiter later
        spawn = Spawn.asked(parent_run_id=parent_run_id, session_id=owner, **asked)
        if (refused := spawn.naming_refusal()) is not None:
            raise ValueError(refused)
        handover = spawn.hand_over()

        def forget_others(keep: str) -> None:
            if forgotten := spawn.forget_peers(keep):
                said.out(f"Forgot {', '.join(reg.short_id(run_id) for run_id in forgotten)}: one {spawn.agent or 'agent'} of the role in this conversation (--single).")

        # The hand-over's sentence on stdout too: a caller capturing only stdout sees why it was (not) continued.
        if isinstance(handover, Continued):
            said.out(f"{handover.sentence()}{spawn.left_out(handover.run.run_id)}")
            forget_others(handover.run.run_id)
            said.out(handover.run.run_id)
            return None
        if handover.why:
            said.out(handover.why)
        line = SpawnLine.here()
        spawn = spawn.model_copy(update={"beside": handover.why})
        admission = line.enter(spawn)
        if admission.ahead is not None:   # held here: another PC with a free place may take it (`overflow`)
            taken, why = overflow.take(line, admission, spawn)
            if isinstance(taken, overflow.Placed):
                said.out(taken.sentence())
                if taken.run_id:   # a start still on its way has none yet
                    said.out(taken.run_id)
                return None
            if why is not None:
                said.out(why)
            admission = taken
        if admission.ahead is not None:   # its peers stay until it starts: the next --single spawn forgets them
            said.out(f"{admission.sentence()}{spawn.left_out(admission.run_id, started=False)}")
            said.out(admission.run_id)
            return None
        predecessor = spawn.taking_over()

    def announce(run_id: str) -> None:
        forget_others(run_id)
        if (record := reg.get_run(run_id)) is not None and record.community is not None:
            said.out(record.community.started())
        if sentence := spawn.takeover_sentence(predecessor, run_id):
            said.out(sentence)
        if left := spawn.left_out(run_id).strip():
            said.out(left)
        said.out(run_id)

    async def starts(runner: Callable[..., Awaitable], registered: Callable[[str], None]) -> None:
        answered = False

        def on_record(run_id: str) -> None:
            nonlocal answered
            announce(run_id)
            answered = True
            registered(run_id)

        async def run(provider, task, **kwargs):
            return await runner(provider, task, registered=on_record, **kwargs)

        with reg.session_context(owner, parent_run_id=parent_run_id, cli_harness=True):
            line.claim(admission.run_id)   # by the process that starts it: the one that asked is returning
            try:
                launched = await line.launch(admission, spawn, run)
            except Exception as error:
                if not answered:
                    raise
                reg.fail_turn(admission.run_id, str(error) or type(error).__name__)   # its caller has its id: the record says why it failed, and reports back
                return
        if answered:
            return
        if isinstance(launched, Admission):   # held at launch: it waits in line, said why
            said.out(launched.sentence())
            said.out(launched.run_id)
        else:
            announce(launched.run_id)

    return starts


class Send(BaseModel):
    """`agents send` as a native `galaius` asks it. Its message always has an id: asked again by the command line once this server went away
    mid-way, it is recorded once."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: Literal["agents send"]
    run_id: str = Field(min_length=1)
    message: str
    fyi: bool = False
    title: str | None = None
    message_id: Annotated[str, Field(min_length=1)]

    async def run(self, answer: Callable[[Printed], None]) -> None:
        """`answer(printed)`, once: the command line ends there; what it started may go on here."""
        answer(await asyncio.to_thread(send, self.run_id, self.message, fyi=self.fyi, title=self.title, message_id=self.message_id))


class Start(BaseModel):
    """`agents spawn` as a native `galaius` asks it: a role named by its name or as a delegate, on this computer. Its defaults are the
    command line's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: Literal["agents spawn"]
    task: str
    provider: str | None = None
    agent: str | None = None
    name: str | None = None
    model: str | None = None
    cwd: str | None = None
    permission_mode: str | None = None
    delegate: str | None = None
    parent_run_id: str | None = None
    session_id: str | None = None
    for_run: str | None = None
    continues: str | None = None
    fresh: bool = False
    single: bool = False
    helper: bool = False
    title: str | None = None

    def _begin(self, said: Said) -> Starts | None:
        asker = messaging.Asker.asking()
        _, refused = Spawn.reach(asker, None, None, agent=self.agent, delegate=self.delegate, parent_run_id=self.parent_run_id,
                                 continues=self.continues)
        if refused is not None:
            raise ValueError(refused)
        asked = self.model_dump(exclude={"command", "for_run", "continues", "cwd"})
        return start(said, asker=asker, cwd=self.cwd or str(Caller.current().cwd), for_run=Spawn.named_run("--for", self.for_run),
                     continues=Spawn.named_run("--continues", self.continues), quota_window=QUOTA_WINDOW, **asked)

    async def run(self, answer: Callable[[Printed], None]) -> None:
        out, err, answered = [], [], False

        def ended(code: int = 0) -> None:
            nonlocal answered
            if not answered:
                answered = True
                answer(Printed(out="".join(f"{line}\n" for line in out), err="".join(f"{line}\n" for line in err), code=code))

        try:
            if (starts := await asyncio.to_thread(self._begin, Said(out.append, err.append))) is not None:
                await starts(run_agent, lambda run_id: ended())
        except (ValueError, RuntimeError) as error:
            err.append(f"ERROR: {error}")
            return ended(2)
        ended()


#: A command this server takes, by its `command`.
COMMAND: TypeAdapter[Send | Start] = TypeAdapter(Annotated[Send | Start, Field(discriminator="command")])
