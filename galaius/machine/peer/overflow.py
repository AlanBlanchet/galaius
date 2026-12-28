"""A spawn this PC's line holds, started instead on another of its owner's PCs that has a place free, and its answers brought back.

The line waits for a place here (`spawn_line`). A run whose role works from its brief alone (`Config.agent_runs_elsewhere_roles`:
it needs neither this PC's unpushed work nor its test venue) and that has a run to answer starts at once on the other PC with
the most free places, in that PC's folder of the same project. Its brief carries the files under `~/.galaius/out` it names
(that PC cannot read this one's) and where this PC's checkout stands. Its start carries a key of its own (`Placed.key`): a start
still on its way when the spawn returns is asked again under it by the follower, never started here too. The follower (`follow`,
a process of its own, ending with the run) hands each answer to the run that asked, as a child's report reaches it here
(`handback`). The other PC's lines say no run status: an answer is a `final`, or a lone `stated` / `error` line the run then
stays quiet after (`FOLLOW_QUIET_SECONDS`). Every other spawn waits here as before."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from galaius_core import AGENT_TOUCH_SCOPES, PcFleet, PcState, PeerStarted
from pydantic import BaseModel, ValidationError

from galaius.agents import messaging
from galaius.agents import registry as reg
from galaius.agents.gateway import own_chain
from galaius.agents.spawn_line import Admission, Place, Spawn, SpawnLine
from galaius.config.settings import Config
from galaius.host.paths import UserPaths
from galaius.host.processes import process_exited, process_started
from galaius.machine.peer.client import PeerClient, PeerError, PeerUnavailable
from galaius.machine.peer.words import ON_ITS_WAY, project_standing, standing_folders

log = logging.getLogger(__name__)

#: The shared registry state listing the runs placed elsewhere whose answer is awaited (`Placed`).
STATE = "placed-elsewhere"
#: Bytes of named files a brief carries: with the task, inside a peer start's text (`PEER_TEXT_MAX`, 32 KiB).
CARRIED_MAX = 24 * 1024
#: Seconds the spawn waits for its start elsewhere (the project being put there, a slow answer) before its follower takes over.
PLACE_PATIENCE = 60.0
#: Seconds the follower asks a start still on its way again, under its key (the server's pending start lives 600 s).
PENDING_SECONDS = 600.0
#: The most seconds between two asks of a start on its way.
ASK_AGAIN = 15.0
#: Seconds each look at the run's lines waits for new ones (the server's long poll); an empty answer sooner is waited out.
FOLLOW_WAIT_SECONDS = 20.0
#: Seconds the follower pauses after its PC or the link did not answer.
FOLLOW_RETRY_SECONDS = 30.0
#: The run's turn is over when, after an answer (or a lone `stated` / `error` line), it writes nothing more for this long.
FOLLOW_QUIET_SECONDS = 900.0
#: The follower never outlives this: past it, the run that asked is told where to read the rest.
FOLLOW_MAX_SECONDS = 24 * 3600.0
#: Each answer's share of the message handing it back (`handback.REPORT_MAX`).
ANSWER_MAX = 12_000
#: A path a brief names: absolute (a drive's on Windows) or under the home folder, up to the first blank or quote; a closing
#: punctuation is not its own.
_PATH = re.compile(r"(?<![\w.])((?:~|[A-Za-z]:)?[\\/][^\s«»\"'`<>|,;()]+)")
_CLOSING = ".:;,!?"


class Placed(BaseModel):
    """A run placed on another PC for a run of this one, followed until it has answered."""

    #: Its start's idempotency key, and its id here (its run id there is not known while its start is on its way).
    key: str
    run_id: str = ""
    machine_id: UUID
    machine_name: str
    project: UUID
    parent_run_id: str
    role: str
    task: str
    #: The brief, kept while its start is on its way (asked again under `key`), "" once started.
    text: str = ""
    permission: str | None = None
    asked_at: float
    holder: int | None = None
    #: `process_started` of the holder: an int compared for equality, never a float (a Windows FILETIME, ~1.3e17, loses its
    #: last digits as one and never equals itself again: every look then saw a live follower dead and started another).
    holder_started: int | None = None

    def label(self) -> str:
        return f"{self.role}, on {self.machine_name}"

    @property
    def ref(self) -> str:
        """What names it while it has no record here (`Unstarted`): its start's key, the same before and after it started there."""
        return self.key

    def awaited(self) -> str:
        """It, as the run waiting on it reads it in a card, a list or a refusal."""
        return f"{reg.short_id(self.run_id or self.key)} {self.label()}, its answer still to come"

    def lines(self) -> str:
        return f"galaius agents events {self.run_id} --machine {self.machine_id}"

    def sentence(self) -> str:
        if not self.run_id:
            return (f"This PC's line is full: its start on {self.machine_name} is on its way (never started here too); "
                    "its report comes back to you.")
        return f"This PC's line is full: started on {self.machine_name} instead (its report comes back to you; its lines: {self.lines()})."

    def alive(self) -> bool:
        return self.holder is not None and not process_exited(self.holder) and process_started(self.holder) == self.holder_started


