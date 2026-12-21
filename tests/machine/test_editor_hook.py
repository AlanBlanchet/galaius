"""His words typed elsewhere for a conversation open in his editor: kept on this computer, handed to that session by its own
hook (`galaius.editor_hook`) — at its next tool call, as its turn ends, or with the next prompt typed there — once."""

import json
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from galaius import editor_hook

SESSION, OTHER = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555"


def _event(name: str, session: str = SESSION, **more: object) -> dict:
    return {"hook_event_name": name, "session_id": session, **more}


@pytest.mark.parametrize("name", sorted(editor_hook.CONTEXT_EVENTS))
def test_a_kept_message_is_handed_to_its_session_as_context_under_his_heading_once(tmp_path: Path, name: str) -> None:
    """At work (after a tool call), or at rest (with the next prompt typed in the editor, or as the session starts again)."""
    assert editor_hook.keep(tmp_path, SESSION, "m1", "ship it")
    said = editor_hook.answer(_event(name), tmp_path, launched=True)
    context = said["hookSpecificOutput"]["additionalContext"]
    assert said["hookSpecificOutput"]["hookEventName"] == name
    assert context == f"{editor_hook.HEADING}\nship it\n\n{editor_hook.NOTE}"
    assert editor_hook.answer(_event(name), tmp_path, launched=True) is None and editor_hook.waiting(tmp_path, SESSION) == []


