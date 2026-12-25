"""The native program (`rust/front`) beside a runtime's interpreter: whether this computer uses it, and what it answers."""

import functools
import os
import subprocess
import sys
from pathlib import Path

from galaius.config.place_rules import PLACE_RULES
from galaius.host.paths import UserPaths

#: How long the program may take to say what it answers.
PROBE_SECONDS = 20.0


def front_beside(interpreter: str | Path) -> str | None:
    """The program beside `interpreter`; None where that runtime holds none (no release ships it yet), off Linux, or switched
    off (`GALAIUS_FRONT=off`)."""
    program = Path(interpreter).with_name(PLACE_RULES.line.native_program)
    if sys.platform != "linux" or os.environ.get("GALAIUS_FRONT") == "off" or not program.is_file() or not os.access(program, os.X_OK):
        return None
    return str(program)


def launches(program: str) -> bool:
    """Whether `program` can stand where `galaius` is typed: it starts, and says which galaius it is."""
    try:
        said = subprocess.run([program, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PROBE_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return said.returncode == 0 and said.stdout.startswith("galaius ")


def native_program() -> str | None:
    """The native program of the active runtime; None where there is none to use, or with a registry outside the home folder (the
    program opens it from there only)."""
    from galaius.upgrade.store import active_interpreter  # noqa: PLC0415 - most of its callers look beside an interpreter they name

    program = front_beside(active_interpreter())
    return program if program is not None and UserPaths.agents().is_relative_to(Path.home()) else None


@functools.cache
def answers(program: str, first: str, verb: str) -> bool:
    """Whether `program` answers the command line `first verb` (`hub serve`): one of an older runtime than this code may not. Asked
    with no argument, such a command says how it is used."""
    try:
        said = subprocess.run([program, first, verb], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=PROBE_SECONDS, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return f"usage: {first} {verb} " in said.stderr
