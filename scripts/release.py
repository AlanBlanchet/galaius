"""Build a client release from source snapshots (run by the server's deploy, never on a worktree).

    release.py build --source <galaius snapshot> --core <galaius-core snapshot> --commit <sha> --released-at <iso> --out <folder> [--key <pem>] [--native-dir <folder>]
    release.py native --source <galaius snapshot> --released-at <iso> --out <folder> [--crate <folder>] [--cache <folder>]

Stamps the snapshot's `galaius/data/build.json`, builds both wheels, exports the snapshot's uv.lock
with hashes (galaius-core comes as its wheel, not from the lock) and writes `release.json`: every
file a client verifies before installing. The release key lives on the release host only and signs
there; `--key` signs here, for tests with their own key. `native` builds a native program (`--crate`: `rust/front` by
default, `rust/ui/window`) as this computer's platform wheel, as the public `native` workflow does; `--cache` keeps the
crates and the compiler's output there between builds (the workflow's cache) instead of a folder thrown away. `--native-dir` lists in `native`
the wheels of that folder (the workflow's artifacts for `--commit`) with their GitHub attestations, which the release
signer verifies before signing.
"""

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import datetime, timedelta
from pathlib import Path

from galaius.licences.__main__ import rustc
from galaius.licences.notices import NOTICES, Crates
from galaius.upgrade.release import BuildIdentity, Release
from galaius.upgrade.source import ReleaseSigner

#: What the `native` workflow's artifacts hold beside each other: a native wheel and its GitHub attestation.
NATIVE_WHEEL, BUNDLE = re.compile(r"galaius_(?:front|window)-[A-Za-z0-9._+-]+\.whl"), ".sigstore.jsonl"
#: The one maturin every native wheel builds with, pinned by hash.
MATURIN = Path("rust/front/maturin.txt")


def handed_native(folder: Path, out: Path) -> tuple[Path, ...]:
    """The native wheels of `folder` (what the public `native` workflow built, fetched by whoever deploys) that have their
    attestation beside them, copied into `out`. Nothing is trusted here: the release signer verifies each attestation."""
    found = []
    for wheel in sorted(folder.glob("*.whl")):
        bundle = wheel.with_name(f"{wheel.name}{BUNDLE}")
        if not NATIVE_WHEEL.fullmatch(wheel.name) or not bundle.is_file():
            print(f"passed over {wheel.name}: no native wheel with its attestation")
            continue
        out.mkdir(parents=True, exist_ok=True)
        for path in (wheel, bundle):
            shutil.copyfile(path, out / path.name)
        found.append(out / wheel.name)
    return tuple(found)


