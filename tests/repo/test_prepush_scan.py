"""The pre-push scan runs the repository's own rules on every push, whatever the push changes (2026-11-23: a new module made `galaius/agents` hold 21 files, the
affected-tests scan named no test for it, and main went red on GitHub)."""

import os
import shutil
import signal
import subprocess
import sys
import time
from fnmatch import fnmatch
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


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("changed", "runs"), [("galaius/server/tools/agents.py", True), ("galaius/server/shared.py", False)])
def test_a_push_that_changes_a_tool_checks_the_lists_kept_of_every_tool(tmp_path: Path, changed: str, runs: bool) -> None:
    """2026-12-29: a tool's words changed and its kept list did not; no test names that tool's module, so GitHub was first to say it."""
    for file in (changed, "tests/server/test_tool_catalog.py"):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text("one\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "one")
    (tmp_path / changed).write_text("two\n")
    git(tmp_path, "commit", "-qam", "two")
    assert listed(tmp_path, "HEAD~1..HEAD") == (["tests/server/test_tool_catalog.py"] if runs else [])


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("after", "runs"), [("x = 1  # said better\n", False), ("x = 2  # said\n", True), ("x = (\n", True)], ids=["comment", "code", "unreadable"])
def test_a_module_whose_comments_alone_changed_brings_no_test(tmp_path: Path, after: str, runs: bool) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_mod.py").write_text("import galaius.config.settings\n")
    (tmp_path / "galaius" / "config").mkdir(parents=True)
    module = tmp_path / "galaius" / "config" / "settings.py"
    module.write_text("x = 1  # said\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "one")
    module.write_text(after)
    git(tmp_path, "commit", "-qam", "two")
    assert listed(tmp_path, "HEAD~1..HEAD") == (["tests/test_mod.py"] if runs else [])


RELEASE = {"pyproject.toml": ('version = "1.0"', 'version = "1.1"'), "uv.lock": ('version = "1.0"', 'version = "1.1"')}


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("move", "rerun"), [
    ({"README.md": ("", "moved")}, False),
    (RELEASE, False),   # a deploy's version commit
    ({"CHANGELOG.md": ("- a", "- a, moved")}, False),   # every change writes in it, a few lines from this one's
    ({"galaius/agents/run.py": ("y = 1", "y = 3")}, True),   # the change's own file, far from its lines: the rebase is clean
    ({"tests/conftest.py": ("", "moved")}, True),
    ({"uv.lock": ('version = "2.0"', 'version = "2.1"')}, True),   # a dependency
], ids=["unrelated", "release", "changelog", "own-file", "conftest", "dependency"])
def test_a_change_that_passed_reruns_only_the_repository_rules_after_a_rebase_its_files_never_saw(tmp_path: Path, move: dict[str, tuple[str, str]], rerun: bool) -> None:
    (tmp_path / "tests" / "repo").mkdir(parents=True)
    (tmp_path / "tests" / "repo" / "test_folder_size.py").write_text("def test_x(): pass\n")
    (tmp_path / "tests" / "test_mod.py").write_text("import galaius.agents.run\n")
    (tmp_path / "galaius" / "agents").mkdir(parents=True)
    (tmp_path / "galaius" / "agents" / "run.py").write_text("x = 1\n\n\n\n\ny = 1\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "1.0"\n')
    (tmp_path / "uv.lock").write_text('[[package]]\nname = "p"\nversion = "1.0"\n\n[[package]]\nname = "dep"\nversion = "2.0"\n')
    (tmp_path / "CHANGELOG.md").write_text("- a\n- b\n- c\n- d\n")
    git(tmp_path, "init", "-q", "-b", "main")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    git(tmp_path, "checkout", "-qb", "change")
    (tmp_path / "galaius" / "agents" / "run.py").write_text("x = 2\n\n\n\n\ny = 1\n")
    (tmp_path / "CHANGELOG.md").write_text("- a\n- b\n- c\n- d, changed\n")
    git(tmp_path, "commit", "-qam", "change")
    everything = ["tests/repo/test_folder_size.py", "tests/test_mod.py"]
    assert listed(tmp_path, "main..change") == everything
    # The pass the hook records: the base it ran on, then its test files.
    patch = subprocess.run(["git", "-C", str(tmp_path), "diff", "--binary", "main", "change", "--", "galaius"], capture_output=True, check=True).stdout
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


#: Stands for `uv` on the hook's PATH: `uv run … pytest … <files>` records each call (how many run at that moment, then its files) under
#: `.fake/` of the repository it runs in; a file named in `.fake/red/` fails that many times; with `.fake/together` a call passes only once
#: a second one has started beside it. Anything else `uv` is asked (the wheel build) passes.
FAKE_UV = r"""#!/usr/bin/env bash
case " $* " in *" pytest "*) ;; *) exit 0 ;; esac
files=""; for word in "$@"; do case "$word" in tests/*) files="$files $word" ;; esac; done
state=.fake; mkdir -p "$state/running" "$state/started"
touch "$state/running/$$" "$state/started/$$"
echo "$(ls "$state/running" | wc -l | tr -d ' ')$files" >> "$state/calls"
code=0
if [ -f "$state/together" ]; then
  code=1
  for _ in $(seq 200); do [ "$(ls "$state/started" | wc -l)" -ge 2 ] && { code=0; break; }; sleep 0.1; done
fi
for file in $files; do
  left="$(cat "$state/red/$(basename "$file")" 2>/dev/null || echo 0)"
  [ "$left" -gt 0 ] && { echo $((left - 1)) > "$state/red/$(basename "$file")"; echo "FAILED $file"; code=1; }
done
rm -f "$state/running/$$"
exit "$code"
"""


def pushing(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A repository whose change `main..change` touches two modules, each named by one test file, and the environment a push of it runs
    the scan in: three parts of one file, two at once, a `uv` that stands for the tests, no user manager (each part a plain process)."""
    repo, tools = tmp_path / "repo", tmp_path / "tools"
    (repo / "tests" / "repo").mkdir(parents=True)
    (repo / "galaius").mkdir()
    tools.mkdir()
    (repo / "tests" / "repo" / "test_folder_size.py").write_text("def test_x(): pass\n")
    for name in ("a", "b"):
        (repo / "galaius" / f"{name}.py").write_text("x = 1\n")
        (repo / "tests" / f"test_{name}.py").write_text(f"import galaius.{name}\n")
    (repo / ".gitignore").write_text(".fake/\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    git(repo, "checkout", "-qb", "change")
    for name in ("a", "b"):
        (repo / "galaius" / f"{name}.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "change")
    (tools / "uv").write_text(FAKE_UV)
    (tools / "systemctl").write_text("#!/bin/sh\nexit 1\n")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    (repo / ".fake" / "red").mkdir(parents=True)
    return repo, {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "PREPUSH_TEST_BATCH": "1", "PREPUSH_TEST_JOBS": "2"}


def push(repo: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCAN), "main..change"], cwd=repo, capture_output=True, text=True, env=environment, timeout=120)


@pytest.mark.skipif(shutil.which("flock") is None, reason="without it each push has places of its own")
def test_pushes_of_one_computer_share_the_places_their_parts_run_in(tmp_path: Path) -> None:
    """Two pushes at once ran eight parts, 2.4 GB of the memory every agent shares, while fifteen turns waited for it."""
    import fcntl   # not on Windows, which has no flock program either

    repo, environment = pushing(tmp_path)
    records = repo / ".git" / "prepush-passed"
    records.mkdir()
    with open(records / ".place-1", "w") as first, open(records / ".place-2", "w") as second:   # another push holds both
        for place in (first, second):
            fcntl.flock(place, fcntl.LOCK_EX)
        waiting = subprocess.Popen(["bash", str(SCAN), "main..change"], cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=environment)
        with pytest.raises(subprocess.TimeoutExpired):
            waiting.wait(timeout=4)
        assert not (repo / ".fake" / "calls").exists(), "a part ran beside the other push's"
    _, said = waiting.communicate(timeout=60)
    assert waiting.returncode == 0 and "3 of 3 done" in said, said


def calls(repo: Path) -> list[str]:
    return (repo / ".fake" / "calls").read_text().splitlines()


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
def test_the_parts_run_side_by_side_and_the_first_line_says_how_long_and_how_to_push_past_a_time_limit(tmp_path: Path) -> None:
    """2026-12-20: 13 parts one after the other, each mostly asleep, took an hour; the command that pushed had a one-hour limit and died at 11 of 13."""
    repo, environment = pushing(tmp_path)
    (repo / ".fake" / "together").touch()   # a part passes only while another runs beside it
    done = push(repo, environment)
    assert done.returncode == 0, done.stderr
    first = done.stderr.splitlines()[0]
    assert "3 test file(s)" in first and "3 part(s)" in first and "2 at once" in first and "about 1 min" in first, first
    assert "time limit" in first and "git push" in first and "goes on" in first, first
    assert [line for line in done.stderr.splitlines() if "3 of 3 done" in line], done.stderr   # a line of progress per part


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("reds", "pushed"), [(1, True), (2, False)], ids=["red-beside-the-others", "red-alone-too"])
def test_a_red_part_is_run_once_more_alone_before_it_counts_and_a_cut_push_goes_on_where_it_stopped(tmp_path: Path, reds: int, pushed: bool) -> None:
    """2026-12-20: four parts side by side gave one timing red that passed alone; a push killed at 11 green parts of 13 started over from none."""
    repo, environment = pushing(tmp_path)
    (repo / ".fake" / "red" / "test_b.py").write_text(f"{reds}\n")
    done = push(repo, environment)
    assert (done.returncode == 0) is pushed, done.stderr
    assert [line.split()[1] for line in calls(repo)].count("tests/test_b.py") == 2, "red once: run once more, never a third time"
    assert calls(repo)[-1] == "1 tests/test_b.py", "the second run has the computer to itself"
    if pushed:
        assert "passed alone" in done.stderr, done.stderr
        return
    assert "FAILED tests/test_b.py" in done.stderr, "what failed is shown"
    assert listed(repo, "main..change") == ["tests/test_b.py"], "the parts that passed are kept"
    again = push(repo, environment)   # the same push, started again
    assert again.returncode == 0, again.stderr
    assert [line.split()[1] for line in calls(repo)].count("tests/test_a.py") == 1, "not run a second time"
    assert listed(repo, "main..change") == [], "the same files, all passed"


#: Stand for a systemd computer: `systemd-run` notes the unit it is asked for and waits on it as `--wait` does; `systemctl stop` notes what it is given.
FAKE_SYSTEMD_RUN = r"""#!/usr/bin/env bash
unit="none"; for word in "$@"; do case "$word" in --unit=*) unit="${word#--unit=}" ;; esac; done
echo "$unit" >> .fake/units
exec sleep 60
"""
FAKE_SYSTEMCTL = """#!/bin/sh
case " $* " in *" stop "*) for word; do echo "$word"; done >> .fake/stopped ;; esac
"""


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
def test_a_push_cut_short_ends_the_test_parts_it_started(tmp_path: Path) -> None:
    """Each part is a service of the user manager: it went on for half an hour with nobody left to read it, beside the push started again."""
    repo, environment = pushing(tmp_path)
    for name, said in (("systemd-run", FAKE_SYSTEMD_RUN), ("systemctl", FAKE_SYSTEMCTL)):
        (tmp_path / "tools" / name).write_text(said)
        (tmp_path / "tools" / name).chmod(0o755)
    units, stopped = repo / ".fake" / "units", repo / ".fake" / "stopped"
    pushed = subprocess.Popen(["bash", str(SCAN), "main..change"], cwd=repo, env=environment, start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until = time.monotonic() + 60
        while (len(units.read_text().split()) if units.exists() else 0) < 2 and time.monotonic() < until:
            time.sleep(0.05)
        os.killpg(pushed.pid, signal.SIGTERM)   # as `timeout` ends a command
        assert pushed.wait(timeout=60) != 0
    finally:
        if pushed.poll() is None:
            os.killpg(pushed.pid, signal.SIGKILL)
    asked = stopped.read_text().split() if stopped.exists() else []
    started = units.read_text().split()
    assert len(started) == 2 and all(any(fnmatch(f"{unit}.service", pattern) for pattern in asked) for unit in started), (started, asked)


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("after", "rerun"), [
    ("same", []),
    ("one-byte", ["tests/repo/test_folder_size.py", "tests/repo/test_history.py", "tests/test_a.py", "tests/test_b.py"]),
    ("reads-the-commits", ["tests/repo/test_history.py"]),
    ("tested-with-an-edit-not-committed", ["tests/repo/test_folder_size.py", "tests/repo/test_history.py", "tests/test_a.py", "tests/test_b.py"]),
])
def test_the_very_files_that_passed_are_not_run_again_when_main_took_a_part_of_the_change(tmp_path: Path, after: str, rerun: list[str]) -> None:
    """2026-12-28: 176 test files passed in 48 min, main then took one of the change's commits, and all 176 started over on the same bytes."""
    repo, environment = pushing(tmp_path)
    history = 'subprocess.run(["git", "-C", str(REPO), "log"])' if after == "reads-the-commits" else "pass"
    (repo / "tests" / "repo" / "test_history.py").write_text(f"def test_x(): {history}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "one more rule")
    if after == "tested-with-an-edit-not-committed":
        (repo / "galaius" / "b.py").write_text("x = 3\n")
    assert push(repo, environment).returncode == 0
    git(repo, "checkout", "-q", "--", ".")
    tested = git(repo, "rev-parse", "change^{tree}")
    git(repo, "checkout", "-q", "main")   # main takes a part of it, as a commit of its own
    (repo / "galaius" / "a.py").write_text("x = 2\n")
    git(repo, "commit", "-qam", "a part of the change")
    git(repo, "checkout", "-q", "change")
    git(repo, "merge", "-q", "--no-edit", "main")
    assert git(repo, "rev-parse", "change^{tree}") == tested
    if after == "one-byte":
        (repo / "galaius" / "b.py").write_text("x = 4\n")
        git(repo, "commit", "-qam", "one byte")
    assert listed(repo, "main..change") == rerun
    if after == "same":
        ran = len(calls(repo))
        again = push(repo, environment)
        assert again.returncode == 0 and "4 of this push's test file(s)" in again.stderr and len(calls(repo)) == ran, again.stderr
        git(repo, "checkout", "-q", "main")   # main moves once more before the push lands: the rebased change is still known as passed
        (repo / "README.md").write_text("moved\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "moved")
        git(repo, "checkout", "-q", "change")
        git(repo, "merge", "-q", "--no-edit", "main")
        assert listed(repo, "main..change") == ["tests/repo/test_folder_size.py", "tests/repo/test_history.py"]


@pytest.mark.skipif(sys.platform == "win32", reason="the pre-push scan is a POSIX shell script: the owner pushes from Linux, Windows has no `bash` it can rely on")
@pytest.mark.parametrize(("holder", "started", "ref", "pushed"), [
    ("alive", "before", "refs/heads/main", False),
    ("alive", "while-the-tests-run", "refs/heads/main", False),
    ("alive", "before", "refs/heads/release/1", True),
    ("gone", "before", "refs/heads/main", True),
    (None, "", "refs/heads/main", True),
])
def test_a_push_to_main_waits_while_a_release_is_signed_from_it(tmp_path: Path, holder: str | None, started: str, ref: str, pushed: bool) -> None:
    """2026-12-21: a push landed on main while a release was being built from its tip: the release came from the newer commit, and the run that
    had asked for it was refused. A linked worktree reads the same hold as its repository."""
    main, linked = tmp_path / "main", tmp_path / "linked"
    (main / ".githooks").mkdir(parents=True)
    for name in ("pre-push", "private-terms.sh", "encoded.py"):
        (main / ".githooks" / name).write_text((SCAN.parent / name).read_text())
    ended = subprocess.Popen(["true"])
    ended.wait()
    hold = f"{os.getpid() if holder == 'alive' else ended.pid} a release is being signed\n" if holder else ""
    file = main / ".git" / "info" / "push-hold"
    (main / ".githooks" / "affected-tests.sh").write_text(f"printf '{hold.strip()}' > '{file}'\n" if started == "while-the-tests-run" else "true\n")
    for script in (main / ".githooks").iterdir():
        script.chmod(0o755)
    git(main, "init", "-q", "-b", "main")
    git(main, "add", "-A")
    git(main, "commit", "-qm", "one")
    git(main, "worktree", "add", "-q", str(linked), "-b", "change")
    if hold and started == "before":
        file.parent.mkdir(exist_ok=True)
        file.write_text(hold)
    sha = git(linked, "rev-parse", "HEAD").strip()
    done = subprocess.run([str(linked / ".githooks" / "pre-push"), "origin", "git@github.com:AlanBlanchet/galaius.git"], cwd=linked, capture_output=True, text=True,
                          input=f"refs/heads/change {sha} {ref} {'0' * 40}\n")
    assert (done.returncode == 0) == pushed, done.stderr
    assert ("main is held: a release is being signed" in done.stderr) != pushed, done.stderr
    assert not pushed or "push-hold" not in done.stderr, done.stderr
