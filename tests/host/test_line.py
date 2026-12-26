"""Invariant: this computer says its line is paid by the byte only when its system does, reads it again as soon as the line changes, and never
holds anything back on a doubt."""

import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from galaius.host import line
from galaius.host.line import Line, NetworkManagerLine


class Told:
    """A system whose line and word the test sets."""

    def __init__(self) -> None:
        self.route, self.word, self.asked = "home", False, 0

    def mark(self) -> str:
        return self.route

    def __call__(self) -> bool:
        self.asked += 1
        if isinstance(self.word, Exception):
            raise self.word
        return self.word


def test_a_change_of_line_is_read_at_once_and_an_unchanged_one_is_not_asked_again(monkeypatch) -> None:
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr(line.time, "monotonic", lambda: clock.now)
    system = Told()
    here = Line(system)
    assert [here.metered, here.metered] == [False, False] and system.asked == 1
    system.word, system.route = True, "phone"
    assert here.metered and here.metered and system.asked == 2
    system.word = False                      # its person marked this same line as one that costs nothing
    assert here.metered
    clock.now += Line.every
    assert not here.metered


@pytest.mark.parametrize("fault", (OSError("no bus"), KeyError("Metered"), TimeoutError()))
def test_a_system_that_does_not_say_holds_nothing_back(fault) -> None:
    system = Told()
    system.word = fault
    assert not Line(system).metered and not Line(None).metered


@pytest.mark.skipif(sys.platform != "linux", reason="NetworkManager's word")
@pytest.mark.parametrize(("said", "metered"), ((0, False), (1, True), (2, False), (3, True), (4, False)))
def test_networkmanager_s_word_guessed_or_not(monkeypatch, said, metered) -> None:
    answer = SimpleNamespace(header=SimpleNamespace(message_type=SimpleNamespace(name="method_return")), body=(("u", said),))
    monkeypatch.setattr("jeepney.io.blocking.open_dbus_connection", lambda bus: nullcontext(SimpleNamespace(send_and_get_reply=lambda message, timeout: answer)))
    assert NetworkManagerLine()() is metered


def test_the_line_s_mark_is_its_way_out_only(monkeypatch, tmp_path) -> None:
    four, six = tmp_path / "route", tmp_path / "ipv6_route"
    head = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    none = "0" * 32
    six.write_text(f"{none} 00 {none} 00 fe800000000000000000000000000001 00000258 00000003 00000000 00000003 wlo1\nfe80{none[4:]} 40 {none} 00 {none} 00000100 1 0 00000001 wlo1\n")
    monkeypatch.setattr(NetworkManagerLine, "ROUTES", (four, six, tmp_path / "gone"))
    home = "wlo1\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
    four.write_text(head + home + "docker0\t000011AC\t00000000\t0001\t0\t0\t0\t0000FFFF\t0\t0\t0\n")
    first = NetworkManagerLine().mark()
    assert first == [("wlo1", "0101A8C0"), ("wlo1", "fe800000000000000000000000000001")]
    four.write_text(head + home.replace("\t0\t0\t600", "\t4\t9\t600"))
    assert NetworkManagerLine().mark() == first
    four.write_text(head + home.replace("0101A8C0", "894DD40A"))
    assert NetworkManagerLine().mark() != first
