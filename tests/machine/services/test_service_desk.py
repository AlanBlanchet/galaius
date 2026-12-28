"""The service desk (`galaius.machine.services.desk.ServiceDesk`): a server's six requests are answered from this PC's own
records. A request never chooses what is started, where files go, or whose run it is. Threat read of 28 Dec: the PC trusted
the message's command and id, a lent run, a run in two projects, a call run twice, services kept without number. The
service itself is the stand-in of the live rows, installed by hand in a store of the test's own."""

import shutil
import sys
import time
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from galaius_core import MACHINE_AGENT_REQUESTS, ServicePart, ServicePlan, ServiceRefused
from galaius_core.tools.mcp_found import McpPackage
from galaius_core.tools.mcp_tool import McpTool
from pydantic import ValidationError

from galaius.agents import registry as reg
from galaius.isolation.fence import available
from galaius.machine.services import desk as desk_module
from galaius.machine.services.desk import ServiceDesk
from galaius.machine.services.fetch import KeptPlan
from galaius.machine.services.live import ServiceBounds
from galaius.machine.services.store import ServiceRecord, ServiceStore
from tests.machine.services.test_live_service import DOUBLE, PYTHON, scopes

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not available()[0] or not PYTHON.is_file() or not scopes(), reason="no fence or no user scope on this PC")
SERVICE, OTHER, THIRD = ("lib." + pair * 16 for pair in ("ab", "cd", "ef"))
PROJECT, RUN = UUID(int=1), UUID(int=101)
BASE = {"machine": {"id": str(UUID(int=9))}, "workspace_id": str(UUID(int=8)), "initiator_account": str(UUID(int=7)), "expires_at": "2099-01-01T00:00:00Z", "signature": "0" * 64}
TOOLS = tuple(McpTool(name=name, description=f"{name} (stand-in)", input_schema={"type": "object"}) for name in ("remember", "recall", "write", "fill", "ask_model", "flood", "sleep", "spawn", "where"))


class Run:
    """What the registry says of one run."""

    def __init__(self, cwd: Path, status: str = "running", lent: bool = False) -> None:
        self.cwd, self.status, self.subscription, self.fence = str(cwd), status, type("Pinned", (), {"lent": lent})(), None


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
    runs[str(RUN)] = Run(Path("/"), status="finished")                  # its run ended: its service ends with it
    for _ in range(40):
        if not made.held:
            break
        time.sleep(0.25)
    assert made.held == {}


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
