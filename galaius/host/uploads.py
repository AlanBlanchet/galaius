"""Agent runs' uploads held to one budget they share (`agent_upload_kbit`), by the native program's relay beside each agent CLI
(`rust/front`, `uploads paced`), so the person's own traffic finds the line free."""

import os
import shlex
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from typing import NamedTuple

#: The variables the relay is named in, and the user name of its address (`uploads::PROXY`, `uploads::USER`).
PROXY = ("HTTPS_PROXY", "https_proxy")
USER = "galaius-uploads"
#: What a copy sends at once. Behind the runs it has a fifth of what they send at the least (`uploads::budget::SHARE`): a part of 8 MB within
#: the hour its server waits for the next, on the slowest line a budget of 400 kbit/s falls to.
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


#: What `Config.agent_upload_for` names the copies of conversations by.
COPIES = "copies"


class Sender(NamedTuple):
    """The run an agent's command line belongs to, as its uploads are held (`paced`)."""

    run_id: str = ""
    #: The conversation it was started in (`AgentRun.session_id`): every run below it has the same.
    conversation: str | None = None
    folder: str | None = None
    #: The person's own conversation (`AgentRun.persons_own`), which goes ahead of the others.
    person: bool = False


def paced(argv: Sequence[str], sender: Sender, kbit: int, held: str = "") -> list[str]:
    """`argv`, `sender`'s agent, its uploads within `kbit` with every other run's; unchanged for 0, for a run `held` does not name
    (`Config.agent_upload_for`), or without a native program that does it."""
    from galaius.config.switches import among, listed  # noqa: PLC0415 - every command starts by `leave_relay`, few start an agent

    places = listed(held)
    if places and not among(places, cwd=sender.folder, ids=(sender.run_id, sender.conversation)) or (program := _program(kbit, "paced")) is None:
        return list(argv)
    return [program, "uploads", "paced", str(kbit), "person" if sender.person else "agents", *argv]


def _program(kbit: int, verb: str) -> str | None:
    """The native program that answers `uploads VERB`, where a budget is set."""
    from galaius.host.front import answers, native_program  # noqa: PLC0415 - as above

    return program if kbit and (program := native_program()) is not None and answers(program, "uploads", verb) else None


def copied(body: bytes) -> Iterator[bytes]:
    """`body`, a copy kept elsewhere, piece by piece, so a slow line's time limit is each piece's and never the whole's; each within
    the budget and behind all the runs', where it holds every run or names `COPIES`."""
    from galaius.config.switches import listed, setting  # noqa: PLC0415 - as above

    kbit, held = setting("agent_upload_kbit"), listed(setting("agent_upload_for"))
    program = _program(kbit, "turn") if not held or COPIES in held else None
    for at in range(0, len(body), PIECE):
        piece = body[at:at + PIECE]
        if program is not None:
            subprocess.run([program, "uploads", "turn", str(kbit), "last", str(len(piece))], stdin=subprocess.DEVNULL, check=False)
        yield piece


def ssh_options() -> list[str]:
    """What an ssh of a program that can wait is started with to send within the runs' budget, behind them all; nothing without one."""
    from galaius.config.switches import setting  # noqa: PLC0415 - as above

    kbit = setting("agent_upload_kbit")
    program = _program(kbit, "through")
    return [] if program is None else ["-o", f"ProxyCommand={shlex.quote(program)} uploads through {kbit} last %h:%p"]
