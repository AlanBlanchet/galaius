"""A run started after the person's session opened names the key agent that session announces, never the one the
background service found when it started before the session."""

import sys
from pathlib import Path

import pytest

from galaius.account.caller import Caller
from galaius.agents.registry import participant_environment
from galaius.host import person_session

KEY_AGENT = person_session.KEY_AGENT
linux = pytest.mark.skipif(sys.platform != "linux", reason="other systems start it inside the session")
#: The agent the service found at its own start, before the session named its own.
EARLY = "/run/user/7/early/agent"


@pytest.fixture
def for_every_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """This process works for every run of the PC, as the one that starts their turns does."""
    monkeypatch.setattr(Caller, "_for_no_run", True)


def started(tmp_path: Path, **environment: str) -> dict[str, str]:
    """The environment of a process started to work on a run, from `environment`."""
    return participant_environment({"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", **environment})


@linux
def test_a_turn_names_the_key_agent_the_session_announces_when_it_starts(session: Path, tmp_path: Path, for_every_run: None) -> None:
    assert started(tmp_path, **{KEY_AGENT: EARLY})[KEY_AGENT] == EARLY, "the session has announced none yet"
    session.write_text(f"LANG=en_GB.UTF-8\n{KEY_AGENT}=/run/user/7/keyring/ssh\n")
    assert started(tmp_path, **{KEY_AGENT: EARLY})[KEY_AGENT] == "/run/user/7/keyring/ssh", "the session opened after the service started"
    session.write_text(f"{KEY_AGENT}=/run/user/7/other/ssh\n")
    assert started(tmp_path, **{KEY_AGENT: EARLY})[KEY_AGENT] == "/run/user/7/other/ssh", "asked at each start, never kept"


@linux
def test_an_environment_naming_no_key_agent_is_given_none(session: Path, tmp_path: Path, for_every_run: None) -> None:
    session.write_text(f"{KEY_AGENT}=/run/user/7/keyring/ssh\n")
    assert KEY_AGENT not in started(tmp_path)
    assert started(tmp_path, **{KEY_AGENT: ""})[KEY_AGENT] == "", "an empty one is none"


@linux
def test_a_caller_s_own_key_agent_stays(session: Path, tmp_path: Path) -> None:
    session.write_text(f"{KEY_AGENT}=/run/user/7/keyring/ssh\n")
    assert started(tmp_path, **{KEY_AGENT: "/tmp/forwarded/agent"})[KEY_AGENT] == "/tmp/forwarded/agent", "a terminal's own choice"


@linux
def test_without_a_session_manager_the_key_agent_stays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, asked: None, for_every_run: None) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert started(tmp_path, **{KEY_AGENT: EARLY})[KEY_AGENT] == EARLY


@pytest.mark.parametrize("system", ["win32", "darwin"])
def test_no_session_manager_is_asked_on_another_system(system: str, session: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, for_every_run: None) -> None:
    session.write_text(f"{KEY_AGENT}=/run/user/7/keyring/ssh\n")
    monkeypatch.setattr(sys, "platform", system)
    assert person_session.announced() == {}
    assert person_session.key_agent({KEY_AGENT: EARLY}) == {KEY_AGENT: EARLY}
