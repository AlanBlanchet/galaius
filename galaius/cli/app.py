"""The `galaius` program's entry (`main`): the standard library and `galaius.cli.preloaded` only, so a command a
preloaded process answers costs no import here; every other command runs in this process (`galaius.cli.root.run`)."""

import sys

from galaius.cli.preloaded import Preloaded


def main() -> None:
    if (code := Preloaded.answer(tuple(sys.argv[1:]))) is not None:
        raise SystemExit(code)
    from galaius.cli.root import run

    run()


__all__ = ["main"]
