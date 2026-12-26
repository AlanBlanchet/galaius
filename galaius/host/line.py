"""Whether the line this computer is on now is paid by the byte (a phone's shared connection, a mobile card, a line its person marked so),
as its system says it: what can wait for the usual line then does (`galaius.machine.copies_up`). Never a setting of galaius's own."""

import ctypes
import logging
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

logger = logging.getLogger(__name__)


class NetworkManagerLine:
    """Linux: NetworkManager's word on the connection everything goes through. It guesses it from what the network says of itself (an
    Android phone's does) unless the person marked it."""

    #: `NMMetered`: unknown 0, yes 1, no 2, guessed yes 3, guessed no 4.
    METERED: ClassVar[frozenset[int]] = frozenset({1, 3})
    ROUTES: ClassVar[tuple[Path, ...]] = (Path("/proc/net/route"), Path("/proc/net/ipv6_route"))

    def mark(self) -> object:
        """What changes when this computer moves to another line: its default routes, read without asking anybody."""
        found = []
        for path in self.ROUTES:
            try:
                lines = [line.split() for line in path.read_text().splitlines()]
            except OSError:
                continue
            # IPv4: interface, destination, gateway; IPv6: destination, its length, (source, its length,) next hop, …, interface.
            found += [(line[0], line[2]) if len(line) == 11 else (line[-1], line[4]) for line in lines if line[1:2] == ["00000000"] or line[:2] == ["0" * 32, "00"]]
        return found

    def __call__(self) -> bool:
        from jeepney import DBusAddress, Properties  # noqa: PLC0415 - Linux only
        from jeepney.io.blocking import open_dbus_connection  # noqa: PLC0415 - as above

        manager = DBusAddress("/org/freedesktop/NetworkManager", bus_name="org.freedesktop.NetworkManager", interface="org.freedesktop.NetworkManager")
        with open_dbus_connection(bus="SYSTEM") as bus:
            answer = bus.send_and_get_reply(Properties(manager).get("Metered"), timeout=2.0)
        if answer.header.message_type.name != "method_return":
            raise OSError(f"NetworkManager does not say: {answer.body}")
        return answer.body[0][1] in self.METERED