#: An agent a run asked that has no run record on this computer: in its line, or placed on another PC.
Unstarted = Place | Placed


def why_not(spawn: Spawn, role: str | None, roles: tuple[str, ...]) -> str | None:
    """Why `spawn` (of `role`) starts on this PC only; None when another PC may take it."""
    if role is None or role not in roles:
        return f"role {role or 'none'} works from this PC (Config.agent_runs_elsewhere_roles)"
    if spawn.parent_run_id is None:
        return "no run of this PC asked it: its report would reach nobody"
    if spawn.provider is not None or spawn.model is not None:
        return "a provider or model is named: another PC runs the model its rule picks"
    if spawn.permission_mode is not None and spawn.permission_mode not in AGENT_TOUCH_SCOPES:
        return f"permission mode {spawn.permission_mode} exists on this PC only"
    if own_chain.kept_here(spawn.parent_run_id) is not None:
        return "its asker is held to one folder, and only this PC knows which conversations are its own"
    if spawn.continues or spawn.community is not None or spawn.fence is not None or spawn.image_paths or spawn.for_run:
        return "it continues a run, hands files or is asked for another run of this PC"
    return None


def free_pc(fleet: PcFleet) -> PcState | None:
    """The other PC taking runs with the most free places (memory, then name, breaking a tie); None when none has one."""
    ready = [pc for pc in fleet.pcs if not pc.this and pc.dispatchable and (pc.places_free or 0) > 0]
    return min(ready, key=lambda pc: (-(pc.places_free or 0), -(pc.memory_free_mb or 0), pc.name), default=None)


def carried(task: str, home: Path, budget: int = CARRIED_MAX) -> str:
    """The files under `home`/.galaius/out that `task` names, as text to append to it (another PC cannot read them here).
    ValueError when they hold more than `budget` bytes or one is not text."""
    out, parts, used = (home / ".galaius" / "out").resolve(), [], 0
    for named in dict.fromkeys(found.rstrip(_CLOSING) for found in _PATH.findall(task)):
        path = Path(named.replace("~", str(home), 1) if named.startswith("~") else named).resolve()
        if not path.is_file() or not path.is_relative_to(out):
            continue
        body = path.read_bytes()
        used += len(body)
        if used > budget:
            raise ValueError(f"the files its brief names hold more than {budget // 1024} KiB")
        try:
            parts.append(f"--- {named} ---\n{body.decode()}")
        except UnicodeDecodeError:
            raise ValueError(f"{named} is not text") from None
    return "\n\n".join(parts)


def _checkout(folder: str) -> str:
    """Where the git checkout holding `folder` stands: « branch at sha », "" outside one."""
    said = [subprocess.run(["git", "-C", folder, *argv], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=False)
            for argv in (["rev-parse", "--abbrev-ref", "HEAD"], ["rev-parse", "--short=12", "HEAD"])]
    return f"{said[0].stdout.strip()} at {said[1].stdout.strip()}" if all(done.returncode == 0 for done in said) else ""


