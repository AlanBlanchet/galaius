"""The PC link's systemd unit sits beside the person's apps with its own memory cap, and every PC moves an older unit there by itself
(2026-12-07: under the agents' slice its loop stalled 15-186 s on that slice's memory throttle and the server dropped the link 26 times in 2 h)."""

import subprocess
import sys
from pathlib import Path

import pytest

from galaius.machine.service import SystemdMachineService

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a systemd user unit")

OLD_UNIT = """[Unit]
Description=Galaius workflow machine connection

[Service]
Type=simple
Slice=galaius-agents.slice
ExecStart=%h/.local/bin/galaius machine connect
Restart=on-failure

[Install]
WantedBy=default.target
"""


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[SystemdMachineService, list[list[str]]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(SystemdMachineService, "path", property(lambda self: tmp_path / "galaius-machine.service"))
    monkeypatch.setattr("galaius.machine.service.shutil.which", lambda name: f"/usr/bin/{name}")

    def systemctl(self, *arguments: str) -> subprocess.CompletedProcess:
        calls.append(list(arguments))
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(SystemdMachineService, "_systemctl", systemctl)
    return SystemdMachineService(), calls


def test_the_unit_puts_the_link_beside_the_persons_apps_with_its_own_memory_cap(service) -> None:
    unit = service[0].unit()
    assert "Slice=app.slice\n" in unit and "MemoryMax=4G\n" in unit
    assert "galaius-agents.slice" not in unit and "galaius.slice" not in unit


def test_an_older_unit_is_rewritten_and_reloaded_without_a_restart_and_a_current_one_is_left_alone(service) -> None:
    machine, calls = service
    machine.path.write_text(OLD_UNIT)
    assert machine.refresh() is True
    assert machine.path.read_text() == machine.unit()
    assert calls == [["daemon-reload"]]          # never a restart: the service carries every run; the unit applies at its next start
    calls.clear()
    assert machine.refresh() is False and calls == []


def test_no_unit_installed_nothing_is_written(service) -> None:
    machine, calls = service
    assert machine.refresh() is False and not machine.path.exists() and calls == []


def test_no_dead_unit_template_ships_that_would_put_the_link_in_the_agents_slice() -> None:
    assert not (Path(__file__).resolve().parents[2] / "systemd" / "galaius-machine.service").exists()
