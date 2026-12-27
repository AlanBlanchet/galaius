"""The background service, started at sign-in before the desktop is there, finds its owner's screen once it is."""

import asyncio
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from galaius.desktop.screen.session import FrameGrabber
from galaius.host import person_desktop
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.tray.launch import TrayLauncher

join = person_desktop.join   # kept here: `conftest.py` takes it from every test
linux = pytest.mark.skipif(sys.platform != "linux", reason="other systems start it inside the session")


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """What the session manager knows: the lines of this file."""
    known, command = tmp_path / "known", tmp_path / "bin" / "systemctl"
    command.parent.mkdir()
    command.write_text(f'#!/bin/sh\n[ "$*" = "--user show-environment" ] && cat {known}\n')
    command.chmod(0o755)
    monkeypatch.setenv("PATH", f"{command.parent}:/usr/bin:/bin")
    known.write_text("LANG=en_GB.UTF-8\n")
    return known


@linux
def test_it_takes_the_desktop_the_session_knows_and_nothing_else(session: Path) -> None:
    mine = {"LANG": "C"}
    join(mine)
    assert mine == {"LANG": "C"}, "no desktop yet"
    session.write_text("LANG=en_GB.UTF-8\nDISPLAY=:7\nXAUTHORITY=/run/x\nSSH_AUTH_SOCK=/run/s\n")
    join(mine)
    assert mine == {"LANG": "C", "DISPLAY": ":7", "XAUTHORITY": "/run/x"}
    session.write_text("DISPLAY=:8\n")
    join(mine)
    assert mine["DISPLAY"] == ":7", "the one it has stays"


@linux
def test_without_a_session_manager_nothing_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    join(mine := {})
    assert mine == {}


def test_the_icon_offers_the_screen_once_the_desktop_is_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    looks: list[bool] = []
    monkeypatch.setattr(FrameGrabber, "possible", classmethod(lambda cls: looks.append(len(looks) >= 2) or looks[-1]))
    monkeypatch.setattr(TrayLauncher, "ensure", classmethod(lambda cls: None))
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    runner.presence_seconds = runner.tray_seconds = 0.01
    monkeypatch.setattr(runner, "_page", lambda config: "")
    monkeypatch.setattr(runner, "_live_runs", lambda before: 0)
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="read_only", working_directory=tmp_path)

    async def shown() -> None:
        presenting = asyncio.create_task(runner._present(config))
        try:
            async with asyncio.timeout(20):
                while not runner.presence.files.read().screen:
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)
        finally:
            presenting.cancel()

    asyncio.run(shown())
    assert looks == [False, False, True], "looked for until found, then no more"