def brief(spawn: Spawn, origin: str, home: Path) -> str:
    """`spawn`'s task as another PC reads it: where it came from, how this PC's paths map to that PC's project folder,
    where this PC's checkout stands, then the task and the files it names. ValueError: the files do not fit."""
    files = carried(spawn.task, home)
    folders = standing_folders(spawn.cwd)
    project = folders[0].resolve() if folders else None
    here = Path(spawn.cwd).resolve()
    beneath = here.relative_to(project).as_posix() if project is not None and here.is_relative_to(project) else ""
    stands = _checkout(spawn.cwd)
    header = [f"[Placed here by {origin}, whose agent line was full. You work in your copy of the same project, which may differ from {origin}'s."]
    if project is not None:
        header.append(f"{project.as_posix()} on {origin} is your project folder here" + (f"; the asker works in its {beneath}" if beneath not in ("", ".") else "") + ".")
    if stands:
        header.append(f"{origin}'s checkout is {stands}: if yours differs, say so on your report's first line.")
    header.append("The files the task names travel below it; write your report as your final answer: it is handed back.]")
    return "\n".join([" ".join(header), "", spawn.task, *(["", files] if files else [])])


def _start(client: PeerClient, placed: Placed, patience: float, *, unavailable_too: bool = False, clock: Callable[[], float] = time.monotonic,
           sleep: Callable[[float], None] = time.sleep) -> PeerStarted:
    """`placed`'s start, under its key (the same start however often asked), asked again while it is on its way (`ON_ITS_WAY`;
    with `unavailable_too`, while the link does not answer) for `patience` seconds. PeerError / PeerUnavailable past it."""
    until = clock() + patience
    while True:
        try:
            return client.start(placed.machine_id, placed.project, placed.role, placed.text, path="", key=placed.key, permission=placed.permission)
        except PeerError as refused:
            if refused.refusal.code not in ON_ITS_WAY or clock() >= until:
                raise
            sleep(min(refused.refusal.retry_after_s or ASK_AGAIN, ASK_AGAIN))
        except PeerUnavailable:
            if not unavailable_too or clock() >= until:
                raise
            sleep(ASK_AGAIN)


def take(line: SpawnLine, admission: Admission, spawn: Spawn, *, client: PeerClient | None = None, config: Config | None = None,
         home: Path | None = None) -> tuple[Placed | Admission, str | None]:
    """`spawn`, just put in line here (`admission`), started on another PC with a free place instead: (placed, None); or
    (its admission here, why it stays), why None when its role works from this PC (said nowhere: it is the normal wait).
    Taken out of the line before its start elsewhere: a start refused there puts it back in line; one still on its way (or
    whose answer the link lost) is left to its follower, never started here too."""
    config, home = config or Config(), home or Path.home()
    # The role its start here would run as, never the bare name it carries: a spawn the launch cannot resolve (a delegate
    # named beside another role) is refused by its start here, and starts nowhere else under that name.
    role = resolved[1] if (resolved := spawn._role()) is not None else None
    if why_not(spawn, role, tuple(config.agent_runs_elsewhere_roles)) is not None:
        return admission, None
    assert role is not None and spawn.parent_run_id is not None
    client = client or PeerClient()
    try:
        fleet = client.fleet()
        target = free_pc(fleet)
        if target is None:
            return admission, "no other PC of yours has a free place: " + ("; ".join(f"{pc.name}: {pc.why_not or f'{pc.places_free or 0} free'}"
                                                                                   for pc in fleet.pcs if not pc.this) or "none linked")
        project = project_standing(client.projects(), standing_folders(spawn.cwd))
        text = brief(spawn, next((pc.name for pc in fleet.pcs if pc.this), "this PC"), home)
    except (PeerError, PeerUnavailable, ValueError, OSError) as error:
        return admission, f"not placed on another PC: {error}"
    if line.cancel(admission.run_id) is None:   # started here meanwhile, or stopped
        return admission, None
    placed = Placed(key=uuid.uuid4().hex, machine_id=target.id, machine_name=target.name, project=project, parent_run_id=spawn.parent_run_id,
                    role=role, task=spawn.task.partition("\n")[0][:200], text=text, permission=spawn.permission_mode, asked_at=time.time())
    try:
        started = _start(client, placed, PLACE_PATIENCE)
        placed = placed.model_copy(update={"run_id": str(started.run_id), "text": ""})
    except PeerError as refused:
        if refused.refusal.code not in ON_ITS_WAY:
            return line.enter(spawn), f"not started on {target.name} ({refused}); back in line here"
    except PeerUnavailable:
        pass   # the start may have gone through: its follower asks it again under its key
    _keep(placed)
    _follower(placed)
    return placed, None


