"""The short folder the local socket's tests bind in."""

import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def path() -> Iterator[Path]:
    # A unix socket path is limited to ~104 bytes (macOS): pytest's own tmp folder there is longer, so the socket lives in a short folder of its own.
    folder = Path(tempfile.mkdtemp(prefix="gb-", dir="/tmp" if sys.platform != "win32" else None))
    yield folder / "peer.sock"
    shutil.rmtree(folder, ignore_errors=True)
