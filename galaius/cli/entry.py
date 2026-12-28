"""What every `galaius` command line does before its command: it continues in the active runtime, and `mcp` becomes a relay to this
computer's shared server. Apart from the commands (`galaius.cli.root`): an agent's program waits for its relay before its first
word, and loading them to become one took 3.7 s of processor time (2026-12-28, 6.5 s on a busy computer)."""

import os
import sys

from galaius.host import person_desktop
from galaius.host.uploads import leave_relay
from galaius.mcp.endpoint import SharedEndpoint
from galaius.upgrade.handoff import Handoff
from galaius.upgrade.store import Addressed, Runtime, RuntimeStore
from galaius.upgrade.supervisor import Supervisor
from galaius.versioning import force_utf8_io


def runs_here(command: tuple[str, ...]) -> bool:
    """Whether `continued` leaves `command` to this process: no other runtime continues it, no supervisor starts it, it is not
    the MCP relay (`galaius.cli.preloaded` declines the others)."""
    if Supervisor.member(command) is not None or command == ("mcp",):
        return False
    return not Supervisor.eligible() or Handoff(store=RuntimeStore.default()).target(command, False) is None


def continued() -> tuple[str, ...]:
    """The command this process runs itself; it returns for no other. Every command continues in the active runtime (`Handoff`).
    `mcp` then becomes a relay to this computer's shared MCP server (`galaius.mcp_relay`, where a Unix socket exists); another
    long-lived one (`machine connect`, the TUI) starts as its supervisor, which runs it again as a worker."""
    force_utf8_io()
    Addressed.take()
    leave_relay()
    command = Supervisor.command(tuple(sys.argv[1:]), sys.stdout is not None and sys.stdout.isatty())  # pythonw: no stdout
    if command == ("mcp",):  # galaius's MCP server drives the person's screen, a run's own process never does
        person_desktop.restore(os.environ)
    if Supervisor.eligible():
        handoff, long_lived = Handoff(store=RuntimeStore.default()), Supervisor.member(command) is not None
        if (target := handoff.target(command, long_lived)) is not None:
            handoff.continue_in(target, command, long_lived)
        if command == ("mcp",) and SharedEndpoint.supported():
            SharedEndpoint.relay(Runtime.own())
        if (supervisor := Supervisor.for_command(command)) is not None:
            raise SystemExit(supervisor.run())
    return command


__all__ = ["continued", "runs_here"]
