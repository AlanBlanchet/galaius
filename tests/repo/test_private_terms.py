"""The tracked hooks refuse private material listed in the untracked `<git-common-dir>/info/private-terms`,
through every channel it could leave by: a staged diff, a commit message, a pushed commit's message, a
pushed branch name. A clean push still goes through, so the guard is a filter, not a wall."""

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest
from tests.support.paths import REPO

HOOKS = REPO / ".githooks"
TERM = "zz-sample-private-term"


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", f"core.hooksPath={HOOKS}")
    return subprocess.run(["git", *identity, *args], cwd=cwd, env=env, text=True, errors="replace", capture_output=True, check=False)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    (work / ".git" / "info" / "private-terms").write_text(f"# sample list\n{TERM}\n")
    git(work, "remote", "add", "origin", str(remote))
    (work / "seed.txt").write_text("seed\n")
    git(work, "add", "seed.txt")
    assert git(work, "commit", "-q", "--no-verify", "-m", "seed").returncode == 0
    return work


def commit_unchecked(work: Path, text: str, message: str) -> None:
    (work / "file.txt").write_text(text)
    git(work, "add", "file.txt")
    assert git(work, "commit", "-q", "--no-verify", "-m", message).returncode == 0


def test_commit_refuses_a_staged_diff_naming_a_private_term(work: Path) -> None:
    (work / "file.txt").write_text(f"see {TERM.upper()} for details\n")
    git(work, "add", "file.txt")
    result = git(work, "commit", "-m", "clean message")
    assert result.returncode != 0 and "private material" in result.stdout + result.stderr
    assert git(work, "rev-list", "--count", "HEAD").stdout.strip() == "1"


def test_commit_refuses_a_message_naming_a_private_term(work: Path) -> None:
    message = work / ".git" / "COMMIT_EDITMSG"
    message.write_text(f"fix: drop {TERM}\n")
    # `git hook run`: the hook alone, through the shell git runs it with on every system.
    result = git(work, "hook", "run", "commit-msg", "--", str(message))
    assert result.returncode != 0 and "commit message" in result.stderr


@pytest.mark.parametrize(
    ("text", "message", "ref", "channel"),
    [
        (f"{TERM}\n", "clean", "main", "in a diff"),
        ("clean\n", f"mentions {TERM}", "main", "in a commit message"),
        ("clean\n", "clean", TERM, "in a branch name"),
    ],
)
def test_push_refuses_every_channel(work: Path, text: str, message: str, ref: str, channel: str) -> None:
    commit_unchecked(work, text, message)
    result = git(work, "push", "origin", f"HEAD:refs/heads/{ref}")
    assert result.returncode != 0 and f"private term {channel}" in result.stderr
    assert git(work, "ls-remote", "origin").stdout == ""


def encoded(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


SENTENCE = f"~~~ é ??? notes about {TERM} >>> and more"   # its encoding holds both characters the url-safe alphabet replaces
HOME = "/ho" + "me/sample/notes.txt"


@pytest.mark.parametrize(("text", "reason"), [
    pytest.param(encoded(TERM), "private term in a diff", id="alone"),
    pytest.param(encoded(SENTENCE).rstrip("="), "private term in a diff", id="unpadded"),
    pytest.param(base64.urlsafe_b64encode(SENTENCE.encode()).decode(), "private term in a diff", id="url-safe"),
    pytest.param(json.dumps({"body": f"first line\n{encoded(SENTENCE)}\nlast"}), "private term in a diff", id="in-a-json-string"),
    pytest.param(encoded(json.dumps({"body": f"first line\n{TERM}"})), "private term in a diff", id="json-inside"),
    pytest.param(encoded(json.dumps({"body": encoded(SENTENCE)})), "private term in a diff", id="nested"),
    pytest.param(base64.encodebytes(f"{'x' * 50}{TERM}{'y' * 90}".encode()).decode(), "private term in a diff", id="wrapped"),
    pytest.param(f"sha-{encoded(SENTENCE)}", "private term in a diff", id="after-a-dash"),
    pytest.param(encoded(HOME), "machine-local home path", id="home-path"),
])
def test_push_reads_what_base64_holds(work: Path, text: str, reason: str) -> None:
    assert TERM not in text
    commit_unchecked(work, f"{text}\n", "clean")
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0 and reason in result.stderr
    assert "[in base64 " in result.stderr, "the refusal names the run to look for"


def test_a_line_holding_a_byte_that_is_no_text_is_read(work: Path) -> None:
    (work / "file.txt").write_bytes(b"caf\xe9 " + TERM.encode() + b"\n")
    git(work, "add", "file.txt")
    staged = git(work, "commit", "-m", "clean")
    assert staged.returncode != 0 and "private material" in staged.stdout + staged.stderr
    assert git(work, "commit", "-q", "--no-verify", "-m", "clean").returncode == 0
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0 and "private term in a diff" in result.stderr


@pytest.mark.parametrize("state", ["dead-link", "folder", "no-pattern", "no-list"])
def test_nothing_leaves_when_the_list_is_there_and_cannot_be_read(work: Path, state: str) -> None:
    """A list that could not be read checked nothing. No list at all is an ordinary clone: it says so and goes on."""
    terms = work / ".git" / "info" / "private-terms"
    terms.unlink()
    if state == "dead-link":
        try:
            terms.symlink_to(work / "gone")
        except OSError:
            pytest.skip("this account may not create links")
    elif state == "folder":
        terms.mkdir()
    elif state == "no-pattern":
        terms.write_text(f"{TERM}\n(unclosed\n")
    commit_unchecked(work, "clean\n", "clean")
    message = work / ".git" / "COMMIT_EDITMSG"
    message.write_text("clean\n")
    said = git(work, "hook", "run", "commit-msg", "--", str(message))
    pushed = git(work, "push", "origin", "HEAD:refs/heads/main")
    if state == "no-list":
        assert said.returncode == pushed.returncode == 0 and "scan skipped" in pushed.stderr
        return
    assert said.returncode != 0 and pushed.returncode != 0 and "nothing was checked" in pushed.stderr
    assert git(work, "ls-remote", "origin").stdout == ""
    (work / "file.txt").write_text("clean too\n")
    git(work, "add", "file.txt")
    assert "nothing was checked" in git(work, "commit", "-m", "clean").stderr


def test_push_lets_encoded_bytes_that_are_no_text_through(work: Path) -> None:
    """A picture in a page, a lock file's digests, a text without a term: each is read, none is refused."""
    picture = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 400).decode()
    digests = "\n".join(f'"integrity": "sha512-{base64.b64encode(bytes((n * k) % 251 for k in range(64))).decode()}"' for n in range(1, 200))
    commit_unchecked(work, f'<img src="data:image/png;base64,{picture}">\n{digests}\n{encoded("a clean sentence")}\n', "clean")
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode == 0, result.stderr


