"""The `galaius` program's entry (`main`): the standard library and `galaius.cli.preloaded` only, so a command a
preloaded process answers costs no import here; every other command runs in this process (`galaius.cli.entry.continued`, `galaius.cli.root.run`)."""

import sys

from galaius.cli.preloaded import Preloaded


def main() -> None:
    if (code := Preloaded.answer(tuple(sys.argv[1:]))) is not None:
        raise SystemExit(code)
    from galaius.cli.entry import continued

    command = continued()   # an MCP client's relay goes no further, so it never loads the commands
    from galaius.cli.root import run

    run(command)


__all__ = ["main"]
