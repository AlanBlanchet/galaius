"""Who holds this computer's link to its server: its beats, and the native program with the runner behind it."""

import sys


def first_of_all(command: tuple[str, ...]) -> None:
    """What the command line `command` does before its own code is loaded: `galaius machine connect` becomes the native link where that is
    used (`behind.NativeLink`)."""
    if command == ("machine", "connect") and sys.platform.startswith("linux"):
        from galaius.machine.connection.link.behind import NativeLink  # noqa: PLC0415 - no other command line has a use for it

        NativeLink.begin()
