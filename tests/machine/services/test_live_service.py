"""A live service (`galaius.machine.services.live.LiveService`): it keeps its state between calls, uses the PC only inside
its bounds, is served its tool list and tool calls and nothing else, and leaves no process when it is ended. Threat read of
28 Dec: no limit on what it writes or keeps, a service that asks for the person's model or sends instructions. Live: a
stand-in service in the real fence and a real scope, where this PC has both."""

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
from galaius_core import ServiceRefused

from galaius.isolation.fence import available
from galaius.machine.services.live import LiveService, ServiceBounds

DOUBLE = Path(__file__).parents[2] / "fixtures" / "mcp" / "service_double.py"
PYTHON = Path("/usr/bin/python3")
SMALL = ServiceBounds(memory=400 << 20, tasks=64, file=8 << 20, call=20)


def scopes() -> bool:
    return shutil.which("systemd-run") is not None and subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "MemoryMax=64M", "true"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not available()[0] or not PYTHON.is_file() or not scopes(), reason="no fence or no user scope on this PC")


@pytest.fixture
def service(tmp_path: Path):
    work = tmp_path / "work"
    work.mkdir()
    started: list[LiveService] = []

    def start(bounds: ServiceBounds = SMALL) -> LiveService:
        argv = LiveService.fenced(PYTHON, [str(PYTHON), "-I", str(DOUBLE)], (DOUBLE.parent,), {}, work)
        started.append(LiveService.start(argv, bounds, f"galaius-service-test-{uuid4().hex[:10]}"))
        return started[-1]

    yield start, work
    for live in started:
        live.stop()


def left(live: LiveService) -> str:
    """The processes still in its scope, by the service manager's own word."""
    return subprocess.run(["systemctl", "--user", "show", f"{live.unit}.scope", "-p", "ActiveState", "--value"], capture_output=True, text=True).stdout.strip()


def test_it_keeps_its_state_between_calls_in_its_own_folder_and_leaves_nothing(service) -> None:
    start, work = service
    live = start()
    assert {tool.name for tool in live.tools()} >= {"remember", "recall"} and not hasattr(live, "instructions")
    assert live.call("remember", {"value": "crate"})[0] == "kept" and live.call("recall", {}) == ("crate", False, False)
    seen = json.loads(live.call("where", {})[0])
    assert seen == {"cwd": str(LiveService.EXCHANGE), "home": [LiveService.EXCHANGE.name], "user": "mcp"}
    live.call("write", {"name": "made.bin", "bytes": 10})
    live.call("spawn", {})
    assert (work / "made.bin").stat().st_size == 10 and SMALL.held(live.process.pid)
    live.stop()
    time.sleep(0.5)
    assert not live.alive and left(live) in {"inactive", "failed", ""}


@pytest.mark.parametrize(("tool", "arguments", "ends"), [
    ("flood", {"bytes": (4 << 20) + 10}, "stopped"),                       # one answer line too long
    ("sleep", {"seconds": 60}, "timed_out"),
])
def test_past_a_bound_it_is_ended_and_says_which(tool: str, arguments: dict, ends: str, service) -> None:
    start, _ = service
    live = start()
    with pytest.raises(ServiceRefused) as refused:
        live.call(tool, arguments)
    assert refused.value.refusal.reason == ends and not live.alive
    with pytest.raises(ServiceRefused):   # what it held is gone: never a silent fresh start
        live.call("recall", {})


@pytest.mark.parametrize(("tool", "arguments"), [
    ("write", {"name": "big.bin", "bytes": 9 << 20}),                      # one file over its size
    ("fill", {"megabytes": 700, "folder": "/tmp"}),                        # each memory-backed folder of the fence filled past the memory bound
    ("fill", {"megabytes": 700, "folder": "/home/mcp"}),
    ("fill", {"megabytes": 700, "folder": "/run"}),
])
def test_the_full_disk_stops_at_its_bound(tool: str, arguments: dict, service) -> None:
    """The kernel refuses the write (the tool fails) or ends the writer (the service is ended): never more than the bound."""
    start, work = service
    live = start()
    try:
        failed = live.call(tool, arguments)[2]
    except ServiceRefused as refused:
        failed = refused.value.refusal.reason == "stopped" and not live.alive
    assert failed
    assert not (work / "big.bin").exists() or (work / "big.bin").stat().st_size <= SMALL.file


def test_a_request_of_its_own_is_refused(service) -> None:
    start, _ = service
    assert json.loads(start().call("ask_model", {})[0])["message"] == "not served to a service"


def test_it_never_starts_where_its_bounds_cannot_be_set(service, monkeypatch: pytest.MonkeyPatch) -> None:
    start, _ = service
    monkeypatch.setattr(shutil, "which", lambda name, **_: None if name == "prlimit" else f"/usr/bin/{name}")
    with pytest.raises(ServiceRefused) as refused:
        start()
    assert refused.value.refusal.reason == "no_limits"
    monkeypatch.undo()
    monkeypatch.setattr(ServiceBounds, "asked", property(lambda self: {"memory.max": "1"}))   # the scope reads back another bound than asked
    with pytest.raises(ServiceRefused) as refused:
        start()
    assert refused.value.refusal.reason == "no_limits"
