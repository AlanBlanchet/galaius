"""The desktop app's installers, made from its program (`rust/ui/desktop`) once it is built.

    desktop.py version --released-at <iso>
    desktop.py deb --program <galaius-desktop> --notices <file> --released-at <iso> --out <folder>
    desktop.py windows --program <galaius-desktop.exe> --notices <file> --released-at <iso> --out <folder> [--makensis <makensis>]
    desktop.py macos --program <galaius-desktop> --notices <file> --released-at <iso> --out <folder>

`version` prints the version the installers carry: the build gives it to the program (`GALAIUS_DESKTOP_VERSION`), which
compares it with the one its server offers and updates itself. `deb` writes `galaius-desktop_<version>_amd64.deb`
(Debian, Ubuntu): the program as /usr/bin/galaius-desktop, its menu entry and its icon; it needs the system's web view
(WebKitGTK), the tray library, the X11 keyboard libraries of the Rust screens and at least the C library the program names. `windows` writes
`galaius-desktop-setup-<version>.exe`: installed for the person alone (no administrator), a Start menu entry, removed from
Settings like any program, every Windows program file in it signed with the backend `authenticode.py` reads from the
environment (none set: unsigned). `macos` writes `galaius-desktop_<version>_macos-arm64.zip`: Galaius.app (Apple Silicon),
which opens `galaius:` links; made on a Mac it is sealed with no publisher's name (an ad-hoc signature), so macOS asks its
owner to allow it once. The version is the app crate's plus the commit's UTC time, so every later commit's
installer upgrades the one before; every file carries the commit's time, so one commit always makes the same bytes.
`--notices` is the licences of the crates inside the program (`python -m galaius.licences crates`), installed with it.
"""

import argparse
import hashlib
import io
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE / "scripts"))
import authenticode

APP = SOURCE / "rust" / "ui" / "desktop"
PACKAGING = APP / "packaging"
#: The brand's pictures, shared with the GPU window.
BRAND = SOURCE / "rust" / "ui" / "window" / "brand"
#: The program as installed, and the package that installs it.
COMMAND = "galaius-desktop"
#: What the program loads besides the C library: the system's web view and its toolkit (the `t64` names are Ubuntu 24.04's),
#: the tray library, the bus its notifications go through, xdg-open for the sign-in page; the window and keyboard libraries of
#: the Rust screens, linked in the same program: without one of them it does not start at all.
DEPENDS = ("libgcc-s1", "libwebkit2gtk-4.1-0", "libgtk-3-0t64 | libgtk-3-0", "libsoup-3.0-0", "libayatana-appindicator3-1", "libdbus-1-3", "xdg-utils",
           "libxcb1", "libxkbcommon0", "libxkbcommon-x11-0")
#: What the web view plays and records sound and video with (voice, meetings), what the Rust screens record his voice with, and
#: what they draw through (without a graphics driver the web page is shown): suggested, not required.
RECOMMENDS = ("pulseaudio-utils | alsa-utils", "gstreamer1.0-plugins-good", "gstreamer1.0-plugins-bad", "gstreamer1.0-libav", "libvulkan1", "mesa-vulkan-drivers", "libegl1")
#: The pictures of a Mac's icon file, by the side each is drawn at.
ICNS = {16: b"icp4", 32: b"icp5", 64: b"icp6", 128: b"ic07", 256: b"ic08"}
GLIBC = re.compile(rb"GLIBC_(\d+)\.(\d+)(?:\.(\d+))?\x00")


def version(released_at: datetime) -> str:
    """The app crate's version, then `+` and the commit's UTC time (Debian orders `+` suffixes, Windows shows it)."""
    crate = tomllib.loads((APP / "Cargo.toml").read_text(encoding="utf-8"))["package"]["version"]
    return f"{crate}+{released_at.astimezone(UTC):%Y%m%d%H%M%S}"


def publisher() -> str:
    """Who publishes it: the project's first author (`pyproject.toml`), as `Name <email>`."""
    author = tomllib.loads((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))["project"]["authors"][0]
    return f"{author['name']} <{author['email']}>"


def glibc_needed(program: bytes) -> str:
    """The newest C library version the program's symbols name (`2.39`); a program naming none needs any."""
    found = [tuple(int(part or 0) for part in match.groups()) for match in GLIBC.finditer(program)]
    newest = max(found, default=(2, 17, 0))
    return ".".join(str(part) for part in (newest if newest[2] else newest[:2]))


