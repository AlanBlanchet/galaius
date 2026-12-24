"""`scripts/bundle.py` lists, beside each archive's size, the disk its files take once unpacked, as `du` counts it (whole
4 KiB blocks, one per folder): what an installer tells a person before the download starts."""

import importlib.util
import os
import subprocess
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

from tests.support.paths import REPO


def bundle_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bundle", REPO / "scripts" / "bundle.py")
    assert spec is not None and spec.loader is not None
    bundle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle)
    return bundle


def packed(tmp_path: Path) -> tuple[Path, int, int]:
    root = tmp_path / "root"
    (root / "bin").mkdir(parents=True)
    (root / "bin/galaius").write_bytes(b"a" * 1000)
    (root / "lib.py").write_bytes(b"b" * 4097)
    (root / "empty").write_bytes(b"")
    (root / "link").symlink_to("lib.py")
    return bundle_script().Bundler.packed(root, tmp_path / "program.tar.gz")


@pytest.mark.skipif(os.name == "nt", reason="symlinks")
def test_a_packed_program_reports_whole_blocks_per_file_and_folder(tmp_path: Path) -> None:
    path, unpacked, _ = packed(tmp_path)
    with tarfile.open(path):
        pass
    # the folder, bin/, 1000 B -> 1 block, 4097 B -> 2 blocks, an empty file and a symlink -> none
    assert unpacked == 4096 * (1 + 1 + 1 + 2)


@pytest.mark.skipif(os.name == "nt" or not Path("/usr/bin/du").exists(), reason="du")
def test_the_figure_is_within_a_few_percent_of_du_on_this_file_system(tmp_path: Path) -> None:
    _, unpacked, _ = packed(tmp_path)
    measured = int(subprocess.run(["du", "-sk", str(tmp_path / "root")], capture_output=True, text=True, check=True).stdout.split()[0]) * 1024
    if os.statvfs(tmp_path).f_bsize != 4096:
        pytest.skip("not a 4 KiB block file system")
    assert abs(unpacked - measured) <= 0.05 * measured


def test_an_archives_bytes_before_our_own_files_are_the_last_releases(tmp_path: Path) -> None:
    """A release changes a few MB of ours among 700: what comes before is the same bytes, so a server image carries it once."""
    bundler, site = bundle_script().Bundler, Path("lib/site-packages")
    heads, wholes = [], []
    for version in ("1", "2"):
        root = tmp_path / version / "root"
        for name, data in {"zlib/__init__.py": b"x = 1\n" * 9000, "galaius/a.py": version.encode() * 7000, "galaius-%s.dist-info/METADATA" % version: b"m"}.items():
            (path := root / site / name).parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        ours = frozenset(path.relative_to(root) for path in (root / site).glob("galaius*"))
        path, _, stable = bundler.packed(root, tmp_path / version / "program.tar.gz", ours)
        heads.append(path.read_bytes()[:stable]), wholes.append(path.read_bytes())
        with tarfile.open(path) as archive:
            names = [member.name for member in archive]
            assert set(names[-4:]) == {
                (site / name).as_posix() for name in (f"galaius-{version}.dist-info", f"galaius-{version}.dist-info/METADATA", "galaius", "galaius/a.py")}
            assert archive.extractfile((site / "galaius/a.py").as_posix()).read() == version.encode() * 7000
    assert heads[0] == heads[1] and len(heads[0]) > 100 and wholes[0] != wholes[1]