#: A made-up home folder as Claude names a project by it; split, so this file holds none.
DASHED = "-home" + "-casey"


@pytest.mark.parametrize("where", ["line", "message", "base64"])
@pytest.mark.parametrize("text", [
    pytest.param(f"{DASHED}-dev-app/session.jsonl", id="a-dash-follows"), pytest.param(f"[{DASHED}]", id="a-bracket"), pytest.param(f'folder = "{DASHED}"', id="a-quote"),
    pytest.param(f"kept in {DASHED}", id="the-end-of-the-line"), pytest.param(f"~/.claude/projects/{DASHED}/x", id="a-slash"), pytest.param(DASHED, id="alone"),
])
def test_push_refuses_a_home_folder_written_with_dashes(work: Path, text: str, where: str) -> None:
    commit_unchecked(work, f"{encoded('see ' + text + ' for the rest') if where == 'base64' else text if where == 'line' else 'clean'}\n", text if where == "message" else "clean")
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0 and "home folder, written with dashes" in result.stderr
    assert git(work, "ls-remote", "origin").stdout == ""


@pytest.mark.parametrize("text", ["take-home-pay", "a -tmp-project-dev-my-app folder", "projects/-tmp-proj", "decoy-home/.ssh", "var(--home-gap)", 'data-home-seat="1"', "codex-home", "-home", "f'-home-{name}'"])
def test_push_lets_what_only_looks_like_a_home_folder_through(work: Path, text: str) -> None:
    commit_unchecked(work, f"{text}\n", f"keep {text}")
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode == 0, result.stderr


def test_push_lets_clean_commits_through(work: Path) -> None:
    commit_unchecked(work, "clean\n", "clean")
    assert git(work, "push", "origin", "HEAD:refs/heads/main").returncode == 0


def test_force_push_over_a_remote_tip_this_clone_never_saw_is_still_scanned(work: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "remote.git"), str(other)], check=True)
    commit_unchecked(other, "theirs\n", "theirs")
    assert git(other, "push", "-q", "origin", "HEAD:refs/heads/main").returncode == 0
    commit_unchecked(work, f"{TERM}\n", "clean")
    result = git(work, "push", "--force", "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0 and "private term in a diff" in result.stderr


def test_push_refuses_adding_private_notes_but_lets_their_removal_through(work: Path) -> None:
    notes = work / ".github" / "research" / "notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("notes\n")
    git(work, "add", "-f", str(notes))
    assert git(work, "commit", "-q", "--no-verify", "-m", "notes").returncode == 0
    result = git(work, "push", "origin", "HEAD:refs/heads/main")
    assert result.returncode != 0 and "private notes/research files" in result.stderr
    assert git(work, "push", "-q", "--no-verify", "origin", "HEAD:refs/heads/main").returncode == 0  # an old leak
    git(work, "rm", "-q", "--cached", str(notes))
    assert git(work, "commit", "-q", "--no-verify", "-m", "drop notes").returncode == 0
    assert git(work, "push", "origin", "HEAD:refs/heads/main").returncode == 0
