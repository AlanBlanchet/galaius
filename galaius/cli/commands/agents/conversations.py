"""`agents search`, `read`, `send`, `retract`, `compact` and `resume`: find a conversation and say something into a run's."""

import os
import sys
import time
from pathlib import Path
from typing import Annotated, TextIO
from cyclopts import Parameter
from galaius_core import AgentRefused, AttachedFile, HandedFile, MachineRefusal, refusal_of, IMAGE_TYPES, Coded
from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents.catalog import relations
from galaius.agents import registry as reg
from galaius.agents.conversations import ConversationAnswers
from galaius.agents.gateway.directors_thread import HardToUndo
from galaius.agents.turns.commands import NotSent, refused_lines, send
from galaius.cli.commands.agents.app import agents_app


def _said_refused(sentence: str, refusal: MachineRefusal | None, *, file: TextIO | None = None) -> None:
    """A refusal said to whoever runs the command: its `ERROR:` line, then, typed, its reason as one `RefusedLine`."""
    print(refused_lines(sentence, refusal), file=file)


@agents_app.command(name="search")
def agents_search(query: str, limit: int = 20, project: str | None = None, since: str | None = None, every_project: bool = False) -> None:
    """Search the conversations this computer holds (galaius's runs and each agent CLI's saved
    sessions) for every word of QUERY, as the `conversation_search` tool does, in the same scope."""

    answers = ConversationAnswers(environment=dict(os.environ), cwd=os.getcwd(), read_call="galaius agents read {id} --around {line}")
    print(answers.search(query, limit, project, since, every_project))


@agents_app.command(name="read")
def agents_read(conversation: str, around: int | None = None, limit: int = 50, every_project: bool = False) -> None:
    """Read one conversation `agents search` found, LIMIT lines around line AROUND (else its last), as
    the `conversation_read` tool does."""

    print(ConversationAnswers(environment=dict(os.environ), cwd=os.getcwd()).read(conversation, around, limit, every_project))


@agents_app.command(name="retract")
def agents_retract(run_id: str, message_id: str) -> None:
    """Take back message MESSAGE_ID its person sent run RUN_ID: never read when it still waits; its turn stopped when an
    agent is reading it; the run's next turn told. Prints `Withdrawn: <unread|stopped|after|unknown>.` Only the person
    takes a message back: an agent asking is refused."""

    by = reg.caller_stop_actor(os.environ)
    if by.kind == "agent":
        print("ERROR: only the person who sent a message takes it back.", file=sys.stderr)
        raise SystemExit(1)
    print(f"Withdrawn: {messaging.retract(run_id, message_id, by=by)}.")


@agents_app.command(name="send")
def agents_send(run_id: str, message: str, *, fyi: Annotated[bool, Parameter(name="--fyi")] = False,
                cross_project: Annotated[bool, Parameter(name="--cross-project")] = False,
                image_paths: Annotated[list[Path] | None, Parameter(name="--image")] = None,
                attached: Annotated[list[str] | None, Parameter(name="--attached")] = None,
                message_id: Annotated[str | None, Parameter(name="--message-id")] = None,
                ask: str | None = None, concerns: Annotated[list[str] | None, Parameter(name="--concerns")] = None,
                hard_to_undo: Annotated[HardToUndo | None, Parameter(name="--hard-to-undo")] = None,
                title: str | None = None) -> None:
    """Send a message to a running agent — it answers with its full context intact.

    How the VS Code panel lets you join the conversation instead of only watching: the agent
    resumes its own session, so it remembers what it already did and its reply lands in the same
    transcript the panel shows.

    --fyi: a one-way note (a report, an ack, a heads-up): it reads it, and its turns never report back to you for it.
    --cross-project: the person's deliberate act, at his own terminal (never from an agent run's process): a run working
    for another project than the sending run's is sent to anyway (`relations.foreign_project` refuses it otherwise).
    --image PATH (repeatable): an image the message shows, kept with the run it reaches; the agent sees it (an image
    input when its CLI takes one, else a line naming its file). MESSAGE may then be "".
    --attached KEY=NAME (repeatable): a file its person dropped in the run's conversation on the web, shown as NAME: pulled from
    the server by its key and kept with the run, which opens it by that key. MESSAGE may then be "".
    --message-id ID: the one id the message keeps end to end (the sender's own, e.g. a web outbox row): its transcript
    entry is recorded under it, and the same id sent again records and enqueues nothing.
    --title: only when the message gives it new work: what that work is, as the person reads it beside that agent, as with `agents spawn`
    (6 words at most, in the language of the person's app, no path, id or code).
    --ask, --concerns, --hard-to-undo: new work the agent heading a conversation gives a director this way, as with `agents spawn`.
    """
    def beside(live: str) -> dict[str, tuple]:
        try:
            media = reg.RunMedia.keep_files(live, image_paths) if image_paths else ()
        except (OSError, ValueError) as error:
            raise NotSent(f"--image takes an image file ({', '.join(kind.removeprefix('image/').upper() for _, kind, _ in IMAGE_TYPES)}): {error}") from error
        try:
            return {"media": media, "handed": _attached(live, attached) if attached else ()}
        except (OSError, ValueError, AgentRefused) as error:
            raise NotSent(f"--attached: {error}") from error

    printed = send(run_id, message, fyi=fyi, cross_project=cross_project, message_id=message_id, beside=beside, ask=ask, concerns=tuple(concerns or ()), hard_to_undo=hard_to_undo, title=title)
    print(printed.out, end="")
    if printed.code:
        raise SystemExit(printed.code)


