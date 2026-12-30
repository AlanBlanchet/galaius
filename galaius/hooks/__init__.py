"""The hooks galaius gives the coding agents it starts, each a standard library file a bare interpreter runs."""

import sys

from galaius.hooks import folder_guard
from galaius.host.paths import UserPaths

#: The script run only when it is there: Python finding none exits 2, which Claude Code and Codex read as « refuse this tool call », in every
#: session that keeps the command of a runtime an upgrade removed, or of a galaius taken off this computer.
RUN_IF_THERE = "import os, runpy, sys; sys.argv = sys.argv[1:]; os.path.isfile(sys.argv[0]) and runpy.run_path(sys.argv[0], run_name='__main__')"


def script_argv(python: str, script: str, *arguments: str) -> list[str]:
    """`script` on `python` with nothing but the standard library (`-I -S`), doing nothing once the script is gone."""
    return [python, "-I", "-S", "-c", RUN_IF_THERE, script, *arguments]


def folder_places() -> tuple[str, str]:
    """Where `galaius.hooks.folder_guard` reads which folders are projects on this computer."""
    return str(UserPaths.config() / "machine.json"), str(UserPaths.projects())


#: The event read once, then the guard started only when a word it looks for is there: Python's own start costs each command far more
#: than this look. Only grep's plain « none » (1) skips the guard: a computer whose grep fails still has it.
GUARD_WHEN_NAMED = """event=$(cat); printf %s "$event" 2>/dev/null | LC_ALL=C grep -iE "$0" >/dev/null; [ $? = 1 ] || printf %s "$event" | "$@\""""


def guard_argv(python: str, script: str) -> list[str]:
    """`galaius.hooks.folder_guard`, or its copy `script`, as the hook before each shell command; on Windows, with no shell sure to be there, Python each time."""
    line = script_argv(python, script, *folder_places())
    return line if sys.platform == "win32" else ["sh", "-c", GUARD_WHEN_NAMED, folder_guard.GREPPED, *line]
