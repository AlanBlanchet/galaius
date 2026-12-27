"""What a task or a run is about, as far as code can tell: the lines of work and the runs or commits it names. Asked before a task goes to an
agent already there (`spawn_line.Spawn.hand_over`): a reviewer reads again what it read, and a maker asked fresh for other files starts anew."""

import os
import re
from collections.abc import Iterable, Iterator
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

#: What separates a path's folders here, and what may open an absolute one (Windows: a drive, `\\` as well as `/`).
_SEP, _DRIVE = (r"[\\/]", r"[A-Za-z]:") if os.name == "nt" else ("/", r"(?!)")
#: A path as a brief writes it: absolute, from the home folder, or relative with a folder in it (`RUNNER~1`: a Windows short name).
_PATH = re.compile(rf"(?<![\w/\\.~:-])(?:~|\.{{1,2}}|{_DRIVE})?{_SEP}?[\w.@+-][\w.@+~-]*(?:{_SEP}[\w.@+~-]+)+")
#: A run's short or full id, or a commit: its first 8 characters stand for it.
_ID = re.compile(r"(?<![\w-])(?=[a-f]*[0-9])([0-9a-f]{8})[0-9a-f]{0,32}(?![\w])")
#: The notes a task points at, read for what they name: how many of them, and up to what size.
_NOTES, _NOTE_BYTES, _NOTE_KINDS = 5, 64 << 10, frozenset({".md", ".txt"})


def _paths(text: str, folder: Path) -> Iterator[Path]:
    for said in dict.fromkeys(match.group().rstrip(".") for match in _PATH.finditer(text)):
        with suppress(OSError, RuntimeError, ValueError):   # no home folder, a name this system cannot spell
            yield folder / Path(said).expanduser()


@lru_cache(maxsize=4096)
def _line_of_work(folder: Path) -> str | None:
    """The linked worktree `folder` is, by its name: a repository's own separate line of work. None: a repository's main checkout or a
    submodule, which every task reads, or no checkout."""
    with suppress(OSError):
        marker = folder / ".git"
        if marker.is_file() and "/worktrees/" in marker.read_text(encoding="utf-8", errors="replace"):
            return folder.name
    return None


@lru_cache(maxsize=256)
def _holds_worktrees(folder: Path) -> bool:
    with suppress(OSError):
        return any(_line_of_work(child) is not None for child in folder.iterdir())
    return False


def _worktree(path: Path) -> str | None:
    """The line of work `path` is in, one removed since or not made yet known by its place among the others."""
    for folder in (path, *path.parents):
        if (name := _line_of_work(folder)) is not None:
            return name
        if not folder.exists() and folder.parent.exists():
            return folder.name if _holds_worktrees(folder.parent) else None
    return None


def subject(texts: Iterable[str], folder: Path, *, but: Iterable[str] = (), notes: bool = False) -> frozenset[str]:
    """What `texts` name, read from `folder`: lines of work, and runs or commits, those of `but` aside (the conversation's own, which every
    task names). `notes`: the notes they point at are read too, for a task that is only « brief: <file> »."""
    for remembered in (_line_of_work, _holds_worktrees):   # for this reading alone: a worktree is made or removed under a long-lived process
        remembered.cache_clear()
    said, seen = list(texts), set(but)
    if notes:
        files = dict.fromkeys(path for text in said for path in _paths(text, folder) if path.suffix in _NOTE_KINDS)
        for path in list(files)[:_NOTES]:
            with suppress(OSError):
                if path.is_file() and path.stat().st_size <= _NOTE_BYTES:
                    said.append(path.read_text(encoding="utf-8", errors="replace"))
    named = {match.group(1) for text in said for match in _ID.finditer(text)} - {one[:8] for one in seen}
    return frozenset(named | {name for text in said for path in _paths(text, folder) if (name := _worktree(path)) is not None})
