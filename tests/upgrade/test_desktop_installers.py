"""`scripts/desktop.py deb`: the desktop app's .deb from its program — what it installs, what it needs, and the same
bytes for one commit (read with the standard library alone, so every system's suite checks it)."""

import importlib.util
import io
import lzma
import plistlib
import tarfile
import tomllib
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


CRATE = tomllib.loads((REPO / "rust" / "ui" / "desktop" / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]


def test_the_deb_installs_the_program_its_menu_entry_and_icon_needing_the_web_view_and_the_newest_c_library_it_names(tmp_path):
    program = tmp_path / "galaius-desktop"
    program.write_bytes(PROGRAM)
    notices = tmp_path / "NOTICES.txt"
    notices.write_bytes(b"the licences of its crates\n")
    built = desktop.deb(program, notices, AT, tmp_path / "a")
    assert desktop.version(AT) == f"{CRATE}+20261205130000" and built.name == f"galaius-desktop_{CRATE}+20261205130000_amd64.deb"
    parts = members(built.read_bytes())
    assert list(parts) == ["debian-binary", "control.tar.xz", "data.tar.xz"] and parts["debian-binary"] == b"2.0\n"
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(parts["control.tar.xz"]))) as tar:
        control = tar.extractfile("./control").read().decode()
    assert "Package: galaius-desktop\n" in control and f"Version: {CRATE}+20261205130000\n" in control
    assert ("Depends: libc6 (>= 2.39), libgcc-s1, libwebkit2gtk-4.1-0, libgtk-3-0t64 | libgtk-3-0, libsoup-3.0-0, libayatana-appindicator3-1, "
            "libdbus-1-3, xdg-utils, libxcb1, libxkbcommon0, libxkbcommon-x11-0\n") in control
    data = files(parts["data.tar.xz"])
    inside = data["./usr/bin/galaius-desktop"]
    assert (inside.mode, inside.uname, inside.mtime) == (0o755, "root", int(AT.timestamp()))
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(parts["data.tar.xz"]))) as tar:
        assert tar.extractfile("./usr/share/doc/galaius-desktop/copyright").read() == notices.read_bytes()
    assert {"./usr/share/applications/galaius.desktop", "./usr/share/icons/hicolor/scalable/apps/galaius.svg"} <= set(data)
    assert list(data).index("./usr") < list(data).index("./usr/bin") < list(data).index("./usr/bin/galaius-desktop")
    assert desktop.deb(program, notices, AT, tmp_path / "b").read_bytes() == built.read_bytes(), "one commit, one .deb"


def test_the_mac_app_holds_its_program_its_icon_and_opens_galaius_links(tmp_path):
    program = tmp_path / "galaius-desktop"
    program.write_bytes(b"\xcf\xfa\xed\xfe...")
    icon = desktop.icns((desktop.BRAND / "icon.ico").read_bytes())
    assert icon[:4] == b"icns" and int.from_bytes(icon[4:8], "big") == len(icon) and icon[8:12] in desktop.ICNS.values()
    assert icon[16:20] == desktop.PNG and b"ic08" in icon, "pictures a Mac reads, the largest among them"
    if desktop.shutil.which("codesign"):  # a Mac seals only a real program
        return
    built = desktop.macos(program, REPO / "LICENSE", AT, tmp_path / "a")
    assert built.name == f"galaius-desktop_{CRATE}+20261205130000_macos-arm64.zip"
    with zipfile.ZipFile(built) as archive:
        assert archive.getinfo("Galaius.app/Contents/MacOS/galaius-desktop").external_attr >> 16 == 0o100755
        assert archive.read("Galaius.app/Contents/Resources/galaius.icns") == icon
        about = plistlib.loads(archive.read("Galaius.app/Contents/Info.plist"))
    assert about["CFBundleExecutable"] == "galaius-desktop" and about["CFBundleURLTypes"][0]["CFBundleURLSchemes"] == ["galaius"]
    assert desktop.macos(program, REPO / "LICENSE", AT, tmp_path / "b").read_bytes() == built.read_bytes(), "one commit, one zip"


def test_the_menu_entry_opens_galaius_links_and_matches_the_windows_class():
    entry = (REPO / "rust" / "ui" / "desktop" / "packaging" / "galaius.desktop").read_text(encoding="utf-8")
    assert "Exec=galaius-desktop %u\n" in entry and "MimeType=x-scheme-handler/galaius;\n" in entry
    assert "StartupWMClass=galaius\n" in entry, "the window's class (shell.rs): the dock groups it under this entry"
