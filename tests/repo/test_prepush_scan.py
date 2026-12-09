"""The pre-push scan runs the repository's own rules on every push, whatever the push changes (2026-11-23: a new module made `galaius/agents` hold 21 files, the
affected-tests scan named no test for it, and main went red on GitHub)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCAN = Path(__file__).resolve().parents[2] / ".githooks" / "affected-tests.sh"


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t", *arguments], capture_output=True, text=True, check=True).stdout


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
def test_a_push_that_changes_no_test_still_runs_the_repository_rules_but_not_the_browser_one(tmp_path: Path) -> None:
    (tmp_path / "tests" / "repo").mkdir(parents=True)
    for name in ("test_folder_size.py", "test_module_names.py", "test_workplace_motion.py"):
        (tmp_path / "tests" / "repo" / name).write_text("def test_x(): pass\n")
    (tmp_path / "README.md").write_text("one\n")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "one")
    (tmp_path / "README.md").write_text("two\n")
    (tmp_path / "newmodule.py").write_text("x = 1\n")   # a source file no test names
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "two")
    done = subprocess.run(["bash", str(SCAN), "HEAD~1..HEAD"], cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "PREPUSH_LIST_ONLY": "1"})
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["tests/repo/test_folder_size.py", "tests/repo/test_module_names.py"]
    empty = subprocess.run(["bash", str(SCAN), "HEAD..HEAD"], cwd=tmp_path, capture_output=True, text=True, env={**os.environ, "PREPUSH_LIST_ONLY": "1"})
    assert empty.stdout == "", "nothing pushed, nothing run"


def listed(folder: Path, push_range: str) -> list[str]:
    done = subprocess.run(["bash", str(SCAN), push_range], cwd=folder, capture_output=True, text=True, env={**os.environ, "PREPUSH_LIST_ONLY": "1"})
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


RELEASE = {"pyproject.toml": ('version = "1.0"', 'version = "1.1"'), "uv.lock": ('version = "1.0"', 'version = "1.1"')}


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("move", "rerun"), [
    ({"README.md": ("", "moved")}, False),
    (RELEASE, False),   # a deploy's version commit
    ({"galaius/agents/run.py": ("y = 1", "y = 3")}, True),   # the change's own file, far from its lines: the rebase is clean
    ({"tests/conftest.py": ("", "moved")}, True),
    ({"uv.lock": ('version = "2.0"', 'version = "2.1"')}, True),   # a dependency
], ids=["unrelated", "release", "own-file", "conftest", "dependency"])
def test_a_change_that_passed_reruns_only_the_repository_rules_after_a_rebase_its_files_never_saw(tmp_path: Path, move: dict[str, tuple[str, str]], rerun: bool) -> None:
    (tmp_path / "tests" / "repo").mkdir(parents=True)
    (tmp_path / "tests" / "repo" / "test_folder_size.py").write_text("def test_x(): pass\n")
    (tmp_path / "tests" / "test_mod.py").write_text("import galaius.agents.run\n")
    (tmp_path / "galaius" / "agents").mkdir(parents=True)
    (tmp_path / "galaius" / "agents" / "run.py").write_text("x = 1\n\n\n\n\ny = 1\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "1.0"\n')
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "p"\nversion = "1.0"\n\n[[package]]\nname = "dep"\nversion = "2.0"\n')
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "change")
    (tmp_path / "galaius" / "agents" / "run.py").write_text("x = 2\n\n\n\n\ny = 1\n")
    git(tmp_path, "commit", "-qam", "change")
    everything = ["tests/repo/test_folder_size.py", "tests/test_mod.py"]
    assert listed(tmp_path, "main..change") == everything
    # The pass the hook records: the base it ran on, then its test files.
    patch = subprocess.run(["git", "-C", str(tmp_path), "diff", "--binary", "main", "change"], capture_output=True, check=True).stdout
    key = subprocess.run(["git", "-C", str(tmp_path), "patch-id", "--stable"], input=patch, capture_output=True, check=True).stdout.split()[0].decode()
    records = tmp_path / ".git" / "prepush-passed"
    records.mkdir()
    (records / key).write_text(git(tmp_path, "rev-parse", "main") + "\n".join(everything) + "\n")
    assert listed(tmp_path, "main..change") == ["tests/repo/test_folder_size.py"], "the same change on the same base"
    git(tmp_path, "checkout", "-q", "main")   # main moves, then the change is rebased on it
    for name, (old, new) in move.items():
        target = tmp_path / name
        target.write_text(target.read_text().replace(old, new, 1) if old else new + "\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "moved")
    git(tmp_path, "rebase", "-q", "main", "change")
    assert listed(tmp_path, "main..change") == (everything if rerun else ["tests/repo/test_folder_size.py"])
