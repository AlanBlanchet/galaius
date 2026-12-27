"""Levels from the web, as the PC answers signed requests (`galaius.machine.places.places.PlaceDesk`):
a change applies at once, a widening never past the home folder's insides, hidden names or
credential stores; every change lands in the PC's own log with its digest; browsing lists folder
names inside the home folder, file names only with the PC's opt-in; a review can be read or
dropped from the web, never accepted."""

import asyncio
import hashlib
import hmac
import json
import subprocess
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
