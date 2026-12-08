"""A spawn this PC's line holds, started instead on another of its owner's PCs that has a place free, and its answers brought back.

The line waits for a place here (`spawn_line`). A run whose role works from its brief alone (`Config.agent_runs_elsewhere_roles`:
it needs neither this PC's unpushed work nor its test venue) and that has a run to answer starts at once on the other PC with
the most free places (`peer.words.place`), in that PC's folder of the same project. Its brief carries the files under
`~/.galaius/out` it names (that PC cannot read this one's) and where this PC's checkout stands; its follower (`follow`, a
process of its own, ending with the run) hands each answer it gives to the run that asked, as a child's report reaches it here
(`handback`). Every other spawn waits here as before."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from uuid import UUID

from galaius_core import AGENT_TOUCH_SCOPES, PcFleet, PcState
from pydantic import BaseModel, ValidationError

from galaius.agents import messaging
from galaius.agents import registry as reg
from galaius.agents.spawn_line import Admission, Spawn, SpawnLine
from galaius.config.settings import Config
from galaius.host.paths import UserPaths
from galaius.host.processes import process_exited, process_started
from galaius.machine.peer.client import PeerClient, PeerError, PeerUnavailable
from galaius.machine.peer.words import place, standing_folders

log = logging.getLogger(__name__)

#: The shared registry state listing the runs placed elsewhere whose follower still works (`Placed`).
STATE = "placed-elsewhere"
#: Bytes of named files a brief carries: with the task, inside a peer start's text (`PEER_TEXT_MAX`, 32 KiB).
CARRIED_MAX = 24 * 1024
#: Seconds a start elsewhere is waited for (the project being put there, a slow answer) before the spawn waits here again.
PLACE_PATIENCE = 60.0
#: Seconds each look at the run's lines waits for new ones (the server's long poll): ~180 asks an hour, under its reads cap.
FOLLOW_WAIT_SECONDS = 20.0
#: Seconds the follower pauses after its PC or the link did not answer.
FOLLOW_RETRY_SECONDS = 30.0
#: Once the run has answered, the follower ends when it writes nothing more for this long (a turn ended there; a later
#: answer of the same run, after a message sent to it, is followed only within that time).
FOLLOW_QUIET_SECONDS = 900.0
#: The follower never outlives this: past it, the run that asked is told where to read the rest.
FOLLOW_MAX_SECONDS = 24 * 3600.0
#: Each answer's share of the message handing it back (`handback.REPORT_MAX`).
ANSWER_MAX = 12_000
#: A path a brief names: absolute or under the home folder, up to the first blank or quote.
_PATH = re.compile(r"(?<![\w.])(~?/[^\s«»\"'`<>|,;()]+)")


class Placed(BaseModel):
    """A run placed on another PC for a run of this one, followed until it has answered."""

    run_id: str
    machine_id: UUID
    machine_name: str
    parent_run_id: str
    role: str
    task: str
    asked_at: float
    holder: int | None = None
    holder_started: float | None = None

    def label(self) -> str:
        return f"{self.role}, on {self.machine_name}"

    def sentence(self) -> str:
        return (f"This PC's line is full: started on {self.machine_name} instead (its report comes back to you; its lines: "
                f"galaius agents events {self.run_id} --machine {self.machine_id}).")

    def alive(self) -> bool:
        return self.holder is not None and not process_exited(self.holder) and process_started(self.holder) == self.holder_started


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
    for named in dict.fromkeys(_PATH.findall(task)):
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
    project = folders[0] if folders else None
    beneath = Path(spawn.cwd).resolve().relative_to(project.resolve()).as_posix() if project and Path(spawn.cwd).resolve().is_relative_to(project.resolve()) else ""
    stands = _checkout(spawn.cwd)
    header = [f"[Placed here by {origin}, whose agent line was full. You work in your copy of the same project, which may differ from {origin}'s."]
    if project is not None:
        header.append(f"{project.as_posix()} on {origin} is your project folder here" + (f"; the asker works in its {beneath}" if beneath and beneath != "." else "") + ".")
    if stands:
        header.append(f"{origin}'s checkout is {stands}: if yours differs, say so on your report's first line.")
    header.append("The files the task names travel below it; write your report as your final answer: it is handed back.]")
    return "\n".join([" ".join(header), "", spawn.task, *(["", files] if files else [])])


def take(line: SpawnLine, admission: Admission, spawn: Spawn, *, client: PeerClient | None = None, config: Config | None = None,
         home: Path | None = None) -> tuple[Placed | Admission, str | None]:
    """`spawn`, just put in line here (`admission`), started on another PC with a free place instead: (placed, None); or
    (its admission here, why it stays), why None when its role works from this PC (said nowhere: it is the normal wait).
    Taken out of the line before its start elsewhere (never started twice); a start refused there puts it back in line."""
    config, home = config or Config(), home or Path.home()
    role = spawn._role_name()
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
        text = brief(spawn, next((pc.name for pc in fleet.pcs if pc.this), "this PC"), home)
    except (PeerError, PeerUnavailable, ValueError, OSError) as error:
        return admission, f"not placed on another PC: {error}"
    if line.cancel(admission.run_id) is None:   # started here meanwhile, or stopped
        return admission, None
    try:
        said = place(client, str(target.id), None, text, role=role, path=None, permission=spawn.permission_mode, provider=None, model=None,
                     here=spawn.cwd, patience=PLACE_PATIENCE)
    except (PeerError, PeerUnavailable, ValueError) as error:
        return line.enter(spawn), f"not started on {target.name} ({error}); back in line here"
    placed = Placed(run_id=said.split()[0], machine_id=target.id, machine_name=target.name, parent_run_id=spawn.parent_run_id, role=role,
                    task=spawn.task.partition("\n")[0][:200], asked_at=time.time())
    _keep(placed)
    try:
        with reg.open_stderr(f"elsewhere-{placed.run_id}", append=True) as stderr:
            follower = reg.start_participant("galaius.machine.peer.overflow", placed.run_id, cwd=spawn.cwd, contain=True, stderr=stderr)
        _keep(placed.model_copy(update={"holder": follower.pid, "holder_started": process_started(follower.pid)}))
    except OSError as error:
        log.warning("the follower of %s did not start: %s", placed.run_id, error)
    return placed, None


def _seen(raw: bytes | None) -> list[Placed]:
    try:
        return [Placed.model_validate(entry) for entry in json.loads(raw or b"[]")]
    except (ValueError, ValidationError, TypeError):
        return []


def _keep(placed: Placed) -> None:
    with reg.shared_state(STATE) as (raw, replace, _keep_aside):
        entries = [entry for entry in _seen(raw) if entry.run_id != placed.run_id] + [placed]
        replace(json.dumps([entry.model_dump(mode="json") for entry in entries]).encode())


def _forget(run_id: str) -> None:
    with reg.shared_state(STATE) as (raw, replace, _keep_aside):
        replace(json.dumps([entry.model_dump(mode="json") for entry in _seen(raw) if entry.run_id != run_id]).encode())


def placed_for(parent_run_id: str) -> list[Placed]:
    """The runs placed elsewhere for run `parent_run_id` whose answer is still awaited (their follower at work)."""
    return [entry for entry in _seen(reg.shared_state_seen(STATE)) if entry.parent_run_id == parent_run_id and entry.alive()]


def hand_back(placed: Placed, text: str, index: int) -> messaging.Delivery:
    """Answer number `index` of `placed` handed to the run that asked it, once (its message id names it)."""
    body = text if len(text) <= ANSWER_MAX else text[:ANSWER_MAX] + f"\n[… clipped; whole: galaius agents events {placed.run_id} --machine {placed.machine_id}]"
    return messaging.deliver_message(
        placed.parent_run_id, f"[report of {placed.role} run {placed.run_id[:8]}, placed on {placed.machine_name}: « {placed.task[:120]} »]\n\n{body}",
        sender=reg.ELSEWHERE_SENDER, message_id=f"elsewhere-{placed.run_id}-{index}")


def follow(run_id: str, *, client: PeerClient | None = None, clock=time.monotonic, sleep=time.sleep) -> int:
    """Follow run `run_id` placed elsewhere: each answer it gives (`final`) handed back; ends once it went quiet after one,
    or past `FOLLOW_MAX_SECONDS`. How many answers were handed back."""
    placed = next((entry for entry in _seen(reg.shared_state_seen(STATE)) if entry.run_id == run_id), None)
    if placed is None:
        return 0
    client = client or PeerClient()
    cursor, answers, started = 0, 0, clock()
    heard = started
    try:
        while True:
            now = clock()
            if answers and now - heard > FOLLOW_QUIET_SECONDS:
                return answers
            if now - started > FOLLOW_MAX_SECONDS:
                hand_back(placed, f"No answer in {FOLLOW_MAX_SECONDS / 3600:g} h; its lines stay readable there.", answers + 1)
                return answers
            try:
                window = client.events(placed.machine_id, UUID(run_id), cursor=cursor, wait_s=FOLLOW_WAIT_SECONDS).events
            except (PeerError, PeerUnavailable) as error:
                log.warning("run %s on %s not read: %s", run_id[:8], placed.machine_name, error)
                sleep(FOLLOW_RETRY_SECONDS)
                continue
            cursor = window.cursor if window.cursor is not None else cursor
            if window.items:
                heard = clock()
            for item in window.items:
                if item.kind == "final" and item.text.strip():
                    answers += 1
                    delivery = hand_back(placed, item.text, answers)
                    if delivery.state == "error":
                        log.warning("answer %d of %s not handed back: %s", answers, run_id[:8], delivery.text)
            if not window.items:
                sleep(1.0)   # the long poll came back empty at once (an older server): never a busy loop
    finally:
        _forget(run_id)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m galaius.machine.peer.overflow RUN_ID")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    UserPaths.agents()   # the registry folder exists before the state is read
    raise SystemExit(0 if follow(sys.argv[1]) >= 0 else 1)


if __name__ == "__main__":
    main()
