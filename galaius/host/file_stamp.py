"""What says a file changed without reading it."""

import os
import threading
from collections import OrderedDict
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Generic, NamedTuple, Self, TypeVar

T = TypeVar("T")


class FileStamp(NamedTuple):
    """A file's inode (a replace makes a new one), size and modification time. Never the change time:
    a reader's chmod moves it without changing a byte."""

    inode: int
    size: int
    mtime_ns: int

    @classmethod
    def of(cls, info: os.stat_result) -> Self:
        return cls(info.st_ino, info.st_size, info.st_mtime_ns)

    @classmethod
    def at(cls, path: Path | os.DirEntry | str | int) -> Self | None:
        """The stamp of a path, a directory entry or an open descriptor; None when it is gone."""
        try:
            info = os.fstat(path) if isinstance(path, int) else path.stat() if isinstance(path, (Path, os.DirEntry)) else os.stat(path)
        except OSError:
            return None
        return cls.of(info)


class StampedReads(Generic[T]):
    """What was read of some files, given again while every one of them stands as it was (`FileStamp`): a poller's next look at a file
    nobody wrote costs a stat. For readers only, which share the value: a caller that changes it copies it first. 2026-12-31: the
    dispatchers and the machine service read and checked the same unmoved queues and records at every look, half a core."""

    def __init__(self, most: int) -> None:
        self._most = most
        self._kept: OrderedDict[Hashable, tuple[tuple[FileStamp | None, ...], T]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable, files: tuple[Path, ...], read: Callable[[], T]) -> T:
        """`read()`, kept under `key` while none of `files` moves. Stamped before it is read: a write meanwhile is read next time.
        One that raised is not kept, nor « nothing » (None): what kept it from being read may pass with no file moving."""
        stamps = tuple(FileStamp.at(file) for file in files)
        with self._lock:
            if (kept := self._kept.get(key)) is not None and kept[0] == stamps:
                self._kept.move_to_end(key)
                return kept[1]
        value = read()
        with self._lock:
            if value is None:
                self._kept.pop(key, None)
            else:
                self._kept[key] = stamps, value
                self._kept.move_to_end(key)
                while len(self._kept) > self._most:
                    self._kept.popitem(last=False)
        return value
