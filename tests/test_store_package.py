"""Galaius from the Microsoft Store (its program under `WindowsApps\\<package>`): the browser is the Edge Windows ships, and the
capabilities that build their own uv Python say they are off instead of installing (Smart App Control would block them)."""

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
