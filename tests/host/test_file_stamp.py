"""What a file said, given again while it stands (`StampedReads`), and read again once it moved."""

import os
from pathlib import Path

import pytest

from galaius.host.file_stamp import StampedReads


def test_a_file_is_read_again_only_once_it_moved(tmp_path: Path) -> None:
    file, beside, reads = tmp_path / "queue.json", tmp_path / "other", StampedReads[str](most=8)
    looks: list[str] = []

    def look() -> str | None:
        return reads.get(file, (file, beside), lambda: looks.append("read") or (file.read_text() if file.exists() else None))

    assert look() is None and look() is None and len(looks) == 2, "nothing read is asked again: what kept it from being read may pass"
    file.write_text("one")
    assert [look(), look()] == ["one", "one"] and len(looks) == 3
    (tmp_path / "new").write_text("two")   # replaced whole, the same size, at the very time the first was written
    os.utime(tmp_path / "new", ns=(file.stat().st_atime_ns, file.stat().st_mtime_ns))
    (tmp_path / "new").replace(file)
    assert look() == "two"
    beside.write_text("x")
    assert look() == "two" and len(looks) == 5, "every file it was read from counts"
    file.unlink()
    assert look() is None


def test_a_read_that_raised_is_not_kept_and_the_oldest_asked_leaves_first(tmp_path: Path) -> None:
    reads, asked = StampedReads[str](most=2), []
    with pytest.raises(ValueError):
        reads.get("a", (tmp_path,), lambda: int("no"))
    for key in ("a", "b", "a", "c", "a", "b"):
        reads.get(key, (tmp_path,), lambda: asked.append(key) or key)
    assert asked == ["a", "b", "c", "b"]
