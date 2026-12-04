"""The person's desktop handle (`DISPLAY`, `WAYLAND_DISPLAY`, `XAUTHORITY`): never in an agent run's own process, whose
commands would open their windows on his screen (2026-12-04: a run's end-to-end test opened a headed browser on :0), and
taken back by galaius's MCP server, the route that drives his screen and opens his sign-ins. Its values travel held, under
`HELD_PREFIX` names, from the launcher through every run and run it starts to that server."""

from collections.abc import Mapping, MutableMapping

#: The variables a program reaches the person's screen through.
VARIABLES = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY")
#: Where an agent run's environment keeps each of them, out of reach of anything reading the variable itself.
HELD_PREFIX = "GALAIUS_PERSON_"
HELD = tuple(HELD_PREFIX + name for name in VARIABLES)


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