def _follower(placed: Placed) -> Placed | None:
    """`placed`'s follower started and kept on its entry; when it cannot start, the run that asked is told where to read the
    run, and the entry dropped. The entry as kept, None when dropped."""
    try:
        with reg.open_stderr(f"elsewhere-{placed.key}", append=True) as stderr:
            follower = reg.start_participant("galaius.machine.peer.overflow", placed.key, cwd=".", contain=True, stderr=stderr)
    except OSError as error:
        _forget(placed.key)
        where = placed.lines() if placed.run_id else f"its start under key {placed.key} on {placed.machine_name}"
        _told(placed, f"Its answer cannot be brought back here (its follower did not start: {error}); read it with {where}.", "follower")
        return None
    kept = placed.model_copy(update={"holder": follower.pid, "holder_started": process_started(follower.pid)})
    _keep(kept)
    return kept


def _seen(raw: bytes | None) -> list[Placed]:
    try:
        return [Placed.model_validate(entry) for entry in json.loads(raw or b"[]")]
    except (ValueError, ValidationError, TypeError):
        return []


def _keep(placed: Placed) -> None:
    with reg.shared_state(STATE) as (raw, replace, _aside):
        entries = [entry for entry in _seen(raw) if entry.key != placed.key] + [placed]
        replace(json.dumps([entry.model_dump(mode="json") for entry in entries]).encode())


def _forget(key: str) -> None:
    with reg.shared_state(STATE) as (raw, replace, _aside):
        replace(json.dumps([entry.model_dump(mode="json") for entry in _seen(raw) if entry.key != key]).encode())


def _entry(key: str) -> Placed | None:
    return next((entry for entry in _seen(reg.shared_state_seen(STATE)) if entry.key == key), None)


def revive() -> list[Placed]:
    """Every run placed elsewhere still awaited, a follower started for each whose follower is gone (the PC restarted, a kill):
    it reads the run from its start again (an answer handed back is never handed twice: its message id); one that cannot
    start is told to the run that asked and dropped. Claimed under the state's lock, so two looks never start two followers.
    Called at every look of the machine service (`handback.EndWatch`) and by `placed_for`."""
    me = os.getpid()
    with reg.shared_state(STATE) as (raw, replace, _aside):
        entries = _seen(raw)
        dead = {entry.key for entry in entries if not entry.alive()}
        entries = [entry.model_copy(update={"holder": me, "holder_started": process_started(me)}) if entry.key in dead else entry for entry in entries]
        replace(json.dumps([entry.model_dump(mode="json") for entry in entries]).encode())
    return [kept for entry in entries if (kept := _follower(entry) if entry.key in dead else entry) is not None]


def without_record() -> dict[str, tuple[Unstarted, ...]]:
    """The agents still to come that have no run record on this computer, by the run that asked each: in this computer's
    line (`SpawnLine.waiting`), or placed on another and not answered yet. A run's records alone never say its work ended:
    every reader of that question reads this beside them (`handback.Asked`). One read of each state, without its lock;
    nothing is followed again here (`revive`, the watcher's)."""
    asked: dict[str, list[Unstarted]] = dict(SpawnLine.waiting())
    for entry in _seen(reg.shared_state_seen(STATE)):
        asked[entry.parent_run_id] = [*asked.get(entry.parent_run_id, ()), entry]
    return {parent: tuple(entries) for parent, entries in asked.items()}


def placed_for(parent_run_id: str) -> list[Placed]:
    """The runs placed elsewhere for run `parent_run_id` whose answer is still awaited (`revive`)."""
    return [entry for entry in revive() if entry.parent_run_id == parent_run_id]


