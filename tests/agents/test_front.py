"""The native front (`rust/front`) against the Python CLI it stands in front of: the same command on two identical
registries gives the same bytes, exit code and registry effects.  The binary is built apart (`cargo build --release` in
`rust/`, or `GALAIUS_FRONT_BIN`); without it those tests skip, the ones of the Python side run everywhere."""

import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.spawn_line import Aside, SpawnLine
from galaius.agents.turns import handback
from galaius.cli.commands.agents import runs as runs_commands
from galaius.config.place_rules import PLACE_RULES
from galaius.config.settings import Config
from galaius.host.file_lock import exclusive
from galaius.host.processes import process_started
from galaius.upgrade.handoff import Handoff
from galaius.upgrade.store import RuntimeStore
from tests.support import register_run

ROOT = Path(__file__).resolve().parents[2]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
CLI = Path(sys.executable).with_name("galaius")
native = pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")
pytestmark = pytest.mark.timeout(240)


def script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def point(store: Path, active: Path) -> None:
    """The store's pointer naming `active`, a person's pin, written private as the store writes it."""
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    (pointer := store / "current.json").write_text(json.dumps({"active": str(active), "chosen": True}))
    pointer.chmod(0o600)


def entries() -> list[tuple[str, list[str], bool, int]]:
    """The whole list of runs set aside: each entry's run, what it waits on, whether it still lasts, and which waiting it
    belongs to (the rank of its `waiting_since`: waits carried into one another share it)."""
    path = reg.shared_state_path(PLACE_RULES.aside_state)
    stored = json.loads(path.read_text()) if path.exists() else []
    starts = sorted({entry["waiting_since"] for entry in stored})
    return [(entry["run_id"], entry["waits_on"], entry["left_at"] is None, starts.index(entry["waiting_since"])) for entry in stored]


def until(holds: Callable[[], bool], process: subprocess.Popen, seconds: float = 60) -> None:
    deadline = time.monotonic() + seconds
    while not holds():
        assert process.poll() is None, f"it ended first: {process.communicate()}"
        assert time.monotonic() < deadline, "never held"
        time.sleep(0.1)


def waiting_on(run_id: str) -> Callable[[], bool]:
    return lambda: any(open_ and waits == [run_id] for _, waits, open_, _ in entries())


