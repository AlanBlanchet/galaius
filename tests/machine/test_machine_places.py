"""Levels from the web, as the PC answers signed requests (`galaius.machine.places.places.PlaceDesk`):
a change applies at once, a widening never past the home folder's insides, hidden names or
credential stores; every change lands in the PC's own log with its digest; browsing lists folder
names inside the home folder, file names only with the PC's opt-in; a review can be read or
dropped from the web, never accepted."""

import asyncio
import hashlib
import hmac
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from galaius_core import MACHINE_AGENT_REQUESTS, MachineFence, NoCandidate, OwnFault
from galaius_core.wire import internals
from galaius.agents.run import ModelUnavailable
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.faults import said_of
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.places.levels import NEVER_GRANTABLE
from galaius.machine.places.place_reviews import PlaceReviews
from galaius.machine.places.places import PlaceDesk

pytestmark = pytest.mark.usefixtures("directory_backend")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    for folder in ("docs/reports", "notes", "photos"):
        (home / folder).mkdir(parents=True)
    (home / "notes" / "todo.txt").write_text("buy milk")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for key, folder in (("XDG_DATA_HOME", ".local/share"), ("XDG_CONFIG_HOME", ".config")):
        monkeypatch.setenv(key, str(home / folder))  # the runner's own folders sit in the home folder, as on a real PC
    return home


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    entries: list[dict] = []
    monkeypatch.setattr(MachineRunner, "audit", staticmethod(lambda log, entry: entries.append({"log": log, **entry})))
    return entries


@pytest.fixture
def runner(home: Path, tmp_path: Path) -> MachineRunner:
    runner = MachineRunner(config_path=tmp_path / "config" / "machine.json")
    runner.reviews = PlaceReviews(root=tmp_path / "reviews")
    runner.save(MachineConfig(server_url="http://127.0.0.1:8817", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="read_only",
                              working_directory=home, places={"docs": "write"}))
    return runner


