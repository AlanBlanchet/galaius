"""The service desk (`galaius.machine.services.desk.ServiceDesk`): a server's six requests are answered from this PC's own
records. A request never chooses what is started, where files go, or whose run it is. Threat read of 28 Dec: the PC trusted
the message's command and id, a lent run, a run in two projects, a call run twice, services kept without number. Threat
read of the code (same day): a file the run's own fence hides, a start that held every other service, the disk bound gone
round four ways, a tool list without bound, a plan dropped under an installed service, a removal during an install, one
call id run twice at once. The service itself is the stand-in of the live rows, installed by hand in a store of the test's own."""

import json
import shutil
import sys
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from galaius_core import MACHINE_AGENT_REQUESTS, ServicePart, ServicePlan, ServiceRefused
from galaius_core.tools.mcp_found import McpPackage
from galaius_core.tools.mcp_tool import McpTool
from pydantic import ValidationError

from galaius.agents import registry as reg
from galaius.isolation.fence import FenceSpec, available
from galaius.machine.services import desk as desk_module
from galaius.machine.services.desk import ServiceDesk
from galaius.machine.services.fetch import KeptPlan
from galaius.machine.services.live import ServiceBounds
from galaius.machine.services.store import ServiceRecord, ServiceStore
from galaius.machine.services.work import ServiceWork
from tests.machine.services.test_live_service import DOUBLE, PYTHON, scopes, scopes_named

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not available()[0] or not PYTHON.is_file() or not scopes(), reason="no fence or no user scope on this PC")
SERVICE, OTHER, THIRD = ("lib." + pair * 16 for pair in ("ab", "cd", "ef"))
PROJECT, RUN = UUID(int=1), UUID(int=101)
BASE = {"machine": {"id": str(UUID(int=9))}, "workspace_id": str(UUID(int=8)), "initiator_account": str(UUID(int=7)), "expires_at": "2099-01-01T00:00:00Z", "signature": "0" * 64}
TOOLS = tuple(McpTool(name=name, description=f"{name} (stand-in)", input_schema={"type": "object"}) for name in ("remember", "recall", "write", "fill", "ask_model", "flood", "sleep", "spawn", "where", "count", "deaf", "hold", "close"))


class Run:
    """What the registry says of one run."""

    def __init__(self, cwd: Path, status: str = "running", lent: bool = False, fence: FenceSpec | None = None) -> None:
        self.cwd, self.status, self.subscription, self.fence = str(cwd), status, type("Pinned", (), {"lent": lent})(), fence


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A desk whose store holds the stand-in as three installed services, and a registry of the test's own runs."""
    store = ServiceStore(root=tmp_path / "data" / "pc-services")
    runs: dict[str, Run] = {str(RUN): Run(tmp_path / "project")}
    (tmp_path / "project").mkdir()
    monkeypatch.setattr(reg, "get_run", lambda run_id: runs.get(run_id))
    made = ServiceDesk(store=store, work=tmp_path / "data" / "pc-services-work", bounds=ServiceBounds(memory=400 << 20, tasks=64, file=8 << 20, call=20, folder=1 << 20, files=20))
    for service in (SERVICE, OTHER, THIRD):
        plan = ServicePlan(package=McpPackage(kind="pypi", identifier="stand-in", version="1.0.0"), command="stand-in", parts=(ServicePart(name="stand-in", version="1.0.0", digest="sha256:" + "0" * 64, bytes=1),))
        kept = KeptPlan(plan=plan, files={}, entry="service_double:main")
        store.keep(kept)
        site = store.program(service, plan.digest) / "site"
        site.mkdir(parents=True)
        shutil.copy(DOUBLE, site / "service_double.py")
        record = ServiceRecord(service=service, package=plan.package, plan_digest=plan.digest, state="ready", tools=TOOLS)
        store.write(record.model_copy(update={"listing": store.listing(store.folders(record, kept))}))
    yield made, runs, tmp_path
    for service in (SERVICE, OTHER, THIRD):
        made.stop(service)