class WindowsLine:
    """Windows: the cost its network list manager gives the connection everything goes through (`INetworkCostManager::GetCost`)."""

    MANAGER: ClassVar[str] = "{DCB00C01-570F-4A9B-8D69-199FDBA5723B}"
    COST_MANAGER: ClassVar[str] = "{DCB00008-570F-4A9B-8D69-199FDBA5723B}"
    #: `NLM_CONNECTION_COST`: a plan with a limit, paid by use, past its limit, roaming.
    METERED: ClassVar[int] = 0x2 | 0x4 | 0x10000 | 0x40000

    def mark(self) -> object:
        return None

    def __call__(self) -> bool:
        ole32 = ctypes.WinDLL("ole32")
        opened = ole32.CoInitializeEx(None, 0) in (0, 1)   # S_OK, S_FALSE; another mode already set on this thread serves too
        try:
            ids = [(ctypes.c_byte * 16)() for _ in range(2)]
            for text, into in zip((self.MANAGER, self.COST_MANAGER), ids, strict=True):
                self._held(ole32.CLSIDFromString(ctypes.c_wchar_p(text), into))
            manager = ctypes.c_void_p()
            self._held(ole32.CoCreateInstance(ids[0], None, 0x17, ids[1], ctypes.byref(manager)))   # CLSCTX_ALL
            methods = ctypes.cast(ctypes.cast(manager, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
            try:
                cost = ctypes.c_ulong()
                self._held(ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p)(methods[3])(manager, ctypes.byref(cost), None))
            finally:
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(methods[2])(manager)
        finally:
            if opened:
                ole32.CoUninitialize()
        return bool(cost.value & self.METERED)

    @staticmethod
    def _held(result: int) -> None:
        if result < 0:
            raise OSError(f"Windows does not say what this line costs (0x{result & 0xFFFFFFFF:08x})")


class MacLine:
    """macOS: its path monitor calls the line expensive (an iPhone's shared connection, a mobile card) or constrained (Low Data Mode)."""

    class _Block(ctypes.Structure):
        """An Objective-C block without captures, as `nw_path_monitor_set_update_handler` calls it."""

        _fields_ = [("isa", ctypes.c_void_p), ("flags", ctypes.c_int), ("reserved", ctypes.c_int), ("invoke", ctypes.c_void_p), ("descriptor", ctypes.c_void_p)]

    IS_GLOBAL: ClassVar[int] = 1 << 28

    def __init__(self) -> None:
        self._said: bool | None = None
        self._first = threading.Event()
        self._kept: tuple[object, ...] = ()   # what the monitor calls for as long as this process lives

    def mark(self) -> object:
        return self._said   # the monitor tells of a change by itself

    def _watch(self) -> None:
        network, system = ctypes.CDLL("/System/Library/Frameworks/Network.framework/Network"), ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        for name in ("nw_path_is_expensive", "nw_path_is_constrained"):
            getattr(network, name).restype, getattr(network, name).argtypes = ctypes.c_bool, [ctypes.c_void_p]
        network.nw_path_monitor_create.restype = system.dispatch_queue_create.restype = ctypes.c_void_p

        def heard(_block: int, path: int) -> None:
            self._said = bool(network.nw_path_is_expensive(path) or network.nw_path_is_constrained(path))
            self._first.set()

        called = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)(heard)
        size = (ctypes.c_ulong * 2)(0, ctypes.sizeof(self._Block))
        block = self._Block(ctypes.addressof(ctypes.c_void_p.in_dll(system, "_NSConcreteGlobalBlock")), self.IS_GLOBAL, 0, ctypes.cast(called, ctypes.c_void_p).value, ctypes.addressof(size))
        monitor = ctypes.c_void_p(network.nw_path_monitor_create())
        queue = ctypes.c_void_p(system.dispatch_queue_create(b"galaius.line", None))
        network.nw_path_monitor_set_queue(monitor, queue)
        network.nw_path_monitor_set_update_handler(monitor, ctypes.byref(block))
        self._kept = (called, size, block, monitor, queue)
        network.nw_path_monitor_start(monitor)

    def __call__(self) -> bool:
        if not self._kept:
            self._watch()
        if not self._first.wait(2.0) or self._said is None:
            raise OSError("macOS does not say what this line costs")
        return self._said


class Line:
    """This computer's line, read again once it changed or `every` s passed, by whoever asks."""

    every: ClassVar[float] = 10.0

    def __init__(self, read: Callable[[], bool] | None) -> None:
        self._read = read
        self._mark: Callable[[], object] = getattr(read, "mark", lambda: None)
        self._held: tuple[object, float, bool] | None = None
        self._fault = ""
        self._one = threading.Lock()

    @property
    def metered(self) -> bool:
        """Whether this line is paid by the byte; False where its system does not say (nothing is ever held back on a guess of ours)."""
        if self._read is None:
            return False
        with self._one:
            mark, now = self._mark(), time.monotonic()
            if self._held is None or self._held[0] != mark or now - self._held[1] >= self.every:
                try:
                    said, fault = self._read(), ""
                except Exception as error:   # noqa: BLE001 - no bus, no NetworkManager, an older system: unknown
                    said, fault = False, f"{type(error).__name__}: {error}"
                if fault and fault != self._fault:
                    logger.info("this computer does not say whether its line is paid by the byte: %s", fault)
                if self._held is not None and self._held[2] != said:
                    logger.info("this computer's line is %s: copies of conversations %s", *(("paid by the byte now", "wait") if said else ("its usual one again", "go on")))
                self._fault, self._held = fault, (mark, now, said)
            return self._held[2]


#: What each system is asked with; another is never metered.
READS: dict[str, Callable[[], Callable[[], bool]]] = {"linux": NetworkManagerLine, "win32": WindowsLine, "darwin": MacLine}
LINE = Line(READS[sys.platform]() if sys.platform in READS else None)