class Publisher:
    """One release folder built from two source snapshots."""

    lifetime = timedelta(days=60)

    def __init__(self, source: Path, core: Path, out: Path) -> None:
        self.source, self.core, self.out = source, core, out
        self.uv = shutil.which("uv") or "uv"

    def wheel(self, project: Path) -> Path:
        before = set(self.out.glob("*.whl"))
        subprocess.run([self.uv, "build", "--wheel", "--quiet", "--out-dir", str(self.out), str(project)], check=True)
        (built,) = set(self.out.glob("*.whl")) - before
        return built

    def lock(self) -> Path:
        """The snapshot's resolved dependencies with their hashes, minus the projects we ship as wheels."""
        exported = subprocess.run([self.uv, "export", "--frozen", "--no-dev", "--no-emit-project", "--format", "requirements-txt", "--no-header"],
                                  cwd=self.source, check=True, capture_output=True, text=True).stdout
        kept, skipping = [], False
        for line in exported.splitlines():
            if line and not line.startswith((" ", "#")):
                skipping = line.split()[0].split("==")[0].split("@")[0].strip().lower() in {"galaius", "galaius-core"}
            if not skipping:
                kept.append(line)
        path = self.out / "requirements.lock"
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")
        return path

    def compiler(self, crate: Path) -> str:
        """The one rustc a crate builds with: its `Cargo.toml`'s `package.metadata.release.rustc`, else the channel of the
        nearest `rust-toolchain.toml` above it (the window's workspace)."""
        named = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))["package"].get("metadata", {}).get("release", {}).get("rustc")
        if named:
            return named
        for folder in (crate, *crate.parents):
            if (toolchain := folder / "rust-toolchain.toml").is_file():
                return tomllib.loads(toolchain.read_text(encoding="utf-8"))["toolchain"]["channel"]
            if folder == self.source:
                break
        raise SystemExit(f"{crate} names no compiler (package.metadata.release.rustc or a rust-toolchain.toml)")

    def native_wheel(self, released_at: datetime, crate: str = "rust/front", cache: Path | None = None) -> Path:
        """A native program's wheel for this computer's platform: the one compiler the crate names, the crates its
        `Cargo.lock` names, the maturin `maturin.txt` names by hash, the build's own folders renamed out of the binary
        and the commit's time as every file's, so two builds of one commit are the same bytes."""
        front = self.source / crate
        wanted = self.compiler(front)
        compiler = rustc(front)
        if (found := compiler["release"]) != wanted:
            raise SystemExit(f"{crate} builds with rustc {wanted}; this computer's is {found}")
        self.out.mkdir(parents=True, exist_ok=True)
        before = set(self.out.glob("*.whl"))
        if cache is not None:
            cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="native-build-") if cache is None else contextlib.nullcontext(str(cache)) as folder:
            work = Path(folder).resolve()
            programs, suffix = work / "maturin" / ("Scripts" if sys.platform == "win32" else "bin"), ".exe" if sys.platform == "win32" else ""
            python = programs / f"python{suffix}"
            subprocess.run([self.uv, "venv", "--quiet", "--allow-existing", str(work / "maturin")], check=True)
            subprocess.run([self.uv, "pip", "install", "--quiet", "--python", str(python), "--require-hashes", "--no-deps", "-r", str(self.source / MATURIN)],
                           check=True)
            sysroot = subprocess.run(["rustc", "--print", "sysroot"], cwd=front, check=True, capture_output=True, text=True).stdout.strip()
            renamed = ((self.source.resolve(), "/galaius"), (work, "/build"), (sysroot, "/rustc-sysroot"))
            environment = os.environ | {
                "CARGO_HOME": str(work / "cargo"), "CARGO_TARGET_DIR": str(work / "target"), "CARGO_INCREMENTAL": "0",
                "SOURCE_DATE_EPOCH": str(int(released_at.timestamp())),
                "RUSTFLAGS": " ".join(f"--remap-path-prefix={path}={name}" for path, name in renamed),
            }
            # In the wheel as its licence file (`license-files` of the crate's pyproject.toml).
            program = tomllib.loads((front / "Cargo.toml").read_text(encoding="utf-8"))["package"]["name"]
            Crates.notices(front, program, compiler["host"], found, environment).written(front / NOTICES)
            subprocess.run([str(programs / f"maturin{suffix}"), "build", "--release", "--locked", "--out", str(self.out.resolve())],
                           cwd=front, env=environment, check=True)
        (built,) = set(self.out.glob("*.whl")) - before
        return built

    def build(self, commit: str, released_at: datetime, signer: ReleaseSigner | None, native_dir: Path | None = None) -> Release:
        self.out.mkdir(parents=True, exist_ok=True)
        stamped = self.source / "galaius" / "data" / BuildIdentity.path
        version = tomllib.loads((self.source / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
        stamped.write_text(BuildIdentity(version=version, released_at=released_at, commit=commit).model_dump_json() + "\n", encoding="utf-8")
        wheels = (self.wheel(self.source), self.wheel(self.core))
        lock = self.lock()
        release = Release.described(wheels, lock, commit, released_at, self.lifetime,
                                    native=handed_native(native_dir, self.out) if native_dir is not None else ())
        (self.out / "release.json").write_bytes(release.document())
        if signer is not None:
            (self.out / "release.json.sig").write_bytes(signer.signature(release.document()))
        return release


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--source", type=Path, required=True)
    build.add_argument("--core", type=Path, required=True)
    build.add_argument("--commit", required=True)
    build.add_argument("--released-at", type=datetime.fromisoformat, required=True)
    build.add_argument("--key", type=Path)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--native-dir", type=Path)
    checked = commands.add_parser("native", help="this platform's native wheel alone (the `native` workflow)")
    for name, kind in (("--source", Path), ("--released-at", datetime.fromisoformat), ("--out", Path)):
        checked.add_argument(name, type=kind, required=True)
    checked.add_argument("--crate", default="rust/front")
    checked.add_argument("--cache", type=Path)
    args = parser.parse_args()
    if args.command == "native":
        print(Publisher(args.source, args.source, args.out).native_wheel(args.released_at, args.crate, args.cache))
        return
    release = Publisher(args.source, args.core, args.out).build(args.commit, args.released_at, ReleaseSigner.load(args.key) if args.key else None,
                                                                native_dir=args.native_dir)
    print(f"release {release.label()} {release.commit[:12]} into {args.out}" + (" (signed)" if args.key else " (unsigned: signed on the release host)"))


if __name__ == "__main__":
    main()