def call(desk: ServiceDesk, tool: str, arguments: dict | None = None, *, service: str = SERVICE, run: UUID = RUN, project: UUID = PROJECT, **changed):
    record = desk.store.record(service)
    request = MACHINE_AGENT_REQUESTS.validate_python({
        "op": "service_call", "id": str(uuid4()), **BASE,
        "service": service, "run_id": str(run), "project_id": str(project), "tool": tool, "arguments": arguments or {},
        "plan_digest": record.plan_digest if record else "0" * 64, "tools_digest": McpTool.digest(record.tools if record else ()), **changed})
    return desk.answer(request).service_answer


def moded(desk: ServiceDesk, service: str, *mode: str) -> None:
    """The stand-in installed as `service` misbehaves that way from its next start (`service_double`)."""
    record = desk.store.record(service)
    kept = desk.store.kept(record.plan_digest)
    (desk.store.program(service, record.plan_digest) / "site" / "service_double.mode").write_text(json.dumps(list(mode)))
    desk.store.write(record.model_copy(update={"listing": desk.store.listing(desk.store.folders(record, kept))}))


def asked(op: str, **fields) -> object:
    return MACHINE_AGENT_REQUESTS.validate_python({"op": op, "id": str(uuid4()), **BASE, **fields})


def within(seconds: float, act):
    began = time.monotonic()
    result = act()
    assert time.monotonic() - began < seconds
    return result


def refusal(desk: ServiceDesk, *arguments, **named) -> str:
    with pytest.raises(ServiceRefused) as refused:
        call(desk, *arguments, **named)
    assert "pc-services" not in str(refused.value)   # no sentence names a path of the program or of its folder
    return refused.value.refusal.reason


def test_a_run_s_service_keeps_its_state_hands_its_files_and_answers_a_call_id_once(desk) -> None:
    made, _, tmp_path = desk
    assert call(made, "remember", {"value": "crate"}).text == "kept" and call(made, "recall").text == "crate"
    png = "89504e470d0a1a0a0000000d49484452" + "00" * 17 + "0000000049454e44ae426082"
    answer = call(made, "write", {"name": "crate.png", "hex": png})
    assert [file.path for file in answer.files] == ["service-files/crate.png"] and (tmp_path / "project" / "service-files" / "crate.png").is_file()
    assert call(made, "write", {"name": "model.blend", "bytes": 10}).files_left == 1
    counted = str(uuid4())
    assert call(made, "remember", {"value": "one"}, id=counted).text == "kept" and call(made, "remember", {"value": "two"}).text == "kept"
    assert call(made, "remember", {"value": "one"}, id=counted).text == "kept" and call(made, "recall").text == "two"   # asked again: its kept answer, nothing run


@pytest.mark.parametrize(("changed", "reason"), [
    ({"plan_digest": "f" * 64}, "digest_differs"),                    # another plan than the one installed here
    ({"tools_digest": "f" * 64}, "list_moved"),
    ({"tool": "format_disk"}, "list_moved"),                          # a tool this PC never read
    ({"run_id": str(UUID(int=404))}, "run_unknown"),
    ({"service": "lib." + "99" * 16}, "not_installed"),
])
def test_a_call_that_names_what_this_pc_does_not_have_starts_nothing(changed: dict, reason: str, desk) -> None:
    made, _, _ = desk
    arguments = {"tool": "recall", **changed}
    with pytest.raises(ServiceRefused) as refused:
        record = made.store.record(SERVICE)
        made.answer(MACHINE_AGENT_REQUESTS.validate_python({
            "op": "service_call", "id": str(uuid4()), **BASE,
            "service": SERVICE, "run_id": str(RUN), "project_id": str(PROJECT), "arguments": {}, "plan_digest": record.plan_digest, "tools_digest": McpTool.digest(record.tools), **arguments}))
    assert refused.value.refusal.reason == reason and made.held == {}


