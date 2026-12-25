"""`galaius licences`: the licences of the software of others this program contains."""

import contextlib
import os
import pydoc
import sys
from pathlib import Path

from galaius.licences.notices import NOTICES, Interpreter, PythonPackages


def licences() -> None:
    """Print the licences of the software of others galaius contains, and where each is published: what its self-contained
    program was built with, or the packages this one runs on. At a terminal, one screen at a time."""
    built = Path(sys.prefix) / NOTICES
    text = built.read_text(encoding="utf-8") if built.is_file() else PythonPackages.notices("galaius", None, (Interpreter.notice(),)).text()
    try:
        pydoc.pager(text)
        sys.stdout.flush()
    except BrokenPipeError:   # its reader has enough (`| head`): nothing more to say, the exit's own flush included
        with contextlib.suppress(OSError):
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
