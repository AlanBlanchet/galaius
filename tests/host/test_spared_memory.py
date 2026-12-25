"""What a process that lives for days gives back (`galaius.host.processes.SparedMemory`)."""

import sys

import pytest

from galaius.host import processes
from galaius.host.processes import SparedMemory

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc on Linux alone keeps what was freed")


def test_memory_is_released_once_it_grew_enough_since_the_last_time(monkeypatch):
    released, held = [], [SparedMemory.WORTH]
    monkeypatch.setattr(processes, "return_free_memory", lambda: released.append(held[0]))
    monkeypatch.setattr(SparedMemory, "held", staticmethod(lambda: held[0]))
    spared = SparedMemory()
    assert spared.look() and not spared.look(), "what is still held after a release is the new floor"
    held[0] += SparedMemory.WORTH - 1
    assert not spared.look()
    held[0] += 1
    assert spared.look() and len(released) == 2


def test_its_own_memory_leaves_out_what_is_mapped_from_files():
    assert 0 < SparedMemory.held() < 4 << 30
