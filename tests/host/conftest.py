"""What the tests of the person's session share: a session manager whose words a test writes."""

from pathlib import Path

import pytest

from galaius.host import person_session

announced = person_session.announced   # kept here: the tests' own `conftest.py` takes it from every test


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """The session manager is really asked, whichever program answers to its name on PATH."""
    monkeypatch.setattr(person_session, "announced", announced)


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: None) -> Path:
    """What the session manager knows: the lines of this file."""
    known, command = tmp_path / "known", tmp_path / "bin" / "systemctl"
    command.parent.mkdir()
    command.write_text(f'#!/bin/sh\n[ "$*" = "--user show-environment" ] && cat {known}\n')
    command.chmod(0o755)
    monkeypatch.setenv("PATH", f"{command.parent}:/usr/bin:/bin")
    known.write_text("LANG=en_GB.UTF-8\n")
    return known