def _attached(run_id: str, named: list[str]) -> tuple[HandedFile, ...]:
    """Each `KEY=NAME` kept for run `run_id`, pulled under this computer's own link to the server."""
    from galaius.machine.connection.runner import MachineRunner  # noqa: PLC0415 - only a send that names a file needs the link
    from galaius.machine.projects.workspace_copy import WorkspaceTransfers  # noqa: PLC0415

    files = tuple(AttachedFile(key=key, name=name) for key, _, name in (one.partition("=") for one in named))
    link = MachineRunner.read(MachineRunner.default_config_path())
    with WorkspaceTransfers(endpoint=link.endpoint, headers=link.authorization).pulled(files) as pulled:
        return reg.RunFiles.attach(run_id, pulled)


@agents_app.command(name="compact")
def agents_compact(run_id: str) -> None:
    """Compact an agent's conversation: its CLI replaces what was said so far with its own summary,
    freeing its context. A turn of its own: a run at work compacts once its turn ends."""

    delivery = messaging.deliver_message(run_id, "", turn=agent_queue.CompactionTurn())
    if (refused := messaging.wait_for_start(delivery)) is not None:
        print(f"ERROR: the compaction did not start: {refused}")
        raise SystemExit(1)
    print(delivery.text)
    if delivery.state == "error":
        raise SystemExit(1)


@agents_app.command(name="resume")
def agents_resume(
    run_id: list[str] | None = None, *, all_cut: bool = False, hours: float = 24.0,
) -> None:
    """Pick up agents whose run was CUT — a usage limit, an OOM kill, a reboot, a closed laptop.

    With no argument it only LISTS them (a cut run is one whose process is gone with nothing having
    recorded how it ended). `--all-cut` resumes every one it lists; naming ids resumes those.

    Resuming also drops the quota refusals remembered under an exhausted window: they were the
    reason half of these runs stopped, and they would refuse the same models again.
    """

    # Only a LISTING pays for the whole store: deriving every run re-reads every transcript, which
    # took over a minute on a real history and made a named resume time out (visual-critic r2).
    cut = [] if run_id else reg.interrupted_runs(within_hours=hours)
    targets = list(run_id or ()) or ([run.run_id for run in cut] if all_cut else [])
    if not targets:
        if not cut:
            print(f"Nothing cut in the last {hours:g} h.")
            return
        for run in cut:
            stopped = run.finished_at or run.started_at
            print(f"  {run.run_id[:8]}  {run.agent or run.name:<20} stopped {(time.time() - stopped) / 60:.0f} min ago")
        print(f"\nResume them with  galaius agents resume --all-cut  (or by id).")
        return
    refused = False
    for identity in targets:
        # A run at one of his subscription caps is refused before anything is queued, typed (`_said_refused`) for the
        # caller to word with its reset time.
        if (run := reg.get_run(reg.resolve_run_id(identity) or identity)) is not None:
            try:
                run.prepare_continue()
            except Coded as refusal:
                _said_refused(f"{identity[:8]}: {refusal}", refusal_of(refusal), file=sys.stderr)
                refused = True
                continue
        delivery = messaging.deliver_message(identity, reg.RESUME_BRIEF)
        if delivery.state == "error":
            _said_refused(f"{identity[:8]}: {delivery.text.removeprefix('ERROR: ')}", delivery.refusal, file=sys.stderr)
        else:
            print(f"{identity[:8]}: {delivery.text}")
        refused = refused or delivery.state == "error"
    if refused:
        raise SystemExit(1)