class Computer:
    """One throw-away registry, and the two programs run against it."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home, self.children = home, []
        for name, folder in (("HOME", ""), ("GALAIUS_AGENTS_DIR", ".galaius/out/agents"), ("GALAIUS_RUNTIMES", "runtimes"),
                             ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share")):
            monkeypatch.setenv(name, str(home / folder))
        home.mkdir(parents=True)

    def at_work(self, run_id: str, **fields) -> subprocess.Popen:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(200)"])
        self.children.append(child)
        register_run(run_id, pid=child.pid, **fields)
        return child

    def ended(self, run_id: str, said: str, **fields) -> None:
        register_run(run_id, **fields)
        self.answer(run_id, said)
        reg.finish(run_id, exit_code=0, first=0)
        reg._merge_record_locked(run_id, {"status": "done", "finished_at": 200.0})

    @staticmethod
    def answer(run_id: str, said: str) -> None:
        reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
            {"type": "system", "subtype": "init", "session_id": "s"},
            {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": said})))

    def end(self, run_id: str, worker: subprocess.Popen, said: str) -> None:
        self.answer(run_id, said)
        reg._merge_record_locked(run_id, {"status": "done", "finished_at": 300.0})
        worker.kill()
        worker.wait()

    def start(self, program: str, *arguments: str, asker: str | None = None, environment: dict[str, str] | None = None, **options) -> subprocess.Popen:
        handed = dict(os.environ) | ({"GALAIUS_RUN_ID": asker} if asker else {}) | (environment or {})
        if program == "front":
            handed.setdefault("GALAIUS_FRONT_CLI", str(CLI))
        process = subprocess.Popen([str(FRONT if program == "front" else CLI), *arguments], env=handed, cwd=self.home,
                                   **({"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "stdin": subprocess.DEVNULL} | options))
        self.children.append(process)
        return process

    def said(self, process: subprocess.Popen) -> tuple[int, str, str]:
        out, err = process.communicate(timeout=120)
        return process.returncode, (out or b"").decode(), (err or b"").decode()


@pytest.fixture
def both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable]:
    """`both(scene)`: `scene(computer, program)` on a fresh computer for each program; what each returned, equal."""
    computers: list[Computer] = []

    def run(scene: Callable[[Computer, str], object]) -> object:
        seen = {}
        for program in ("python", "front"):
            computers.append(computer := Computer(tmp_path / f"{len(computers)}-{program}", monkeypatch))
            seen[program] = scene(computer, program)
        assert seen["front"] == seen["python"]
        return seen["front"]

    yield run
    for computer in computers:
        for child in computer.children:
            child.kill()
            child.wait()


@native
def test_switched_off_pinned_or_mid_upgrade_everything_goes_to_python(tmp_path: Path):
    """The ways back: `GALAIUS_FRONT=off`, a runtime pin (`galaius upgrade use`) naming another runtime as active, an
    unfinished handover, a pointer it cannot read. A stand-in runtime tells which program answered."""
    runtime, store = tmp_path / "runtime", tmp_path / "store"
    cli = script(runtime / "bin" / "galaius", 'echo "python $*"')
    metadata = runtime / "lib" / "python3" / "site-packages" / "galaius-9.9.9.dist-info" / "METADATA"
    metadata.parent.mkdir(parents=True)
    metadata.write_text("Metadata-Version: 2.3\nName: galaius\nVersion: 9.9.9\n")
    store.mkdir()

    def answer(**environment: str) -> str:
        env = dict(os.environ) | {"GALAIUS_FRONT_CLI": str(cli), "GALAIUS_RUNTIMES": str(store)} | environment
        return subprocess.run([str(FRONT), "--version"], env=env, capture_output=True, check=True, timeout=60).stdout.decode()

    assert answer() == "galaius client 9.9.9\n" and answer(GALAIUS_FRONT="off") == "python --version\n"
    (store / "current.json").write_text(json.dumps({"active": str(runtime)}))
    assert answer() == "galaius client 9.9.9\n"
    for pointer in (json.dumps({"active": str(tmp_path / "an-earlier-runtime")}), "{"):
        (store / "current.json").write_text(pointer)
        assert answer() == "python --version\n", pointer
    (store / "current.json").unlink()
    (store / "handover.json").write_text("{}")
    assert answer() == "python --version\n"


@native
def test_version_and_every_other_command_line_are_python_s(both):
    for arguments in (("--version",), ("-v",), ("agents", "list", "--all-sessions"), ("agents", "wait"), ("agents", "wait", "x", "--nope")):
        rc, out, err = both(lambda computer, program: computer.said(computer.start(program, *arguments)))
        assert (rc == 0) == (arguments[-1] not in ("wait", "--nope")), (arguments, out, err)


@native
def test_a_version_that_cannot_be_written_exits_as_python_s(both):
    def full(computer: Computer, program: str):
        with open("/dev/full", "wb") as sink:
            return computer.said(computer.start(program, "--version", stdout=sink))[0]

    def gone(computer: Computer, program: str):
        reading, writing = os.pipe()
        os.close(reading)
        try:
            return computer.said(computer.start(program, "--version", stdout=writing))[0]
        finally:
            os.close(writing)

    assert both(full) != 0 and both(gone) != 0


@native
def test_ended_runs_are_reported_alike_by_id_and_by_prefix(both):
    def scene(computer: Computer, program: str):
        computer.ended("eng-0001", "DONE: endpoint shipped.", agent="backend-engineer")
        computer.ended("rev-0001", "Verdict: PASS.", agent="code-reviewer")
        return computer.said(computer.start(program, "agents", "wait", "eng-0001", "rev", "--timeout", "20"))

    rc, out, _ = both(scene)
    assert rc == 0 and "DONE: endpoint shipped." in out and "Verdict: PASS." in out


@native
def test_what_a_command_sends_or_starts_is_the_tool_servers_answer(both, monkeypatch, request):
    """The server listening (`galaius.server.shared`), no Python process is started for it: its refusals here, on the output, the error output
    and in the exit code each command gives them."""
    said = (("send", "eng-0001", "Take the « next » one", "--fyi", "--message-id", "m-1"), ("send", "nobody", "x"),
            ("spawn", "--agent", "no-such-role", "--task", "x"), ("spawn", "x", "--provider=nope", "--fresh"), ("spawn", "x", "--for", "nobody"))

    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("eng-0001", parent_run_id="lead")
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(short := Path(tempfile.mkdtemp(prefix="g-", dir="/tmp"))))   # a socket's path holds 107 bytes
        request.addfinalizer(lambda: shutil.rmtree(short))
        (short / "galaius").mkdir(mode=0o700)
        if program == "python":
            return [computer.said(computer.start(program, "agents", *arguments, asker="lead")) for arguments in said]
        absent = script(computer.home / "r" / "bin" / "galaius", "exit 97")   # Python, were it asked; the server's place is its runtime's
        key = hashlib.sha256(f"{absent.parent.parent}\0{reg.agents_dir()}".encode()).hexdigest()[:16]
        socket = short / "galaius" / f"mcp-{key}.sock"
        server = subprocess.Popen([sys.executable, "-m", "galaius.server.shared", str(socket)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        computer.children.append(server)
        until(socket.exists, server)
        return [computer.said(computer.start(program, "agents", *arguments, asker="lead", environment={"GALAIUS_FRONT_CLI": str(absent)})) for arguments in said]

    assert [code for code, _, _ in both(scene)] == [1, 1, 2, 2, 2]


@native
def test_an_unknown_id_is_refused_alike(both):
    rc, _, err = both(lambda computer, program: computer.said(computer.start(program, "agents", "wait", "nobody", "--timeout", "20")))
    assert rc == 2 and "no agent run 'nobody'" in err


@native
def test_the_waiting_run_gives_its_place_back_and_reads_the_report_once_the_run_ends(both):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        worker = computer.at_work("rev", agent="code-reviewer")  # not its child, so the place given back is free
        waiting = computer.start(program, "agents", "wait", "rev", "--timeout", "90", asker="lead")
        until(lambda: SpawnLine.here().set_aside() == {"lead"}, waiting)
        held = entries()
        if program == "front":
            assert Path(f"/proc/{waiting.pid}/exe").resolve() == FRONT.resolve(), "no Python process while it waits"
        computer.end("rev", worker, "Verdict: PASS.")
        result = computer.said(waiting)
        assert SpawnLine.here().set_aside() == frozenset()
        return result, held, entries(), [event.text for event in reg.read_messages("lead")]

    (rc, out, _), held, after, carried = both(scene)
    assert rc == 0 and "Verdict: PASS." in out and held == [("lead", ["rev"], True, 0)] and after == [("lead", ["rev"], False, 0)] and len(carried) == 1


@native
def test_a_loop_of_short_waits_is_one_waiting(both):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("rev", agent="code-reviewer")
        seen = []
        for _ in range(3):
            seen.append((computer.said(computer.start(program, "agents", "wait", "rev", "--timeout=9", asker="lead")), entries()))
        return seen

    seen = both(scene)
    assert [after for _, after in seen] == [[("lead", ["rev"], False, 0)]] * 3
    assert all(result[0] == 1 and result[1].endswith("Still at work after 9 s: rev\n") for result, _ in seen)


@native
@pytest.mark.parametrize("second_ends", ["killed", "first-ends"])
def test_two_waits_of_one_run_at_once(both, second_ends: str):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        first_worker = computer.at_work("eng", agent="backend-engineer")
        computer.at_work("rev", agent="code-reviewer")
        first = computer.start(program, "agents", "wait", "eng", "--timeout", "90", asker="lead")
        until(waiting_on("eng"), first)
        second = computer.start(program, "agents", "wait", "rev", "--timeout", "90", asker="lead")
        until(waiting_on("rev"), second)
        both_waiting = entries()
        if second_ends == "killed":
            second.kill()
            second.wait()
        else:
            computer.end("eng", first_worker, "Done.")
            computer.said(first)
        return both_waiting, entries(), sorted(SpawnLine.here().set_aside())

    both_waiting, after, aside = both(scene)
    assert [(waits, open_) for _, waits, open_, _ in both_waiting] == [(["eng"], True), (["rev"], True)]
    assert aside == (["lead"] if second_ends == "killed" else []), after


@native
def test_a_message_for_the_waiting_run_cuts_its_wait_short(both):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("rev", agent="code-reviewer")
        waiting = computer.start(program, "agents", "wait", "rev", "--timeout", "90", asker="lead")
        until(lambda: SpawnLine.here().set_aside() == {"lead"}, waiting)
        agent_queue.enqueue("lead", message_id="m1", sender="operator")
        return computer.said(waiting), entries()

    (rc, out, _), after = both(scene)
    assert rc == 3 and "A message for you arrived" in out and out.endswith("Still at work: rev\n") and after == [("lead", ["rev"], False, 0)]


@native
@pytest.mark.parametrize("asker", ["lead", None])
def test_an_upgrade_or_a_pin_during_a_wait_changes_nothing_of_it(both, asker: str | None):
    """A wait goes on in the runtime it began in: the pointer moved to another (usable) runtime meanwhile, supervision on."""
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("rev", agent="code-reviewer")
        store = computer.home / "runtimes"
        script(store / "other" / "bin" / "python", 'echo "the other runtime answered"; exit 9')
        waiting = computer.start(program, "agents", "wait", "rev", "--timeout", "14", asker=asker, environment={"GALAIUS_SUPERVISE": "1"})
        if asker is None:
            time.sleep(8)
            assert waiting.poll() is None
        else:
            until(waiting_on("rev"), waiting)
        point(store, store / "other")
        return computer.said(waiting), entries()

    (rc, out, _), after = both(scene)
    assert rc == 1 and out == "\nStill at work after 14 s: rev\n" and after == ([("lead", ["rev"], False, 0)] if asker else [])


@native
@pytest.mark.parametrize("ignored", [False, True], ids=["interrupted", "started-ignoring-it"])
def test_an_interrupt_ends_the_wait_as_python_s_and_the_next_wait_carries_on(both, ignored: bool):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("rev", agent="code-reviewer")
        waiting = computer.start(program, "agents", "wait", "rev", "--timeout", "12", asker="lead",
                                 preexec_fn=(lambda: signal.signal(signal.SIGINT, signal.SIG_IGN)) if ignored else None)
        until(waiting_on("rev"), waiting)
        waiting.send_signal(signal.SIGINT)
        result, after = computer.said(waiting), entries()
        again = computer.said(computer.start(program, "agents", "wait", "rev", "--timeout=9", asker="lead"))
        return result, after, again, entries()

    (rc, out, err), after, _, last = both(scene)
    assert (rc, out, err) == ((1, "\nStill at work after 12 s: rev\n", "") if ignored else (130, "", ""))
    assert after == [("lead", ["rev"], False, 0)] and last == [("lead", ["rev"], False, 0)]


@native
def test_an_interrupt_while_the_list_is_locked_elsewhere_ends_the_wait_as_python_s(both):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main")
        computer.at_work("rev", agent="code-reviewer")
        lock = reg.shared_state_path(PLACE_RULES.aside_state).with_name(f"#{PLACE_RULES.aside_state}.lock")
        with exclusive(os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)):
            waiting = computer.start(program, "agents", "wait", "rev", "--timeout", "90", asker="lead")
            if program == "python":  # past its start, blocked on the lock
                until(lambda: "lock" in Path(f"/proc/{waiting.pid}/wchan").read_text(), waiting)
            else:
                time.sleep(3)
                assert waiting.poll() is None
            waiting.send_signal(signal.SIGINT)
            result = computer.said(waiting)
        return result, entries()

    assert both(scene) == ((130, "", ""), [])


@native
def test_a_run_never_set_aside_writes_no_entry(both):
    def scene(computer: Computer, program: str):
        computer.at_work("ship", agent="deployer")
        computer.at_work("rev", agent="code-reviewer")
        return computer.said(computer.start(program, "agents", "wait", "rev", "--timeout", "8", asker="ship")), entries()

    assert both(scene)[1] == []


@native
def test_a_front_started_through_a_link_keeps_its_runtime_from_pruning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    computer = Computer(tmp_path / "pc", monkeypatch)
    store = computer.home / "runtimes"
    script(store / "release" / "bin" / "galaius", f'exec "{CLI}" "$@"')
    shutil.copy2(FRONT, store / "release" / "bin" / "galaius-front")
    (link := computer.home / "launcher").symlink_to(store / "release" / "bin" / "galaius-front")
    computer.at_work("rev", agent="code-reviewer")
    waiting = subprocess.Popen([str(link), "agents", "wait", "rev", "--timeout", "30"], env=dict(os.environ), cwd=computer.home, stdout=subprocess.PIPE)
    computer.children.append(waiting)
    try:
        until(lambda: RuntimeStore(root=store).in_use() == {(store / "release").resolve()}, waiting, seconds=20)
    finally:
        for child in computer.children:
            child.kill()
            child.wait()


def answered_here(computer: Computer, program: str, *arguments: str, **options) -> tuple[int, str, str]:
    """What `program` says, no Python behind the front: what it leaves to Python fails here."""
    return computer.said(computer.start(program, *arguments, environment={"GALAIUS_FRONT_CLI": "/bin/false", "GALAIUS_FRONT_WHY": "1"}, **options))


@native
def test_the_listing_says_the_same_without_a_python_process(both):
    """Runs at work, ended by their exit, by their stream alone or by a signal, a child that names no session, another
    conversation's, older ones past the limit; asked for the caller's own conversation, for one, for the whole computer."""
    def scene(computer: Computer, program: str):
        now = time.time()

        def began(run_id: str, ago: float, **fields) -> None:
            reg._merge_record_locked(run_id, {"started_at": now - ago, **fields})

        computer.at_work("lead-0001", agent="main", session_id="talk-a")
        computer.at_work("eng-00001", agent="backend-engineer", parent_run_id="lead-0001")
        began("lead-0001", 900), began("eng-00001", 800, session_id=None)
        for run_id, code in (("rev-00001", 0), ("rev-00002", 1), ("rev-00003", -15)):
            register_run(run_id, session_id="talk-a")
            began(run_id, 700)
            computer.answer(run_id, f"Report of {run_id}: ça va, « fini » — ✓ and a line much longer than the sixty characters shown")
            reg.finish(run_id, exit_code=code, first=0)
        register_run("told-0001", session_id="talk-a")
        began("told-0001", 650, pid=2**22 - 7, pid_started=5)
        computer.answer("told-0001", "Ended with nobody watching.")
        reg.current_of("told-0001")
        computer.at_work("other-001", session_id="talk-b")
        began("other-001", 600)
        for index in range(4):
            register_run(f"old-{index:05}", session_id="talk-a")
            reg.finish(f"old-{index:05}", exit_code=0, first=0)
            began(f"old-{index:05}", 5000 - index, finished_at=now - 4000 + index)
        asked = (("--session-id", "talk-a"), ("--session-id", "talk-a", "--limit", "2"), ("--session-id", "eng-00001", "--since", "30m"),
                 ("--all-sessions",), ("--all-sessions", "--since=all", "--limit=0"))
        said = [answered_here(computer, program, "agents", "list", *arguments) for arguments in asked]
        return said + [answered_here(computer, program, "agents", "list", asker="lead-0001")]

    said = both(scene)
    assert all(rc == 0 and not err for rc, _, err in said), said
    assert "told-000" in said[0][1] and "other-00" not in said[0][1] and "older runs not shown" in said[1][1] and "old-0000" not in said[2][1] and "other-00" in said[3][1]
    assert said[5][1] == said[0][1]


@native
def test_a_run_waiting_on_its_agents_is_listed_as_python_lists_it(both):
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main", session_id="talk")
        computer.at_work("rev", agent="code-reviewer", session_id="talk")
        with SpawnLine.here().aside("lead", waits_on=["rev", "gone"]):
            just = answered_here(computer, program, "agents", "list", "--session-id", "talk")
            with SpawnLine.here()._asides() as asides:
                asides[0] = asides[0].model_copy(update={"waiting_since": time.time() - 1500})
            reg.raw_events_path("rev").write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "at it"}]}}) + "\n")
            return just, answered_here(computer, program, "agents", "list", "--session-id", "talk")

    just, flagged = both(scene)
    assert just[0] == flagged[0] == 0 and "attend ses agents, place rendue" in just[1] and "attend rev, gone depuis 25 min" in flagged[1], (just, flagged)


@native
def test_what_a_run_has_been_doing_reads_the_same(both):
    """Its tools, words and messages, those of galaius itself and of a session of his own included; an ending is Python's: the run asking
    may be owed the report. A copy of its stream older than the stream is too."""
    def scene(computer: Computer, program: str):
        computer.at_work("lead", agent="main", name="main")
        computer.at_work("eng-00001", agent="backend-engineer", parent_run_id="lead", name="backend-engineer")
        said = [{"type": "assistant", "message": {"content": [part]}} for part in (
            {"type": "text", "text": "Reading  the\nbrief — ça va"}, {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}, {"type": "text", "text": "x" * 300})]
        reg.raw_events_path("eng-00001").write_text("".join(json.dumps(line) + "\n" for line in said))
        for index, sender in enumerate(("lead", reg.PERSON_SENDER, reg.SILENCE_SENDER, f"{reg.session_sender('0123456789abcdef')}")):
            reg.record_message_event_locked(from_run=sender, to_run="eng-00001", text=f"message {index} " + "é" * 90, event_id=f"m{index}")
        reg.read_events("eng-00001")   # what keeps the copy of a run at work current
        return [answered_here(computer, program, "agents", "events", *arguments) for arguments in (("eng-00001",), ("eng", "--limit", "2"))]

    whole, few = both(scene)
    assert whole[0] == few[0] == 0 and "using Bash" in whole[1] and "← main: message 0" in whole[1] and "← the silent-run watch" in whole[1] and "session 01234567" in whole[1], whole
    assert few[1].count("\n") == 2

    def ended(computer: Computer, program: str):
        computer.ended("rev", "Verdict: PASS.", agent="code-reviewer")
        return computer.said(computer.start(program, "agents", "events", "rev"))

    assert "  done " in both(ended)[1]


@native
@pytest.mark.parametrize("arguments", [("--session-id", "nobody"), ("--since", "yesterday"), ("--foreign",), ("--limit", "-1"), ()])
def test_a_listing_the_front_cannot_prove_is_python_s(both, arguments: tuple[str, ...]):
    both(lambda computer, program: computer.said(computer.start(program, "agents", "list", *arguments)))


def test_the_rules_both_programs_read_are_settings_of_this_cli():
    assert set(PLACE_RULES.settings_read_at_default) <= set(Config.model_fields)
    assert runs_commands.agents_wait.__defaults__ == (PLACE_RULES.wait_default_timeout,)


def test_leaving_ends_every_open_wait_of_its_run_and_no_other():
    register_run("lead", agent="main")
    line = SpawnLine.here()
    with line.aside("lead", waits_on=["a"]):
        with line._asides() as asides:
            asides += [asides[0].model_copy(update={"waits_on": ["b"]}), asides[0].model_copy(update={"run_id": "other"})]
        with line.leaving("lead"):
            assert [open_ for _, _, open_, _ in entries()] == [True, True, True]
        assert [(run_id, open_) for run_id, _, open_, _ in entries()] == [("lead", False), ("lead", False), ("other", True)]


@pytest.mark.parametrize("stepped_aside", [True, False])
def test_a_wait_the_front_began_ends_the_place_it_gave_back(stepped_aside: bool):
    register_run("lead", agent="main")
    register_run("eng")
    reg.finish("eng", exit_code=0, first=0)
    with SpawnLine.here()._asides() as asides:
        asides.append(handback_entry("lead"))
    handback.wait(["eng"], timeout=0, asker="lead", stepped_aside=stepped_aside)
    assert [open_ for _, _, open_, _ in entries()] == [not stepped_aside]


def handback_entry(run_id: str):
    """An entry as the front writes it: held by this process, waiting."""
    now = time.time()
    return Aside(run_id=run_id, since=now, waiting_since=now, holder=os.getpid(), holder_started=process_started(os.getpid()))


@pytest.mark.skipif(sys.platform == "win32", reason="only the native front, a Linux program, begins such a wait; the stand-in runtime is a script")
def test_a_wait_the_front_began_stays_in_its_runtime_and_words_the_timeout_asked(monkeypatch, capsys, tmp_path: Path):
    asked: list[tuple[float, bool]] = []
    pending = handback.Waited(reports=[handback.Report(run_id="rev", agent=None, status="running", pending=True)])
    monkeypatch.setattr(handback, "wait", lambda run_ids, *, timeout, asker, stepped_aside: asked.append((timeout, stepped_aside)) or pending)
    script(tmp_path / "other" / "bin" / "python", "exit 9")
    point(tmp_path, tmp_path / "other")
    handoff = Handoff(store=RuntimeStore(root=tmp_path))
    assert handoff.target(("agents", "wait", "rev"), long_lived=False) is not None, "another runtime is active"
    monkeypatch.setenv(Handoff.front_wait, json.dumps({"timeout": 600.0, "stepped_aside": True}))
    assert handoff.target(("agents", "wait", "rev"), long_lived=False) is None
    with pytest.raises(SystemExit) as ended:
        runs_commands.agents_wait(["rev"], timeout=0.25)
    assert ended.value.code == 1 and asked == [(0.25, True)] and capsys.readouterr().out.endswith("Still at work after 600 s: rev\n")
    assert Handoff.front_wait not in os.environ, "nothing it starts inherits it"