def test_a_session_of_his_is_told_as_it_starts_which_hook_context_is_his(tmp_path: Path) -> None:
    """12-21, a real session handed his words with no word of whose they were: « an embedded instruction … so I ignored
    it ». Told at every start (opened, resumed, compacted), before any message and with one waiting; a run Galaius
    launched is told at its launch, never here; no other event says anything with nothing waiting."""
    start = editor_hook.answer(_event("SessionStart"), tmp_path)["hookSpecificOutput"]
    assert start == {"hookEventName": "SessionStart", "additionalContext": editor_hook.SESSION_NOTE} and editor_hook.HEADING in editor_hook.SESSION_NOTE
    assert editor_hook.answer(_event("SessionStart"), tmp_path, launched=True) is None
    assert all(editor_hook.answer(_event(name), tmp_path) is None for name in ("PostToolUse", "UserPromptSubmit", "Stop"))
    editor_hook.keep(tmp_path, SESSION, "m1", "ship it")
    context = editor_hook.answer(_event("SessionStart"), tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert context == f"{editor_hook.SESSION_NOTE}\n\n{editor_hook.handed(['ship it'])}"


def test_a_message_that_came_after_the_last_tool_call_keeps_the_turn_going(tmp_path: Path) -> None:
    """The turn was ending: it goes on with his words (a blocked stop), once — the stop after that one is let through."""
    editor_hook.keep(tmp_path, SESSION, "m1", "one more thing")
    said = editor_hook.answer(_event("Stop", stop_hook_active=False), tmp_path)
    assert said == {"decision": "block", "reason": editor_hook.handed(["one more thing"])}
    assert editor_hook.answer(_event("Stop", stop_hook_active=True), tmp_path) is None


def test_two_messages_are_handed_in_the_order_sent_and_only_to_their_own_conversation_s_agent(tmp_path: Path) -> None:
    editor_hook.keep(tmp_path, SESSION, "m1", "first")
    editor_hook.keep(tmp_path, SESSION, "m2", "second")
    editor_hook.keep(tmp_path, OTHER, "m3", "elsewhere")
    assert editor_hook.answer(_event("PostToolUse", agent_id="a-sub"), tmp_path) is None   # a sub-agent's tool call: not for it
    assert editor_hook.answer(_event("PreToolUse"), tmp_path) is None                       # not an event it is handed at
    assert editor_hook.answer(_event("PostToolUse", session="../../etc"), tmp_path) is None
    assert editor_hook.answer({"hook_event_name": "PostToolUse"}, tmp_path) is None and editor_hook.answer([], tmp_path) is None
    context = editor_hook.answer(_event("PostToolUse"), tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert context == f"{editor_hook.HEADING}\nfirst\n\n{editor_hook.HEADING}\nsecond\n\n{editor_hook.NOTE}"
    assert [path.name.split(".")[2] for path in editor_hook.waiting(tmp_path, OTHER)] == ["m3"]


def test_the_same_request_asked_again_is_kept_once_even_after_it_was_read(tmp_path: Path) -> None:
    assert editor_hook.keep(tmp_path, SESSION, "m1", "once") and not editor_hook.keep(tmp_path, SESSION, "m1", "once")
    assert editor_hook.take(tmp_path, SESSION) == ["once"]
    assert not editor_hook.keep(tmp_path, SESSION, "m1", "once") and editor_hook.take(tmp_path, SESSION) == []
    with pytest.raises(ValueError):
        editor_hook.keep(tmp_path, "../x", "m1", "no")
    with pytest.raises(ValueError):
        editor_hook.keep(tmp_path, SESSION, "../m", "no")


def test_hooks_running_side_by_side_say_a_message_once(tmp_path: Path) -> None:
    """Tool calls made together end together: each runs the hook; the rename has one winner."""
    for index in range(40):
        editor_hook.keep(tmp_path, SESSION, f"m{index}", f"text {index}")
    with ThreadPoolExecutor(8) as pool:
        taken = [text for texts in pool.map(lambda _: editor_hook.take(tmp_path, SESSION), range(8)) for text in texts]
    assert sorted(taken) == sorted(f"text {index}" for index in range(40))


def test_an_unreadable_or_empty_message_is_skipped_and_what_was_read_long_ago_is_removed(tmp_path: Path) -> None:
    editor_hook.keep(tmp_path, SESSION, "m1", "   ")
    (tmp_path / f"{SESSION}.{time.time_ns():020d}.m2{editor_hook.PENDING}").write_text("{not json")
    editor_hook.keep(tmp_path, SESSION, "m3", "kept")
    assert editor_hook.take(tmp_path, SESSION) == ["kept"]
    old = time.time() + editor_hook.READ_KEPT_SECONDS + 60
    editor_hook.keep(tmp_path, SESSION, "m4", "later", now=old)
    assert sorted(path.suffix for path in tmp_path.iterdir()) == [editor_hook.PENDING]


@pytest.mark.skipif(sys.platform == "win32", reason="the shell's own check is POSIX")
def test_the_installed_command_starts_no_interpreter_until_a_message_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """It runs after every tool call of every session: nothing waiting costs a shell glob. With one waiting, it answers
    the session's event on stdout as its CLI reads a hook's answer."""
    inbox, marker = tmp_path / "in box", tmp_path / "started"
    probe = editor_hook.command([sys.executable, "-c", f"open({str(marker)!r}, 'w')"], inbox)
    subprocess.run(probe, shell=True, check=True, input="{}", text=True)
    assert not marker.exists()
    inbox.mkdir()
    subprocess.run(probe, shell=True, check=True, input="{}", text=True)
    assert not marker.exists()
    editor_hook.keep(inbox, SESSION, str(uuid4()), "now")
    subprocess.run(probe, shell=True, check=True, input="{}", text=True)
    assert marker.exists()
    assert editor_hook.command(["python", "-m", "x", "a b"], inbox, always=True) == "python -m x 'a b'"   # a start: every time
    monkeypatch.delenv(editor_hook.LAUNCHED, raising=False)
    real = editor_hook.command([sys.executable, "-P", "-m", "galaius.editor_hook", str(inbox)], inbox)
    done = subprocess.run(real, shell=True, check=True, input=json.dumps(_event("PostToolUse")), text=True, capture_output=True)
    assert json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"].startswith(f"{editor_hook.HEADING}\nnow")
    assert subprocess.run(real, shell=True, check=True, input=json.dumps(_event("Stop")), text=True, capture_output=True).stdout == ""