def _told(placed: Placed, text: str, suffix: object) -> messaging.Delivery:
    """`text` about `placed` handed to the run that asked it, once (its message id names the run and `suffix`)."""
    body = text if len(text) <= ANSWER_MAX else text[:ANSWER_MAX] + f"\n[… clipped; whole: {placed.lines()}]"
    return messaging.deliver_message(
        placed.parent_run_id, f"[report of {placed.role} run {(placed.run_id or placed.key)[:8]}, placed on {placed.machine_name}: « {placed.task[:120]} »]\n\n{body}",
        sender=reg.ELSEWHERE_SENDER, message_id=f"elsewhere-{placed.run_id or placed.key}-{suffix}")


def hand_back(placed: Placed, text: str, index: int) -> messaging.Delivery:
    """Answer number `index` of `placed` handed to the run that asked it, once."""
    delivery = _told(placed, text, index)
    if delivery.state == "error":
        log.warning("answer %d of %s not handed back: %s", index, placed.run_id[:8], delivery.text)
    return delivery


def _resolved(placed: Placed, client: PeerClient, clock: Callable[[], float], sleep: Callable[[float], None]) -> Placed | None:
    """`placed` with its run id: its start asked again under its key while on its way; None (the asker told) when refused."""
    if placed.run_id:
        return placed
    try:
        started = _start(client, placed, PENDING_SECONDS, unavailable_too=True, clock=clock, sleep=sleep)
    except (PeerError, PeerUnavailable) as error:
        _told(placed, f"Not started on {placed.machine_name}: {error}. Ask again.", "start")
        return None
    resolved = placed.model_copy(update={"run_id": str(started.run_id), "text": ""})
    _keep(resolved)
    return resolved


def follow(key: str, *, client: PeerClient | None = None, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> int:
    """Follow the run placed elsewhere under `key`: its start resolved when still on its way, each answer it gives (`final`)
    handed back; ends once it went quiet after one (a lone `stated` or `error` line then handed back as its answer), or past
    `FOLLOW_MAX_SECONDS`. How many answers were handed back."""
    found = _entry(key)
    if found is None:
        return 0
    client = client or PeerClient()
    try:
        placed = _resolved(found, client, clock, sleep)
        if placed is None:
            return 0
        cursor, answers, started = 0, 0, clock()
        heard, last = started, None   # the last line read since the last answer: a lone stated / error line
        while True:
            now = clock()
            if now - heard > FOLLOW_QUIET_SECONDS and (answers or last is not None):
                if last is not None:
                    answers += 1
                    hand_back(placed, last.text if last.kind == "stated" else f"It ended there on an error: {last.text}", answers)
                return answers
            if now - started > FOLLOW_MAX_SECONDS:
                hand_back(placed, f"No answer in {FOLLOW_MAX_SECONDS / 3600:g} h; its lines stay readable: {placed.lines()}.", answers + 1)
                return answers
            try:
                window = client.events(placed.machine_id, UUID(placed.run_id), cursor=cursor, wait_s=FOLLOW_WAIT_SECONDS).events
            except (PeerError, PeerUnavailable) as error:
                log.warning("run %s on %s not read: %s", placed.run_id[:8], placed.machine_name, error)
                sleep(FOLLOW_RETRY_SECONDS)
                continue
            took = clock() - now
            cursor = window.cursor if window.cursor is not None else cursor
            if window.items:
                heard = clock()
            elif took < FOLLOW_WAIT_SECONDS / 2:
                sleep(FOLLOW_WAIT_SECONDS - took)   # an empty answer at once (an older server): one look per wait, never a busy loop
            for item in window.items:
                if item.kind == "final" and item.text.strip():
                    answers += 1
                    hand_back(placed, item.text, answers)
                    last = None
                elif item.kind in ("stated", "error") and item.text.strip():
                    last = item
                elif item.kind in ("step", "said", "sent"):
                    last = None
    finally:
        _forget(key)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m galaius.machine.peer.overflow KEY")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    UserPaths.agents()   # the registry folder exists before the state is read
    key = sys.argv[1]
    placed = _entry(key)
    try:
        follow(key)
    except Exception as error:   # a bug of its own: the run that asked is told where to read the run, never left waiting
        if placed is not None:
            _told(placed, f"Its follower stopped ({type(error).__name__}: {error}); read it with {placed.lines()}.", "crash")
        raise


if __name__ == "__main__":
    # Through the module every other one imports (`agent_queue`, the same).
    from galaius.machine.peer.overflow import main as served
    served()
