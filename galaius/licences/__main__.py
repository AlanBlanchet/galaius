"""Write the licence notices of one program, for whoever builds it.

    python -m galaius.licences crates --folder rust/ui --program galaius-desktop --out <file> [--target <triple>]
    python -m galaius.licences interpreter --version <X.Y.Z> --build <YYYYMMDD>

`crates` reads the lock file of a Rust workspace and the crates it names, for the system it runs on unless told another one, and
exits 1 on a crate with no notice or one that cannot be handed out. `interpreter` fetches the licences of a python-build-standalone
release into the package, when `scripts/bundle.py` pins another one.
"""

import argparse
import subprocess
import urllib.request
from pathlib import Path

from galaius.licences.notices import Crates, Interpreter

#: The libraries inside that Python, by their licence file there. Berkeley DB's is not: `scripts/bundle.py` leaves its module out.
LIBRARIES = ("cpython", "bzip2", "expat", "libX11", "libXau", "libedit", "libffi", "liblzma", "libuuid", "libxcb", "mpdecimal", "ncurses", "openssl-3", "sqlite",
             "tcl", "zlib")
PUBLISHED = "https://raw.githubusercontent.com/astral-sh/python-build-standalone"


def rustc(folder: Path) -> dict[str, str]:
    said = subprocess.run(["rustc", "-vV"], cwd=folder, check=True, capture_output=True, text=True).stdout
    return dict(line.split(": ", 1) for line in said.splitlines() if ": " in line)


def interpreter(version: str, build: str) -> Path:
    parts = [f"Python | {version} | https://github.com/astral-sh/python-build-standalone/releases/tag/{build}"]
    for library in LIBRARIES:
        with urllib.request.urlopen(f"{PUBLISHED}/{build}/LICENSE.{library}.txt", timeout=60) as answer:
            text = answer.read().decode("utf-8", "replace").replace("\r\n", "\n")
        parts.append(f"--- {library} ---\n\n" + "\n".join(line.rstrip() for line in text.splitlines()).strip("\n"))
    Interpreter.path.write_text("\n\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    return Interpreter.path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    crates = commands.add_parser("crates")
    crates.add_argument("--folder", type=Path, required=True)
    crates.add_argument("--program", required=True)
    crates.add_argument("--out", type=Path, required=True)
    crates.add_argument("--target")
    fetched = commands.add_parser("interpreter")
    fetched.add_argument("--version", required=True)
    fetched.add_argument("--build", required=True)
    args = parser.parse_args()
    if args.command == "interpreter":
        print(interpreter(args.version, args.build))
        return
    compiler = rustc(args.folder)
    print(Crates.notices(args.folder, args.program, args.target or compiler["host"], compiler["release"]).written(args.out))


if __name__ == "__main__":
    main()
