"""Agent runs' uploads held to one budget they share (`agent_upload_kbit`), by the native program's relay beside each agent CLI
(`rust/front`, `uploads paced`), so the person's own traffic finds the line free."""

import os
import subprocess
from collections.abc import Iterator, Mapping, Sequence

#: The variables the relay is named in, and the user name of its address (`uploads::PROXY`, `uploads::USER`).
PROXY = ("HTTPS_PROXY", "https_proxy")
USER = "galaius-uploads"
#: What a copy sends at once: a piece every two seconds, the least it is given, still ends 40 MB within the hour it has.
PIECE = 24 * 1024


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


def paced(argv: Sequence[str], kbit: int, *, person: bool) -> list[str]:
    """`argv`, an agent's command line, its uploads within `kbit` with every other run's, ahead of theirs in the `person`'s own
    conversation; unchanged for 0, or without a native program
    that does it."""
    from galaius.host.front import answers, native_program  # noqa: PLC0415 - every command starts by `leave_relay`, few start an agent

    if not kbit or (program := native_program()) is None or not answers(program, "uploads", "paced"):
        return list(argv)
    return [program, "uploads", "paced", str(kbit), "person" if person else "agents", *argv]


def copied(body: bytes) -> Iterator[bytes]:
    """`body`, a copy kept elsewhere, piece by piece, so a slow line's time limit is each piece's and never the whole's; each within
    the runs' budget and behind all of theirs, where one is set."""
    from galaius.config.switches import setting  # noqa: PLC0415 - as above
    from galaius.host.front import answers, native_program  # noqa: PLC0415

    kbit = setting("agent_upload_kbit")
    program = native_program() if kbit else None
    paced = program is not None and answers(program, "uploads", "turn")
    for at in range(0, len(body), PIECE):
        piece = body[at:at + PIECE]
        if paced:
            subprocess.run([program, "uploads", "turn", str(kbit), "last", str(len(piece))], stdin=subprocess.DEVNULL, check=False)
        yield piece
