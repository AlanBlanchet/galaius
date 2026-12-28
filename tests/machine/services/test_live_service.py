"""A live service (`galaius.machine.services.live.LiveService`): it keeps its state between calls, uses the PC only inside
its bounds, is served its tool list and tool calls and nothing else, and leaves no process when it is ended. Threat read of
28 Dec: no limit on what it writes or keeps, a service that asks for the person's model or sends instructions. Live: a
stand-in service in the real fence and a real scope, where this PC has both. Threat read of the code (same day): a service
that never reads, one that talks between calls, files deleted and kept open, bytes written before it is ready, a tool list
without bound, a scope's name used twice."""

import json
import os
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
from galaius.machine.services.work import ServiceWork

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

    def start(bounds: ServiceBounds = SMALL, *mode: str, unit: str | None = None) -> LiveService:
        argv = LiveService.fenced(PYTHON, [str(PYTHON), "-I", str(DOUBLE), *mode], (DOUBLE.parent,), {}, work)
        started.append(LiveService.start(argv, bounds, unit or f"galaius-service-test-{uuid4().hex[:10]}", work))
        return started[-1]

    yield start, work
    for live in started:
        live.stop()
    holder = os.open(tmp_path, os.O_RDONLY)   # a row closed a folder to everyone: opened again, or nobody can delete it
    try:
        if (top := ServiceWork._entered(holder, "work")) is not None:
            try:
                ServiceWork._emptied(top)
            finally:
                os.close(top)
    finally:
        os.close(holder)


def scopes_named(prefix: str, seconds: float = 4.0) -> list[str]:
    """The scopes still there under that name, once whatever was ending had `seconds` to end."""
    until = time.monotonic() + seconds
    while True:
        listed = subprocess.run(["systemctl", "--user", "list-units", "--plain", "--no-legend", f"{prefix}*.scope"], capture_output=True, text=True).stdout
        units = [line.split()[0] for line in listed.splitlines() if line.strip()]
        if not units or time.monotonic() > until:
            return units
        time.sleep(0.25)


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


def refused_within(seconds: float, act, reason: str) -> None:
    began = time.monotonic()
    with pytest.raises(ServiceRefused) as refused:
        act()
    assert (refused.value.refusal.reason, time.monotonic() - began < seconds) == (reason, True)


def test_one_that_never_reads_is_ended_at_its_time_at_its_start_and_in_a_call(service, monkeypatch: pytest.MonkeyPatch) -> None:
    """Row 2: our write to it waited for ever, so its time limit never came and the start was still waiting after 30 s."""
    start, _ = service
    monkeypatch.setattr(LiveService, "READY", 4.0)
    refused_within(15, lambda: start(SMALL, "deaf"), "stopped")                                    # it asks without end: ended on what it asks
    live = start(SMALL.model_copy(update={"call": 4}))
    refused_within(15, lambda: live.call("deaf", {}), "stopped")
    quiet = start(SMALL.model_copy(update={"call": 4}), "mute")                                    # it reads nothing: a call larger than its pipe waits on it
    refused_within(15, lambda: quiet.call("recall", {"padding": "x" * 200_000}), "timed_out")
    assert not live.alive and not quiet.alive


def test_one_that_talks_between_calls_is_ended_and_what_it_said_is_not_kept(service) -> None:
    """Row 3: nobody read what it said between two calls; this process grew by 603 MB in 19 s."""
    start, _ = service
    live = start(SMALL, "chatter")
    for _ in range(40):
        if not live.alive:
            break
        time.sleep(0.25)
    assert not live.alive and live.said.qsize() <= LiveService.SAID
    refused_within(5, lambda: live.call("recall", {}), "stopped")


@pytest.mark.parametrize(("mode", "act", "changed"), [
    ((), lambda live: live.call("hold", {"megabytes": 3, "seconds": 30}), {}),      # deleted and kept open: in no listing
    ((), lambda live: live.call("close", {"bytes": 3 << 20}) and live.weigh(), {}), # under a folder with no rights
    ((), lambda live: live.call("hold", {"megabytes": 3, "seconds": 30, "hidden": True}), {}),   # the same, its open files hidden from us
    (("early", str(3 << 20)), None, {}),                                            # before it says it is ready
    ((), None, {"free": 1 << 62}),                                                  # the disk itself has less left than its floor
])
def test_what_it_writes_is_weighed_from_its_first_second_whatever_way_it_writes(mode: tuple[str, ...], act, changed: dict, service) -> None:
    """Row 4, with a 1 MB folder: 240 MB in deleted files, 100 MB under a closed folder, 31 MB before it was ready."""
    start, _ = service
    bounds = SMALL.model_copy(update={"folder": 1 << 20, **changed})
    if act is None:
        refused_within(7, lambda: start(bounds, *mode), "folder_full")
    else:
        live = start(bounds, *mode)
        refused_within(7, lambda: act(live), "folder_full")


@pytest.mark.parametrize(("tools", "each", "fits"), [(512, 10, True), (513, 10, False), (500, 7000, False)])
def test_a_tool_list_past_its_bound_is_refused(tools: int, each: int, fits: bool, service) -> None:
    """Row 5: 513 tools broke the list of every service; 500 with long descriptions put 3.8 MB in front of the run."""
    start, _ = service
    live = start(SMALL, "tools", str(tools), str(each))
    if fits:
        assert len(live.tools()) == tools
    else:
        refused_within(10, live.tools, "too_big")
        assert not live.alive


def test_ending_an_old_service_leaves_a_new_one_of_the_same_name_alone(service) -> None:
    """Row 8: the scope's name was the service's and the run's, so the old one's end killed the new one."""
    start, _ = service
    old = start(unit="galaius-service-test-same")
    old.process.kill()
    old.process.wait()
    new = start(unit="galaius-service-test-same")
    old.stop()
    time.sleep(0.5)
    assert new.alive and new.call("recall", {})[0] == "None"


@pytest.mark.parametrize("mode", ["bad_error", "full_pipe"])
def test_a_start_that_fails_any_way_leaves_no_process_and_waits_on_no_write(mode: str, service, monkeypatch: pytest.MonkeyPatch) -> None:
    """Last read, A and B: an error given as a text raised something `start` did not catch, and the service ran on,
    unknown to all; a pipe our own refusal had filled held the one write `start` made outside its time limit, for ever."""
    start, _ = service
    monkeypatch.setattr(LiveService, "READY", 5.0)
    unit = f"galaius-service-test-{uuid4().hex[:10]}"
    refused_within(15, lambda: start(SMALL, mode, unit=unit), "stopped")
    assert scopes_named(unit) == []


@pytest.mark.parametrize("mode", ["noisy", "grumble"])
def test_one_that_sends_what_nobody_reads_without_end_is_ended(mode: str, service) -> None:
    """Last read, to fix 1: lines we drop took 4.2 s of processor in 8 s and slowed the runner's other work to 55 %."""
    start, _ = service
    live = start(SMALL, mode)
    for _ in range(40):
        if not live.alive:
            break
        time.sleep(0.25)
    assert not live.alive
    refused_within(5, lambda: live.call("recall", {}), "stopped")