@pytest.mark.parametrize("run", [Run(Path("/"), status="finished"), Run(Path("/"), lent=True), Run(Path("/no/such/folder"))])
def test_only_a_run_at_work_here_and_its_owner_s_own_calls(run: Run, desk) -> None:
    made, runs, _ = desk
    runs[str(RUN)] = run
    assert refusal(made, "recall") == "run_unknown" and made.held == {}


@pytest.mark.parametrize("forged", ["../" + "ab" * 16, "lib.zz", "lib." + "ab" * 16 + "/../..", "lib." + "AB" * 16])
def test_a_forged_service_name_is_refused_by_its_type_and_deletes_nothing(forged: str, desk) -> None:
    made, _, tmp_path = desk
    kept = sorted(path.name for path in (tmp_path / "data" / "pc-services" / "programs").iterdir())
    for op in ("service_remove", "service_stop", "service_call"):
        with pytest.raises(ValidationError):
            MACHINE_AGENT_REQUESTS.validate_python({"op": op, "id": str(uuid4()), **BASE, "service": forged})
    with pytest.raises(ValueError):
        made.remove(forged)
    assert sorted(path.name for path in (tmp_path / "data" / "pc-services" / "programs").iterdir()) == kept


def test_one_run_one_project_and_a_third_service_waits(desk) -> None:
    made, runs, tmp_path = desk
    call(made, "remember", {"value": "a"})
    assert refusal(made, "recall", project=UUID(int=2)) == "several_projects" and made.held == {}      # the same run in another project: ended
    call(made, "remember", {"value": "b"})
    (tmp_path / "elsewhere").mkdir()
    runs[str(UUID(int=102))] = Run(tmp_path / "elsewhere")
    assert refusal(made, "recall", run=UUID(int=102)) == "several_projects"                             # the same project from another folder
    runs[str(UUID(int=102))] = Run(tmp_path / "project")
    call(made, "remember", {"value": "c"}, service=OTHER, run=UUID(int=102))
    assert refusal(made, "recall", service=THIRD) == "busy" and len(made.held) == 2


def test_a_service_that_ended_says_so_once_then_starts_again(desk, monkeypatch: pytest.MonkeyPatch) -> None:
    made, runs, _ = desk
    monkeypatch.setattr(desk_module.ServiceDesk, "WATCH", 0.3)
    call(made, "remember", {"value": "a"})
    assert refusal(made, "write", {"name": "heavy.bin", "bytes": 2 << 20}) == "folder_full" and made.held == {}   # past its folder's bound: ended at once
    assert call(made, "recall").text == "None"                         # told once; the next call starts it afresh
    made.bounds = made.bounds.model_copy(update={"idle": 0.5})         # no call for too long: the watch ends it
    for _ in range(40):
        if not made.held:
            break
        time.sleep(0.25)
    assert refusal(made, "recall") == "stopped" and call(made, "recall").text == "None"
    made.bounds = made.bounds.model_copy(update={"idle": 600.0})
    kept = runs[str(RUN)]
    runs[str(RUN)] = Run(Path("/"), status="finished")                  # its run's turn ended: its service ends with it
    for _ in range(40):
        if not made.held:
            break
        time.sleep(0.25)
    assert made.held == {}
    runs[str(RUN)] = kept                                               # the same run at work again (a next message): told once, never an empty scene found by itself
    assert refusal(made, "recall") == "stopped" and call(made, "recall").text == "None"


