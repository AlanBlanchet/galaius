"""Agent runs' uploads held to one budget they share (`agent_upload_kbit`), by the native program's relay beside each agent CLI
(`rust/front`, `uploads paced`), so the person's own traffic finds the line free."""

import os
from collections.abc import Mapping, Sequence

#: The variables the relay is named in, and the user name of its address (`uploads::PROXY`, `uploads::USER`).
PROXY = ("HTTPS_PROXY", "https_proxy")
USER = "galaius-uploads"


def without_relay(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` less another run's relay, which ends with that run: what a run starts (another run, a program of galaius's that
    outlives it) has its own way out."""
    return {name: value for name, value in environment.items() if name not in PROXY or not value.startswith(f"http://{USER}:")}


def leave_relay() -> None:
    """This process, a command an agent run typed, and all it starts, out of that run's relay: what it starts may outlive the run."""
    kept = without_relay(os.environ)
    for name in PROXY:
        if name not in kept:
            os.environ.pop(name, None)


def paced(argv: Sequence[str], kbit: int) -> list[str]:
    """`argv`, an agent's command line, its uploads within `kbit` with every other run's; unchanged for 0, or without a native program
    that does it."""
    from galaius.host.front import answers, native_program  # noqa: PLC0415 - every command starts by `leave_relay`, few start an agent

    if not kbit or (program := native_program()) is None or not answers(program, "uploads", "paced"):
        return list(argv)
    return [program, "uploads", "paced", str(kbit), *argv]
