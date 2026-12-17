"""Galaius from the Microsoft Store (its program under `WindowsApps\\<package>`): the browser is the Edge Windows ships, and the
capabilities that build their own uv Python say they are off instead of installing (Smart App Control would block them)."""

import asyncio
from types import SimpleNamespace

import pytest

from galaius.host import paths

PACKAGED = r"C:\Program Files\WindowsApps\Galaius.Galaius_0.63.3.0_x64__abc123\program\python.exe"


@pytest.mark.parametrize(("platform", "executable", "store"), [
    ("win32", PACKAGED, True),
    ("win32", r"C:\Users\a\AppData\Local\galaius\program\python.exe", False),
    ("win32", r"C:\Program Files\WindowsApps\PythonSoftwareFoundation.Python.3.13_3.13.1_x64__qbz\python.exe", False),
    ("linux", "/usr/bin/python3", False),
])
def test_from_store(monkeypatch, platform, executable, store):
    monkeypatch.setattr(paths.sys, "platform", platform)
    monkeypatch.setattr(paths.sys, "executable", executable)
    assert paths.from_store() is store


@pytest.fixture
def store(monkeypatch):
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setattr(paths.sys, "executable", PACKAGED)


def test_store_browser_is_edge(store, monkeypatch):
    from galaius.browser import manager

    monkeypatch.setattr(manager, "sandbox_route", lambda: "native")
    assert manager.chromium_launch_kwargs(SimpleNamespace(name="chromium", executable_path="chrome"), True, 0)["channel"] == "msedge"


def test_store_tools_off(store, tmp_path, monkeypatch):
    from galaius.inference.env import ensure_vision_env
    from galaius.machine.tools import MachineTools, ToolNotReady

    monkeypatch.setattr(MachineTools, "root", tmp_path)
    state = MachineTools.state("video_editing")
    assert (state.phase, state.detail) == ("failed", paths.STORE_OFF)
    MachineTools.install("video_editing")
    assert not (tmp_path / "video_editing").exists()  # nothing started
    with pytest.raises(ToolNotReady, match="Microsoft Store"):
        MachineTools.program("video_editing")
    with pytest.raises(RuntimeError, match="Local models: Not in Galaius from the Microsoft Store"):
        ensure_vision_env(tmp_path)


def test_store_status_reads_the_held_lock(tmp_path, monkeypatch):
    """The startup task starts the connection without `start`: the status reads the lock it holds, and signed in = set up."""
    import os

    from galaius.host.file_lock import FILE_LOCK
    from galaius.machine import service

    monkeypatch.setattr(service.MachineService, "log_path", staticmethod(lambda: tmp_path / "machine-service.log"))
    monkeypatch.setattr(service.MachineRunner, "default_config_path", staticmethod(lambda: tmp_path / "machine.json"))
    store = service.StoreMachineService()
    assert (store.running(), store.installed()) == (False, False)
    (tmp_path / "machine.json").write_text("{}", encoding="utf-8")
    holder = os.open(store.lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert FILE_LOCK.try_acquire(holder)
        assert (store.running(), store.installed()) == (True, True)
        assert not (tmp_path / "machine-service.pid").exists()  # nothing recorded: the lock alone says it runs
        FILE_LOCK.release(holder)
        assert store.running() is False
    finally:
        os.close(holder)


def test_store_stop_ends_the_connection_as_stopped(tmp_path, monkeypatch):
    """The stop writes the stopped file (the connection reads it, says it leaves, ends by itself), waits for that, then ends what is
    left of the recorded tree with code 0, never forced (code 1): its supervisor and the startup task's launcher read 0 as a stop."""
    from galaius.machine import service
    from galaius.upgrade.supervisor import Passthrough

    monkeypatch.setattr(service.MachineService, "log_path", staticmethod(lambda: tmp_path / "machine-service.log"))
    monkeypatch.setattr(service.MachineService, "leave_seconds", 0.3)
    ended: list[dict] = []
    monkeypatch.setattr(service, "end_processes_stopped", lambda tree: ended.append(dict(tree)))
    monkeypatch.setattr(service, "end_process_tree", lambda pid: pytest.fail("forced end"))
    monkeypatch.setattr(service, "process_started", lambda pid: 100 + pid)
    monkeypatch.setattr(service, "processes_below", lambda pid: {7: 107, 8: 108})
    monkeypatch.setattr(service.StoreMachineService, "_pid", lambda self: 4242)
    monkeypatch.setattr(service.StoreMachineService, "running", lambda self: True)  # it never ends by itself here
    store = service.StoreMachineService()
    store.stop()
    assert ended == [{4242: 4342, 7: 107, 8: 108}] and list(ended[0]) == [4242, 7, 8]
    assert store.stopped_path().exists()  # the startup task's next start returns at once
    assert store.stop_asked(store.stopped_path().stat().st_mtime) and not store.stop_asked(store.stopped_path().stat().st_mtime + 1)
    assert 0 in Passthrough.stopped


def test_a_stop_asked_ends_the_link_saying_why(tmp_path, monkeypatch):
    """The connection's own watch: a stop its service asked (Windows: the stopped file) ends `_until_stop` and arms the bounded exit."""
    from galaius.machine import service
    from galaius.machine.connection import runner as runner_module

    armed: list[float] = []
    monkeypatch.setattr(runner_module.threading, "Timer", lambda seconds, *_: type("T", (), {"start": lambda self: armed.append(seconds)})())
    asked = iter([False, True])
    monkeypatch.setattr(type(service.MACHINE_SERVICE), "stop_asked", lambda self, since: next(asked))
    link = runner_module.MachineRunner(tmp_path / "machine.json")

    async def watch() -> None:
        link._stop = asyncio.Event()
        await link._until_stop()

    asyncio.run(asyncio.wait_for(watch(), 5))
    assert link._stop.is_set() and armed == [link.stop_seconds]
    link.ask_stop()
    assert armed == [link.stop_seconds]  # asked once
