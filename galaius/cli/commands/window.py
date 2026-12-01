"""`galaius window`: Galaius in a desktop window drawn on the GPU (`rust/ui`): your conversations, and the one you open
followed live."""

import os
import subprocess
import sys
from typing import Annotated

from cyclopts import Parameter

from galaius.upgrade.native import NativeProgram
from galaius.upgrade.store import RuntimeStore


def window(server: Annotated[str | None, Parameter(name="--server")] = None) -> None:
    """Open the window (Linux). It signs in through your browser the first time (one « Autoriser » on your Galaius page),
    then keeps that session on this computer. The first open of a release builds the window here from that release's
    public source (a Rust toolchain and a C linker are needed; a few minutes, once). --server defaults to the server this
    computer signed in to. GALAIUS_WINDOW_PROGRAM names a window you built yourself."""
    program = os.environ.get("GALAIUS_WINDOW_PROGRAM")
    if not program:
        native = NativeProgram(store=RuntimeStore.default(), jobs=max(2, (os.cpu_count() or 2) // 2), timeout_seconds=1800, **NativeProgram.WINDOW)
        path = native.path()
        if not path.exists():
            print("galaius window: building the window on this computer from this release's source (once per release, a few minutes)…", file=sys.stderr)
            said = native.ensure()
            if not path.exists():
                why = said or "this computer cannot build it here (Linux, a Rust toolchain and a C linker are needed; a release you built yourself: set GALAIUS_WINDOW_PROGRAM)"
                print(f"galaius window: {why}", file=sys.stderr)
                raise SystemExit(1)
        program = str(path)
    # Through Popen (`subprocess.run`), as every program galaius starts: where a console would open, the window gets none.
    raise SystemExit(subprocess.run([program, *([server] if server else [])], check=False).returncode)