def test_a_call_sent_before_a_stop_and_arriving_after_it_does_not_start_the_service_again(desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """A gift taken back between the server's check and the PC's start: the stop comes first, the call it raced comes after."""
    made, _, _ = desk
    call(made, "remember", {"value": "a"})
    made.answer(MACHINE_AGENT_REQUESTS.validate_python({"op": "service_stop", "id": str(uuid4()), **BASE, "service": SERVICE, "runs": [str(RUN)]}))
    assert made.held == {} and refusal(made, "recall") == "stopped" and made.held == {}
    made.answer(MACHINE_AGENT_REQUESTS.validate_python({"op": "service_stop", "id": str(uuid4()), **BASE, "service": OTHER}))      # no run named: every run
    assert refusal(made, "recall", service=OTHER) == "stopped"
    monkeypatch.setattr(desk_module.ServiceDesk, "HALT", 0.0)                                                                       # later (given again): it starts
    assert call(made, "recall").text == "None"


def test_a_changed_program_is_not_started_and_removal_leaves_nothing(desk) -> None:
    made, _, tmp_path = desk
    call(made, "write", {"name": "keep.bin", "bytes": 4})
    program = made.store.program(OTHER, made.store.record(OTHER).plan_digest)
    (program / "site" / "service_double.py").write_text("print('changed')\n")
    assert refusal(made, "recall", service=OTHER) == "digest_differs"
    made.remove(SERVICE)
    made.remove(SERVICE)
    assert made.store.record(SERVICE) is None and not (tmp_path / "data" / "pc-services" / "programs" / SERVICE).exists()
    assert not (tmp_path / "data" / "pc-services-work" / str(PROJECT) / SERVICE).exists() and made.held == {}
    assert refusal(made, "recall") == "not_installed"
    made.leave()
    assert made.services() == ()


def test_a_fenced_run_s_service_gets_and_gives_only_what_that_run_s_own_fence_allows(desk) -> None:
    """Row 1: `_run` passed the folder on and never the run's levels."""
    made, runs, tmp_path = desk
    for name in ("open/notes.txt", "private/notes.txt"):
        (tmp_path / "project" / name).parent.mkdir()
        (tmp_path / "project" / name).write_text("his own")
    spec = FenceSpec(working_directory=tmp_path, levels={"project": "write", "project/private": "hidden"}, start=tmp_path / "project", state=tmp_path / "state")
    runs[str(RUN)] = Run(tmp_path / "project", fence=spec)
    assert refusal(made, "recall", files=["private/notes.txt"]) == "file_refused"
    assert call(made, "recall", files=["open/notes.txt"]).text == "None"
    png = "89504e470d0a1a0a0000000d49484452" + "00" * 17 + "0000000049454e44ae426082"
    runs[str(RUN)] = Run(tmp_path / "project", fence=spec.model_copy(update={"reads_only": True}))       # read-only since: nothing is written for it
    answer = call(made, "write", {"name": "crate.png", "hex": png})
    assert (answer.files, answer.files_left) == ((), 1) and not (tmp_path / "project" / ServiceWork.HANDED).exists()


def test_a_start_that_takes_its_time_holds_no_other_service_and_a_stop_ends_it(desk) -> None:
    """Row 2: the start held the desk's lock, so a stop and another service's call waited as long as it did."""
    made, runs, tmp_path = desk
    runs[str(UUID(int=102))] = Run(tmp_path / "project")
    moded(made, SERVICE, "early", "0")                                   # 8 s before it is ready
    slow: list[str] = []
    starting = threading.Thread(target=lambda: slow.append(refusal(made, "recall")))
    starting.start()
    time.sleep(1.5)
    assert within(5, lambda: call(made, "recall", service=OTHER, run=UUID(int=102)).text) == "None"
    within(5, lambda: made.answer(asked("service_stop", service=SERVICE, runs=[str(RUN)])))
    starting.join(20)
    assert slow == ["stopped"] and [key[0] for key in made.held] == [OTHER]


@pytest.mark.parametrize(("mode", "tool", "arguments"), [
    ((), "hold", {"megabytes": 3, "seconds": 30}),       # deleted and kept open
    ((), "close", {"bytes": 3 << 20}),                   # under a folder with its rights removed
    (("early", str(3 << 20)), "recall", {}),             # written before it says it is ready
])
def test_the_folder_s_bound_holds_whatever_way_it_is_written_and_the_folder_is_emptied(mode: tuple[str, ...], tool: str, arguments: dict, desk) -> None:
    """Row 4, the desk's 1 MB folder: each way round it ends the service as full, and leaves a folder a next call can start in."""
    made, _, tmp_path = desk
    if mode:
        moded(made, SERVICE, *mode)
    assert within(6 if mode else 12, lambda: refusal(made, tool, arguments)) == "folder_full" and made.held == {}   # before it is ready: not 8 s later
    assert not (tmp_path / "data" / "pc-services-work" / str(PROJECT) / SERVICE).exists()
    moded(made, SERVICE)
    assert call(made, "recall").text == "None"
    made.remove(SERVICE)
    assert not (tmp_path / "data" / "pc-services-work" / str(PROJECT) / SERVICE).exists()


@pytest.fixture
def installs(desk, monkeypatch: pytest.MonkeyPatch):
    """An install whose download is the stand-in copied in place, misbehaving as the row says; `gate` holds it back."""
    made, _, _ = desk
    told: dict = {"mode": [], "gate": threading.Event()}
    told["gate"].set()

    def install(kept, target: Path, *_, **__) -> None:
        told["gate"].wait(30)
        (target / "site").mkdir(parents=True, exist_ok=True)
        shutil.copy(DOUBLE, target / "site" / "service_double.py")
        (target / "site" / "service_double.mode").write_text(json.dumps(told["mode"]))

    monkeypatch.setattr(desk_module.ServiceFetch, "install", install)
    record = made.store.record(SERVICE)
    made.remove(SERVICE)

    def start() -> None:
        made.answer(asked("service_install", service=SERVICE, package=record.package.model_dump(), plan_digest=record.plan_digest))

    def state() -> tuple[str, str | None] | None:
        for _ in range(120):
            now = made.store.record(SERVICE)
            if now is None or now.state != "installing":
                break
            time.sleep(0.25)
        return None if now is None else (now.state, now.refusal.reason if now.refusal else None)

    return made, told, start, state


@pytest.mark.parametrize(("mode", "ends"), [
    ([], ("ready", None)),
    (["early", str(3 << 20)], ("refused", "folder_full")),      # row 4: it wrote while its tools were read, and nothing weighed it
    (["tools", "513", "10"], ("refused", "too_big")),           # row 5: one list broke the list of every service
    (["tools", "500", "7000"], ("refused", "too_big")),
])
def test_an_install_reads_its_tools_under_the_same_bounds_as_a_call(mode: list[str], ends: tuple[str, str | None], installs) -> None:
    made, told, start, state = installs
    told["mode"] = mode
    start()
    assert state() == ends and made.held == {}


def test_removing_a_service_while_it_is_installed_ends_the_install_and_leaves_no_record(installs) -> None:
    """Row 11: the install went on, then wrote a « refused » record of a service that was no longer there."""
    made, told, start, state = installs
    told["gate"].clear()
    start()
    assert made.store.record(SERVICE).state == "installing"
    made.answer(asked("service_remove", service=SERVICE))
    told["gate"].set()
    time.sleep(3)
    assert made.store.record(SERVICE) is None and SERVICE not in {said.service for said in made.services()}
    assert not (made.store.root / "programs" / SERVICE).exists()
    start()                                                              # asked again afterwards: installed
    assert state() == ("ready", None)


def test_a_plan_an_installed_service_names_is_kept_however_many_others_are_looked_at(desk) -> None:
    """Row 7: 32 other plans read, and the installed one answered `not_installed` while its state said ready."""
    made, _, _ = desk
    for number in range(ServiceStore.PLANS + 8):
        plan = ServicePlan(package=McpPackage(kind="pypi", identifier=f"other-{number}", version="1.0.0"), command="other", parts=(ServicePart(name=f"other-{number}", version="1.0.0", digest="sha256:" + "0" * 64, bytes=1),))
        made.store.keep(KeptPlan(plan=plan, files={}, entry="other:main"))
    assert call(made, "recall").text == "None"
    assert len(list((made.store.root / "plans").glob("*.json"))) <= ServiceStore.PLANS + 1


def test_a_call_id_arriving_twice_at_once_runs_once(desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same id, the second arriving while the first is not answered yet: it ran again (read, not tried, by the reader)."""
    made, _, _ = desk
    assert call(made, "count").text == "1"
    handed = ServiceWork.hand
    monkeypatch.setattr(ServiceWork, "hand", lambda *arguments: time.sleep(1.5) or handed(*arguments))   # the first is back from the service, not yet kept
    counted, first = str(uuid4()), []
    under_way = threading.Thread(target=lambda: first.append(call(made, "count", id=counted).text))
    under_way.start()
    time.sleep(0.7)
    assert refusal(made, "count", id=counted) == "busy"
    under_way.join(10)
    monkeypatch.setattr(ServiceWork, "hand", handed)
    assert first == ["2"] and call(made, "count", id=counted).text == "2" and call(made, "count").text == "3"


@pytest.mark.parametrize(("mode", "stopped"), [
    (("bad_error",), False),            # an answer the protocol does not allow
    (("full_pipe",), False),            # a write of ours it never reads
    (("deaf",), False),
    (("early", str(3 << 20)), False),   # full before it is ready
    (("early", "0"), True),             # stopped, then removed, while it starts
])
def test_after_any_failed_or_stopped_start_no_process_of_it_is_left_and_no_place_is_kept(mode: tuple[str, ...], stopped: bool, desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Last read, blocking: three calls left three services running that neither `held` nor `starting` knew, 31 MB in a 1 MB
    folder; a removal ended none, and the limit of two never counted them."""
    made, _, tmp_path = desk
    monkeypatch.setattr(desk_module.LiveService, "READY", 5.0)
    moded(made, SERVICE, *mode)
    ended: list[object] = []

    def asking() -> None:
        try:
            ended.append(call(made, "recall").text)
        except ServiceRefused as refused:
            ended.append(refused.refusal.reason)
        except Exception as error:  # noqa: BLE001 — the row says what a call ended as, whatever it is
            ended.append(type(error).__name__)

    thread = threading.Thread(target=asking, daemon=True)
    thread.start()
    if stopped:
        time.sleep(1.5)
        assert [starting.live is not None for starting in made.starting.values()] == [True]      # known to the desk as soon as it exists
        within(5, lambda: made.remove(SERVICE))
    thread.join(25)
    assert not thread.is_alive() and ended and ended[0] in {"stopped", "timed_out", "folder_full"}
    made.remove(SERVICE)
    assert (made.held, made.starting) == ({}, {}) and scopes_named(made.units) == []
    assert not (tmp_path / "data" / "pc-services-work" / str(PROJECT) / SERVICE).exists()


def test_a_desk_ends_what_its_own_data_folder_left_behind_and_nothing_of_another_galaius(desk) -> None:
    """Two galaius of one person (his own and a copy, a test PC, two test runs) share his service manager: the start of one
    ended the live services of the other."""
    made, _, tmp_path = desk
    assert call(made, "remember", {"value": "kept"}).text == "kept"
    live = next(iter(made.held.values())).live
    ServiceDesk(store=ServiceStore(root=tmp_path / "elsewhere" / "pc-services"), work=tmp_path / "elsewhere" / "work").sweep()   # another galaius starts
    time.sleep(1)
    assert live.alive and call(made, "recall").text == "kept"
    ServiceDesk(store=made.store, work=made.work).sweep()            # this data folder's own runner starts again: what the old one left is ended
    for _ in range(20):
        if not live.alive:
            break
        time.sleep(0.25)
    assert not live.alive


def test_removing_the_last_service_of_a_plan_leaves_nothing_of_it_on_the_disk(desk) -> None:
    """Both parts run together: after « Désinstaller » the plan's file and the project's empty work folder were still there."""
    made, _, tmp_path = desk
    data = tmp_path / "data"
    digest = made.store.record(SERVICE).plan_digest
    call(made, "write", {"name": "keep.bin", "bytes": 4})
    made.remove(SERVICE)
    assert (data / "pc-services" / "plans" / f"{digest}.json").is_file()          # two other services are started from that plan
    assert not (data / "pc-services-work" / str(PROJECT)).exists()
    made.remove(OTHER)
    made.remove(THIRD)
    assert not (data / "pc-services").exists() and not (data / "pc-services-work").exists() and data.is_dir()
