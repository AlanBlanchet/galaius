"""The person's desktop handle (`DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`): never in an agent run's own process, whose
commands would open their windows on his screen (2026-12-04: a run's end-to-end test opened a headed browser on :0), and
taken back by galaius's MCP server, the route that drives his screen and opens his sign-ins. Its values travel held, under
`HELD_PREFIX` names, from the launcher through every run and run it starts to that server."""

import subprocess
import sys
from collections.abc import Mapping, MutableMapping

#: The variables a program reaches the person's screen through.
VARIABLES = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")
#: Where an agent run's environment keeps each of them, out of reach of anything reading the variable itself.
HELD_PREFIX = "GALAIUS_PERSON_"
HELD = tuple(HELD_PREFIX + name for name in VARIABLES)
#: What the service takes from its owner's session: the desktop, and its kind (no click or key is sent to a Wayland one).
SESSION = (*VARIABLES, "XDG_SESSION_TYPE")


def held(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` for an agent run's process: each desktop variable gone, its value held (a value already held, from a
    parent run, stands when the variable itself is unset)."""
    kept = {name: value for name, value in environment.items() if name not in VARIABLES}
    return {**kept, **{HELD_PREFIX + name: environment[name] for name in VARIABLES if environment.get(name)}}


def restore(environment: MutableMapping[str, str]) -> None:
    """`environment`, galaius's own MCP server's, given back each held value under its variable when that one is unset;
    the held names gone."""
    for name in VARIABLES:
        if (value := environment.pop(HELD_PREFIX + name, None)) and not environment.get(name):
            environment[name] = value


def join(environment: MutableMapping[str, str]) -> tuple[str, ...]:
    """`environment`, the background service's own, given the desktop of its owner's session on Linux when it knows none: a service
    started at sign-in is there before the desktop is, and the session manager learns the desktop's address only then. Says the
    names it filled, for a caller finding no screen there to take back."""
    if not sys.platform.startswith("linux") or any(environment.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")):
        return ()
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ()  # no session manager here
    known = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
    filled = {name: known[name] for name in SESSION if known.get(name) and not environment.get(name)}
    environment.update(filled)
    return tuple(filled)