def _ask(runner: MachineRunner, op: str, **fields) -> dict:
    """`op` as the server sends it: signed with the machine's key; the PC's answer."""
    config = runner.load()
    unsigned = MACHINE_AGENT_REQUESTS.validate_python({"id": str(uuid4()), "machine": {"id": str(config.machine_id)}, "workspace_id": str(config.workspace_id), "op": op,
                                                      "initiator_account": str(uuid4()), "expires_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(),
                                                      "signature": "0" * 64, **fields}).model_dump(mode="json", exclude={"signature"})
    key = hashlib.sha256(config.token.get_secret_value().encode()).digest()
    signed = {**unsigned, "signature": hmac.new(key, json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()}

    class Socket:
        sent: list[dict] = []

        async def send(self, text: str) -> None:
            self.sent.append(json.loads(text)["result"])

    socket = Socket()
    asyncio.run(runner._answer_agent_request(socket, config, signed))
    return socket.sent[-1]


@pytest.mark.parametrize(("path", "refused"), [("notes", None), ("photos/id_rsa", "credential stores"), ("pictures", "is a link")])
def test_a_signed_web_widening_applies_at_once_never_on_a_link_or_a_credential_store(runner: MachineRunner, home: Path, logged: list[dict], path: str, refused: str | None) -> None:
    (home / "pictures").symlink_to(home / "photos")
    answer = _ask(runner, "place_level", path=path, level="read")
    if refused is None:
        assert answer["error"] is None and answer["change"] is None and runner.load().places == {"docs": "write", "notes": "read"}
        assert logged[-1]["method"] == "web-widen" and logged[-1]["digest"] == answer["digest"]
    else:
        place_log = [entry for entry in logged if entry["log"] == "places.log"]
        assert refused in answer["error"] and runner.load().places == {"docs": "write"} and place_log[-1]["method"] == "web-refused"


def test_the_home_folder_itself_never_opens_from_the_web(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    """A working directory above the home folder: the home folder and its siblings stay closed to the web."""
    runner.update(lambda config: config.model_copy(update={"working_directory": home.parent}))
    (home.parent / "elsewhere").mkdir(exist_ok=True)
    assert "own folders" in _ask(runner, "place_level", path=home.name, level="read")["error"]
    assert "only on this PC" in _ask(runner, "place_level", path="elsewhere", level="read")["error"]
    assert _ask(runner, "place_level", path=f"{home.name}/notes", level="read")["error"] is None


def test_a_web_narrowing_applies_at_once(runner: MachineRunner, logged: list[dict]) -> None:
    answer = _ask(runner, "place_level", path="docs/reports", level="see")
    assert answer["change"] is None and runner.load().places == {"docs": "write", "docs/reports": "see"}
    assert logged[-1]["method"] == "web-narrow" and len(logged[-1]["digest"]) == 64


def test_browsing_lists_folder_names_and_file_names_only_with_the_pcs_opt_in(runner: MachineRunner, logged: list[dict]) -> None:
    assert {entry["name"]: entry["kind"] for entry in _ask(runner, "place_browse")["browse"]} == {"docs": "folder", "notes": "folder", "photos": "folder"}
    runner.update(lambda config: config.model_copy(update={"browse": True}))
    assert {entry["name"] for entry in _ask(runner, "place_browse", path="notes")["browse"]} == {"todo.txt"}


def test_a_review_is_read_and_dropped_from_the_web(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    review_id = runner.reviews.stage_file("notes", home / "notes", ("todo.txt",), b"buy oat milk", origin="workflow", run_id=uuid4())
    [listed] = _ask(runner, "place_reviews")["reviews"]
    assert listed["state"] == "ready" and listed["files"] == [{"path": "todo.txt", "change": "changed", "size": 12}]
    read = _ask(runner, "place_review", review_id=str(review_id))
    assert "+buy oat milk" in read["lines"]
    _ask(runner, "place_discard", review_id=str(review_id))
    assert runner.reviews.list() == () and (home / "notes" / "todo.txt").read_text() == "buy milk"


def test_a_write_that_fails_halfway_is_in_the_log(runner: MachineRunner, home: Path, logged: list[dict], monkeypatch: pytest.MonkeyPatch) -> None:
    import galaius.machine.places.place_reviews as module

    def full(*_: object) -> None:
        raise OSError("no space left on device")
    monkeypatch.setattr(module, "write_plain", full)
    runner.update(lambda config: config.with_place("notes", "write_on_review"))
    review_id = runner.reviews.stage_file("notes", home / "notes", ("todo.txt",), b"buy oat milk", origin="workflow", run_id=uuid4())
    [review] = runner.reviews.list()
    with pytest.raises(OSError, match="no space"):
        PlaceDesk(runner).keep(review_id, review.digest, None)
    [entry] = [entry for entry in logged if entry.get("op") == "review"]
    assert (entry["outcome"], entry["method"], entry["digest"]) == ("failed", "web", review.digest)


def test_a_review_is_kept_from_the_web_by_the_digest_read_there(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    runner.update(lambda config: config.with_place("notes", "write_on_review"))
    review_id = runner.reviews.stage_file("notes", home / "notes", ("todo.txt",), b"buy oat milk", origin="workflow", run_id=uuid4())
    [read] = _ask(runner, "place_review", review_id=str(review_id))["reviews"]
    refused = _ask(runner, "place_accept", review_id=str(review_id), digest="0" * 64)
    assert refused["refusal"] == {"kind": "review", "reason": "digest"} and (home / "notes" / "todo.txt").read_text() == "buy milk"
    kept = _ask(runner, "place_accept", review_id=str(review_id), digest=read["digest"])
    assert kept["digest"] == read["digest"] and (home / "notes" / "todo.txt").read_text() == "buy oat milk"
    assert _ask(runner, "place_accept", review_id=str(review_id), digest=read["digest"])["refusal"]["reason"] == "gone"
    assert [(entry["method"], entry["outcome"]) for entry in logged if entry.get("op") == "review"] == [("web", "refused"), ("web", "accepted"), ("web", "refused")]


@pytest.mark.parametrize(("level", "outside", "reason"), [("write", False, "folder_closed"), ("hidden", False, "folder_closed"), ("write_on_review", True, "pc_only")])
def test_the_web_keeps_nothing_in_a_folder_it_may_not_open(runner: MachineRunner, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, outside: bool, reason: str) -> None:
    review_id = runner.reviews.stage_file("notes", home / "notes", ("todo.txt",), b"buy oat milk", origin="workflow", run_id=uuid4())
    [review] = runner.reviews.list()
    runner.update(lambda config: config.with_place("notes", level))
    if outside:
        monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
        monkeypatch.setenv("USERPROFILE", str(tmp_path / "elsewhere"))
    assert _ask(runner, "place_accept", review_id=str(review_id), digest=review.digest)["refusal"]["reason"] == reason
    assert (home / "notes" / "todo.txt").read_text() == "buy milk" and len(runner.reviews.list()) == 1


def test_a_machine_file_from_before_levels_keeps_its_folders_as_sandboxes(runner: MachineRunner) -> None:
    values = json.loads(runner.config_path.read_text())
    values.pop("places")
    values["file_roots"] = ["notes"]
    runner.config_path.write_text(json.dumps(values))
    assert runner.load().places == {"notes": "sandbox"}


def test_a_narrowing_stops_every_fenced_agent_turn_running_now(runner: MachineRunner, home: Path, logged: list[dict], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Its next turn is built from the narrowed levels; the turn running now is not left with the
    old ones. A widening stops nothing."""
    from galaius.agents import registry as reg
    from galaius.isolation.fence import FenceSpec
    spec = FenceSpec(working_directory=home, levels_file=runner.config_path, start=home / "docs", state=tmp_path / "state")
    fenced, loose = reg.AgentRun(run_id="fenced", provider="claude", name="a", fence=spec), reg.AgentRun(run_id="loose", provider="claude", name="b")
    stopped: list[str] = []
    monkeypatch.setattr(reg, "running_runs", lambda: [fenced, loose])
    monkeypatch.setattr(reg, "stop", lambda run_id, **_: stopped.append(run_id) or True)
    _ask(runner, "place_level", path="notes", level="read")
    assert stopped == []
    _ask(runner, "place_level", path="docs", level="read")
    assert stopped == ["fenced"] and logged[-1]["op"] == "stopped" and logged[-1]["runs"] == ["fenced"]


def test_a_fault_of_this_pcs_own_making_never_travels_to_the_web() -> None:
    """Whatever breaks here, the web is told plain words. A contract fault's text names fields and
    types (« 1 validation error for MachineFence … », which the Data page showed on 2026-10-15); a
    refusal raised here is already written for a reader and travels as it is."""
    try:
        MachineFence(platform="linux", available=False, on=False, reason="x" * 401)
    except ValidationError as error:
        # What it was DOING and the KIND of fault — the web reader is a continent from this PC and could act on
        # neither « son journal, sur ce PC, dit pourquoi » alone.
        said = said_of(error, doing="driving_agent").said
        assert said == OwnFault(doing="driving_agent", fault="contract").said
        assert said.startswith("this computer could not build its answer") and not internals(said)
        # No field, no class, no file, no path of the dump; short enough for one line of a status.
        assert not {"MachineFence", "reason", "string_too_long", "validation"} & set(said.split()) and len(said) < 160
        # A traceback or a bare `KeyError` is the other kind: its code failed, said so, its text left in the log.
        gone = said_of(KeyError("token"), doing="reading_data").said
        assert gone == OwnFault(doing="reading_data", fault="code").said and not internals(gone)
    assert said_of(PermissionError("file query targets another machine")).said == "file query targets another machine"
    assert said_of(FileNotFoundError(2, "No such file or directory"), "docs/report.md").said == "docs/report.md: No such file or directory"
    timed_out = said_of(subprocess.TimeoutExpired(["bwrap", "--ro-bind", "/srv/private-folder"], 5.0)).said
    assert timed_out == "a program this computer ran took longer than 5s" and "private-folder" not in timed_out
    # Typed first, whatever its words or kind (code-review r2 2026-10-30: a candidate named `NotImplementedError` turned a
    # typed `no_candidate` into an own fault), and an OS error with no words is typed too, never English alone.
    typed = said_of(ModelUnavailable(NoCandidate(), "claude: NotImplementedError in its probe"))
    assert (typed.refusal, typed.said) == (NoCandidate(), OwnFault(doing="answering_web", fault="code").said)
    assert said_of(OSError()).refusal == OwnFault(doing="answering_web", fault="code")


def _folder(runner: MachineRunner, path: str, add: bool = True) -> dict:
    return _ask(runner, "script_folder", path=path, add=add)


def test_a_script_folder_is_added_and_removed_from_the_web(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    runner.update(lambda config: config.model_copy(update={"remote_settings": True}))
    added = _folder(runner, "notes")
    assert added["error"] is None and added["script_folders"] == [{"path": "notes", "usable": True}] and runner.load().script_roots == ("notes",)
    assert runner.load().permission_ceiling == "read_only"   # what may run is not the web's to change
    assert [(entry["op"], entry["outcome"], entry["digest"]) for entry in logged if entry["log"] == "places.log"] == [("script_folder", "applied", added["digest"])]
    (home / "notes").rename(home / "moved")
    assert _ask(runner, "script_folders")["script_folders"] == [{"path": "notes", "usable": False}]
    runner.update(lambda config: config.model_copy(update={"remote_settings": False}))
    assert _folder(runner, "notes", add=False)["script_folders"] == [] and runner.load().script_roots == ()   # removing never needs the switch


@pytest.mark.parametrize("typed", ["scripts/", "./scripts", "scripts/./a", "scripts/a/..", "ABSOLUTE", "link", "way/a"])
def test_a_folder_typed_at_the_pc_in_any_form_is_listed_kept_and_removed_from_the_web(runner: MachineRunner, home: Path, logged: list[dict], typed: str) -> None:
    (home / "scripts/a").mkdir(parents=True)
    (home / "link").symlink_to(home / "scripts")
    (home / "way").symlink_to(home / "scripts")
    typed = str(home / "scripts") if typed == "ABSOLUTE" else typed
    runner.update(lambda config: config.model_copy(update={"remote_settings": True, "script_roots": (typed, "/srv/elsewhere")}))
    (listed,) = _ask(runner, "script_folders")["script_folders"]   # one no web page can name is not offered
    assert listed["path"] in {"scripts", "scripts/a", "link"} and listed["usable"] == (typed != "link")
    assert _folder(runner, "notes")["script_folders"] == [listed, {"path": "notes", "usable": True}]
    if typed != "link":
        assert _folder(runner, listed["path"])["refusal"]["reason"] == "already"
    assert _folder(runner, listed["path"], add=False)["script_folders"] == [{"path": "notes", "usable": True}]
    assert runner.load().script_roots == ("/srv/elsewhere", "notes")


def test_nothing_is_saved_when_the_page_cannot_be_told(runner: MachineRunner, home: Path, logged: list[dict], monkeypatch: pytest.MonkeyPatch) -> None:
    from galaius.machine.places.script_desk import ScriptDesk

    runner.update(lambda config: config.model_copy(update={"remote_settings": True}))
    monkeypatch.setattr(ScriptDesk, "view", staticmethod(lambda config: (_ for _ in ()).throw(PermissionError("unreadable"))))
    assert _folder(runner, "notes")["error"] and runner.load().script_roots == ()
    assert [entry["outcome"] for entry in logged if entry["log"] == "places.log"] == ["refused"]


def test_removing_a_script_folder_opens_nothing_to_agents_while_the_web_may_change_nothing(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    (home / "work/s").mkdir(parents=True)
    held = {"remote_settings": False, "script_roots": ("work/s",), "agent_roots": ("work",)}
    runner.update(lambda config: config.model_copy(update=held))
    assert _folder(runner, "work/s", add=False)["refusal"]["reason"] == "web_off" and runner.load().script_roots == ("work/s",)
    runner.update(lambda config: config.model_copy(update={"remote_settings": True}))
    assert _folder(runner, "work/s", add=False)["script_folders"] == [] and runner.load().script_roots == ()


def test_a_folder_is_the_same_whatever_name_the_system_gives_it(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from galaius.machine.places.script_desk import ScriptDesk

    (home / "dev/a").mkdir(parents=True)
    real = os.path.samefile
    monkeypatch.setattr(os.path, "samefile", lambda a, b: real(str(a).replace("Dev", "dev"), str(b).replace("Dev", "dev")))   # as macOS answers
    assert ScriptDesk._overlaps(home / "Dev/a", home / "dev") and ScriptDesk._overlaps(home / "Dev", home / "dev/a") and ScriptDesk._overlaps(home / "Dev", home / "dev")
    assert not ScriptDesk._overlaps(home / "Dev", home / "notes")


#: The folders no place may be on the system this test runs on: each system has its own.
SYSTEMS_OWN = next(paths for system, paths in NEVER_GRANTABLE.home.items() if sys.platform.startswith(system))


@pytest.mark.parametrize(("path", "reason"), [
    ("docs", "in_use"), ("docs/reports", "in_use"), ("review", "in_use"), ("agents/one", "in_use"), ("agents", "in_use"), ("held", "already"), ("nowhere", "gone"), ("notes/todo.txt", "gone"),
    ("photos/id_rsa", "never"), (SYSTEMS_OWN[0], "never"), (f"{SYSTEMS_OWN[-1]}/x", "never")])
def test_a_folder_that_cannot_hold_scripts_is_refused_and_nothing_is_saved(runner: MachineRunner, home: Path, logged: list[dict], path: str, reason: str) -> None:
    for folder in ("review", "agents/one", "held", "photos/id_rsa", *SYSTEMS_OWN[:1], f"{SYSTEMS_OWN[-1]}/x"):
        (home / folder).mkdir(parents=True, exist_ok=True)
    runner.update(lambda config: config.with_place("review", "write_on_review").model_copy(update={"remote_settings": True, "script_roots": ("held",), "agent_roots": ("agents/one",)}))
    before = runner.load()
    refused = _folder(runner, path)
    assert refused["refusal"]["reason"] == reason and runner.load() == before
    assert (reason != "in_use") == (refused["refusal"].get("folder") is None)
    assert [(entry["op"], entry["outcome"]) for entry in logged if entry["log"] == "places.log"] == [("script_folder", "refused")]


def test_a_folder_outside_the_home_folder_a_link_or_one_too_many_is_refused(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    (home.parent / "elsewhere").mkdir()
    (home / "link").symlink_to(home.parent / "elsewhere")
    runner.update(lambda config: config.model_copy(update={"remote_settings": True}))
    assert _folder(runner, "link")["refusal"]["reason"] in {"outside_home", "never"}
    runner.update(lambda config: config.model_copy(update={"script_roots": tuple(f"s{number}" for number in range(32))}))
    assert _folder(runner, "notes")["refusal"]["reason"] == "full"
    runner.update(lambda config: config.model_copy(update={"remote_settings": False, "script_roots": ()}))
    assert _folder(runner, "notes")["refusal"]["reason"] == "web_off" and runner.load().script_roots == ()


def test_a_script_is_read_whole_at_the_digest_picked_or_not_at_all(runner: MachineRunner, home: Path, logged: list[dict]) -> None:
    from galaius_core import SCRIPT_TEXT_MAX
    scripts = home / "scripts"
    scripts.mkdir()
    runner.update(lambda config: config.model_copy(update={"script_roots": ("scripts",)}))

    def asked(name: str, content: bytes | None, digest: str | None = None) -> dict:
        if content is not None:
            (scripts / name).write_bytes(content)
        return _ask(runner, "script_text", path=f"scripts/{name}", digest=digest or hashlib.sha256(content or b"").hexdigest())
    read = asked("job.py", "print('é')\r\n".encode())
    assert read["script"] == {"path": "scripts/job.py", "digest": hashlib.sha256("print('é')\r\n".encode()).hexdigest(), "size": 13, "text": "print('é')\r\n"}
    for name, content, digest, reason in (("job.py", b"print(2)", "0" * 64, "changed"), ("gone.py", None, None, "gone"), ("odd.sh", b"echo \xff", None, "not_text"), ("nul.sh", b"echo\0", None, "not_text"),
                                          ("long.py", b"#" * (SCRIPT_TEXT_MAX + 1), None, "too_long"), (".env", b"KEY=1", None, "never"), ("id_rsa", b"key", None, "never")):
        answer = asked(name, content, digest)
        assert answer["refusal"]["reason"] == reason and answer.get("script") is None, name
    (scripts / "ok.txt").symlink_to(scripts / "id_rsa")   # in the folder itself: its harmless name hides a credential's
    hidden = _ask(runner, "script_text", path="scripts/ok.txt", digest=hashlib.sha256(b"key").hexdigest())
    assert hidden["refusal"]["reason"] == "closed" and hidden.get("script") is None
    (scripts / "link.py").symlink_to(home / "notes" / "todo.txt")
    outside = _ask(runner, "script_text", path="notes/todo.txt", digest=hashlib.sha256(b"buy milk").hexdigest())
    linked = _ask(runner, "script_text", path="scripts/link.py", digest=hashlib.sha256(b"buy milk").hexdigest())
    assert {outside["refusal"]["reason"], linked["refusal"]["reason"]} <= {"closed", "gone"} and "buy milk" not in json.dumps([outside, linked])
