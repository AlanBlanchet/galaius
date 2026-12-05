"""`scripts/desktop.py deb`: the desktop app's .deb from the window's program — what it installs, what it needs, and the same
bytes for one commit (read with the standard library alone, so every system's suite checks it)."""

import importlib.util
import io
import lzma
import tarfile
import zipfile
from datetime import UTC, datetime

from tests.support.paths import REPO

spec = importlib.util.spec_from_file_location("desktop", REPO / "scripts" / "desktop.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)

AT = datetime(2026, 12, 5, 13, 0, tzinfo=UTC)
PROGRAM = b"\x7fELF...GLIBC_2.17\x00...GLIBC_2.39\x00...GLIBC_2.3.4\x00...GLIBC_PRIVATE\x00"


def members(deb: bytes) -> dict[str, bytes]:
    assert deb.startswith(b"!<arch>\n")
    found, at = {}, 8
    while at < len(deb):
        header = deb[at : at + 60]
        name, size = header[:16].decode().strip().rstrip("/"), int(header[48:58])
        found[name] = deb[at + 60 : at + 60 + size]
        at += 60 + size + size % 2
    return found


def files(archive: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(archive))) as tar:
        return {entry.name: entry for entry in tar.getmembers()}


def test_the_deb_installs_the_program_its_menu_entry_and_icon_needing_the_newest_c_library_it_names(tmp_path):
    wheel = tmp_path / "galaius_window-0.1.0-py3-none-linux_x86_64.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("galaius_window-0.1.0.data/scripts/galaius-window", PROGRAM)
    built = desktop.deb(wheel, AT, tmp_path / "a")
    assert built.name == "galaius-desktop_0.1.0+20261205130000_amd64.deb"
    parts = members(built.read_bytes())
    assert list(parts) == ["debian-binary", "control.tar.xz", "data.tar.xz"] and parts["debian-binary"] == b"2.0\n"
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(parts["control.tar.xz"]))) as tar:
        control = tar.extractfile("./control").read().decode()
    assert "Package: galaius-desktop\n" in control and "Version: 0.1.0+20261205130000\n" in control
    assert "Depends: libc6 (>= 2.39), libgcc-s1, libxcb1, libxkbcommon0, libxkbcommon-x11-0, libvulkan1, xdg-utils\n" in control
    data = files(parts["data.tar.xz"])
    program = data["./usr/bin/galaius-desktop"]
    assert (program.mode, program.uname, program.mtime) == (0o755, "root", int(AT.timestamp()))
    assert {"./usr/share/applications/galaius.desktop", "./usr/share/icons/hicolor/scalable/apps/galaius.svg"} <= set(data)
    assert list(data).index("./usr") < list(data).index("./usr/bin") < list(data).index("./usr/bin/galaius-desktop")
    assert desktop.deb(wheel, AT, tmp_path / "b").read_bytes() == built.read_bytes(), "one commit, one .deb"


def test_the_menu_entry_opens_galaius_links_and_matches_the_windows_class():
    entry = (REPO / "rust" / "ui" / "window" / "packaging" / "galaius.desktop").read_text(encoding="utf-8")
    assert "Exec=galaius-desktop %u\n" in entry and "MimeType=x-scheme-handler/galaius;\n" in entry
    assert "StartupWMClass=galaius\n" in entry, "the window's app_id (main.rs): the dock groups it under this entry"