def deb(program: Path, notices: Path, released_at: datetime, out: Path) -> Path:
    data = program.read_bytes()
    stamp = int(released_at.timestamp())
    files = {
        f"usr/bin/{COMMAND}": (data, 0o755),
        "usr/share/applications/galaius.desktop": ((PACKAGING / "galaius.desktop").read_bytes(), 0o644),
        "usr/share/icons/hicolor/scalable/apps/galaius.svg": ((BRAND / "icon.svg").read_bytes(), 0o644),
        f"usr/share/doc/{COMMAND}/copyright": (notices.read_bytes(), 0o644),   # where Debian looks for them
    }
    control = "".join(f"{key}: {value}\n" for key, value in (
        ("Package", COMMAND),
        ("Version", version(released_at)),
        ("Architecture", "amd64"),
        ("Maintainer", publisher()),
        ("Installed-Size", str(sum(-(-len(body) // 1024) for body, _ in files.values()))),
        ("Depends", ", ".join((f"libc6 (>= {glibc_needed(data)})", *DEPENDS))),
        ("Recommends", ", ".join(RECOMMENDS)),
        ("Section", "net"),
        ("Priority", "optional"),
        ("Homepage", "https://galaius.ai"),
        # One description for every reader of the package: French first, then English (a package's own text follows no account).
        ("Description", "Galaius, application de bureau (desktop app)\n Tout Galaius dans sa fenêtre : conversations, agents, bibliothèque, PC, fichiers, réunions.\n .\n"
                        " The whole of Galaius in its own window: conversations, agents, library, PCs, files, meetings."),
    ))
    md5sums = "".join(f"{hashlib.md5(body).hexdigest()}  {path}\n" for path, (body, _) in sorted(files.items()))
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{COMMAND}_{version(released_at)}_amd64.deb"
    path.write_bytes(ar((
        ("debian-binary", b"2.0\n"),
        ("control.tar.xz", tar({"control": (control.encode(), 0o644), "md5sums": (md5sums.encode(), 0o644)}, stamp)),
        ("data.tar.xz", tar(files, stamp)),
    ), stamp))
    return path


def tar(files: dict[str, tuple[bytes, int]], stamp: int) -> bytes:
    """`files` (path -> bytes, mode) as an xz tar owned by root, every folder listed before what it holds, every time `stamp`."""
    folders = sorted({str(parent) for path in files for parent in PurePosixPath(path).parents if str(parent) != "."})   # `/` on Windows too
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz", format=tarfile.GNU_FORMAT) as archive:
        for name in [".", *folders]:
            entry = tarfile.TarInfo("./" if name == "." else f"./{name}/")
            entry.type, entry.mode, entry.mtime, entry.uname, entry.gname = tarfile.DIRTYPE, 0o755, stamp, "root", "root"
            archive.addfile(entry)
        for name, (body, mode) in sorted(files.items()):
            entry = tarfile.TarInfo(f"./{name}")
            entry.size, entry.mode, entry.mtime, entry.uname, entry.gname = len(body), mode, stamp, "root", "root"
            archive.addfile(entry, io.BytesIO(body))
    return buffer.getvalue()


def ar(members: tuple[tuple[str, bytes], ...], stamp: int) -> bytes:
    """The `ar` archive a .deb is (common format: names of 16 bytes at most, each member padded to an even size)."""
    parts = [b"!<arch>\n"]
    for name, body in members:
        parts.append(f"{name + '/':<16}{stamp:<12}{0:<6}{0:<6}{0o100644:<8o}{len(body):<10}`\n".encode())
        parts.append(body + (b"\n" if len(body) % 2 else b""))
    return b"".join(parts)


def windows(program: Path, notices: Path, released_at: datetime, out: Path, makensis: str, signer: authenticode.Signer) -> Path:
    """The installer, made by NSIS from `setup.nsi` (NSIS stamps no time of its own into it). With a signing backend every
    Windows program file in it is signed where it is built: the program and the NSIS plugins before NSIS packs them, the
    uninstaller as NSIS writes it (`!uninstfinalize`), then the installer; `authenticode.py check` finds none unsigned."""
    named = version(released_at)
    out.mkdir(parents=True, exist_ok=True)
    path = (out / f"{COMMAND}-setup-{named}.exe").resolve()
    numbers = (re.findall(r"\d+", named.split("+")[0]) + ["0"] * 4)[:4]
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        shutil.copyfile(program, work / f"{COMMAND}.exe")
        makensis, environment = signed_nsis(makensis, work / "nsis", signer)
        signer.sign([work / f"{COMMAND}.exe"])
        defines = {"OUT": path, "PROGRAM": work / f"{COMMAND}.exe", "NOTICES": notices.resolve(), "ICON": BRAND / "icon.ico", "VERSION": named,
                   "FILE_VERSION": ".".join(numbers), "PUBLISHER": publisher().split(" <")[0]}
        if signer.config:
            defines["SIGN"] = " ".join(f'"{part}"' for part in signer.command())
        subprocess.run([makensis, "-V2", "-INPUTCHARSET", "UTF8", *(f"-D{key}={value}" for key, value in defines.items()), str(PACKAGING / "setup.nsi")],
                       check=True, env=environment | {"SOURCE_DATE_EPOCH": str(int(released_at.timestamp()))})
    signer.sign([path])
    return path


def macos(program: Path, notices: Path, released_at: datetime, out: Path) -> Path:
    """Galaius.app in a zip, its program marked as one."""
    named = version(released_at)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{COMMAND}_{named}_macos-arm64.zip"
    numbers, _, stamp = named.partition("+")
    about = {
        "CFBundleIdentifier": "ai.galaius.desktop", "CFBundleName": "Galaius", "CFBundleDisplayName": "Galaius", "CFBundleExecutable": COMMAND,
        "CFBundleIconFile": "galaius", "CFBundlePackageType": "APPL", "CFBundleShortVersionString": numbers, "CFBundleVersion": stamp,
        "LSMinimumSystemVersion": "11.0", "NSHighResolutionCapable": True,
        "CFBundleURLTypes": [{"CFBundleURLName": "Galaius", "CFBundleURLSchemes": ["galaius"]}],
        "NSMicrophoneUsageDescription": "Voice messages and meetings.", "NSCameraUsageDescription": "Meetings.",
    }
    with tempfile.TemporaryDirectory() as scratch:
        app = Path(scratch) / "Galaius.app"
        for inside, body in {"Info.plist": plistlib.dumps(about), f"MacOS/{COMMAND}": program.read_bytes(),
                             "Resources/NOTICES.txt": notices.read_bytes(), "Resources/galaius.icns": icns((BRAND / "icon.ico").read_bytes())}.items():
            (app / "Contents" / inside).parent.mkdir(parents=True, exist_ok=True)
            (app / "Contents" / inside).write_bytes(body)
        (app / "Contents" / "MacOS" / COMMAND).chmod(0o755)
        if shutil.which("codesign"):
            subprocess.run(["codesign", "--force", "--sign", "-", str(app)], check=True)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for file in sorted(file for file in app.rglob("*") if file.is_file()):
                entry = zipfile.ZipInfo(file.relative_to(scratch).as_posix(), released_at.astimezone(UTC).timetuple()[:6])
                entry.create_system, entry.compress_type = 3, zipfile.ZIP_DEFLATED
                entry.external_attr = (0o100755 if file.name == COMMAND else 0o100644) << 16
                archive.writestr(entry, file.read_bytes())
    return path


PNG = b"\x89PNG"


def icns(ico: bytes) -> bytes:
    """A Mac's icon file holding the PNG pictures of a Windows one (0 there: 256 px); a Mac reads no bitmap, it scales the
    PNG ones instead."""
    entries = [ico[6 + 16 * at : 22 + 16 * at] for at in range(int.from_bytes(ico[4:6], "little"))]
    parts = []
    for entry in entries:
        kind, size, start = ICNS.get(entry[0] or 256), int.from_bytes(entry[8:12], "little"), int.from_bytes(entry[12:16], "little")
        picture = ico[start : start + size]
        if kind and picture.startswith(PNG):
            parts.append(kind + (size + 8).to_bytes(4, "big") + picture)
    body = b"".join(parts)
    return b"icns" + (len(body) + 8).to_bytes(4, "big") + body


def signed_nsis(makensis: str, into: Path, signer: authenticode.Signer) -> tuple[str, dict[str, str]]:
    """NSIS as `makensis` finds it, copied into `into` with its Unicode x86 plugins signed (an installer unpacks the
    plugins it calls and loads them): the makensis to run and its environment. Without a backend, NSIS as it is."""
    if not signer.config:
        return makensis, dict(os.environ)
    found = shutil.which(makensis) or makensis
    home = next((Path(candidate) for candidate in (os.environ.get("NSISDIR"), Path(found).resolve().parent, "/usr/share/nsis", "/usr/local/share/nsis")
                 if candidate and (Path(candidate) / "Plugins" / "x86-unicode").is_dir()), None)
    if home is None:
        raise SystemExit(f"NSIS's Plugins folder not found beside {found} nor in NSISDIR")
    shutil.copytree(home, into)
    signer.sign(authenticode.programs(into / "Plugins" / "x86-unicode"))
    inside = into / Path(found).name
    # Windows' makensis takes NSIS from its own folder; elsewhere it reads NSISDIR.
    return (str(inside), dict(os.environ)) if inside.is_file() else (found, os.environ | {"NSISDIR": str(into)})


def found_makensis(given: str | None) -> str:
    """`--makensis`, else makensis on PATH, else where its Windows installer puts it."""
    for candidate in (given, shutil.which("makensis"), r"C:\Program Files (x86)\NSIS\makensis.exe", r"C:\Program Files\NSIS\makensis.exe"):
        if candidate and (shutil.which(candidate) or Path(candidate).is_file()):
            return candidate
    raise SystemExit("makensis not found: install NSIS, or pass --makensis")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("format", choices=("version", "deb", "windows", "macos"))
    parser.add_argument("--program", type=Path)
    parser.add_argument("--notices", type=Path)
    parser.add_argument("--released-at", type=datetime.fromisoformat, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--makensis")
    args = parser.parse_args()
    if args.format == "version":
        print(version(args.released_at))
        return
    if args.program is None or args.notices is None or args.out is None:
        parser.error(f"{args.format} needs --program, --notices and --out")
    if args.format == "deb":
        print(deb(args.program, args.notices, args.released_at, args.out))
    elif args.format == "macos":
        print(macos(args.program, args.notices, args.released_at, args.out))
    else:
        try:
            signer = authenticode.Signer.from_environment()
        except authenticode.Refused as refusal:
            raise SystemExit(f"signing: {refusal}") from None
        print(windows(args.program, args.notices, args.released_at, args.out, found_makensis(args.makensis), signer))


if __name__ == "__main__":
    main()
