"""The hook that refuses an agent's deletion of a whole project (`galaius.hooks.folder_guard`): which command deletes what is read
here on a made-up home; nothing is ever run."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from galaius import server as srv
from galaius.hooks import folder_guard, guard_argv

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the guard reads a POSIX shell's commands")


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A home with a working folder of repositories and plain folders, the projects put here from the web, agents' own places."""
    home = tmp_path / "home"
    for folder in ("dev/shop/.git", "dev/shop/dist/js", "dev/shop/node_modules", "dev/shop/vendor/lib/.git", "dev/shop/src", "dev/shop/.worktrees/fix", "dev/notes/old", "dev/group/one/.git", "dev/group/two/.git",
                   "dev/slice", "perso/site/.git", "perso/blog/.git", "alone/.git", "Documents/taxes", ".galaius/projects/devis/build", ".galaius/out/run/clone/.git", ".cache/pip", ".config/galaius", ".local/share/Trash/files/shop", "disk/.Trash-1000/files"):
        (home / folder).mkdir(parents=True)
    (home / "dev/slice/.git").write_text("gitdir: ../shop/.git/worktrees/slice\n")
    (home / ".local/share/Trash/files/a.pdf").touch()
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    (home / "link").symlink_to(home / "dev/shop")
    (home / ".config/galaius/machine.json").write_text(json.dumps({"working_directory": str(home / "dev"), "agent_roots": ["shop"], "token": "x"}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("UNSET", raising=False)
    monkeypatch.setattr(folder_guard, "TEMPORARY", (str(tmp_path / "tmp"),))
    (tmp_path / "tmp/scratch").mkdir(parents=True)
    return home


def _said(command: str, home: Path, here: str = "dev/shop") -> str | None:
    command = command.replace("TMP", str(home.parent / "tmp"))
    return folder_guard.refusal(command, str(home / here), folder_guard.Projects(home / ".config/galaius/machine.json", home / ".galaius/projects"))


@pytest.mark.parametrize("command", [
    # the project, the home, a folder holding projects
    "rm -rf ~/dev/shop", "rm -fr $HOME/dev/shop/", 'rm -r "$HOME/dev/shop"', "rm --recursive --force -- ~/dev/shop", "rm ~/dev/shop -rf", "rm -rf ~", "rm -rf /", "rm -rf ~/dev", "rm -rf ~/.galaius/projects/devis",
    "rm -rf ~/.galaius/projects", "rm -rf ~/.galaius", "rm -rf ~/dev/notes", "rm -rf ~/perso", "rm -rf ~/perso/site", "rm -rf ~/dev/group", "rm -rf ~/dev/group/one", "rm -rf ~/alone",
    # where the shell stands, and what it computes
    "rm -rf .", "rm -rf ../shop", "rm -rf *", "rm -rf ./*", "rm -rf ~/dev/shop/*", 'rm -rf "$PWD"', "rm -rf $(pwd)", "cd .. && rm -rf shop", "cd ~/dev; rm -rf shop notes", "cd /tmp && cd - && rm -rf .", "P=~/dev/shop; rm -rf $P",
    'P="$HOME/dev"\nrm -rf "${P}/shop"', "rm -rf ~/dev/{shop,none}", "rm -rf ~/dev/sh*", "rm -rf ~/dev/*", "for p in shop notes; do rm -rf ~/dev/$p; done", "for p in ~/dev/*; do rm -rf \"$p\"; done", 'rm -rf "$UNSET"/*', "rm -rf ~/link/",
    # what starts it
    "sudo rm -rf ~/dev/shop", "sudo -u root rm -rf ~/dev/shop", "/bin/rm -rf ~/dev/shop", "\\rm -rf ~/dev/shop", "env A=1 rm -rf ~/dev/shop", "timeout -k 5 10 rm -rf ~/dev/shop", "nohup nice -n 5 rm -rf ~/dev/shop &", "bash -c 'rm -rf ~/dev/shop'",
    "bash -lc \"cd ~/dev && rm -rf shop\"", "eval rm -rf ~/dev/shop", "bash <<'EOF'\nrm -rf ~/dev/shop\nEOF", "true || rm -rf ~/dev/shop", "[ -d ~/dev/shop ] && rm -rf ~/dev/shop", "if true; then rm -rf ~/dev/shop; fi", "(cd ~/dev; rm -rf shop)",
    "# clean up\nrm -rf ~/dev/shop", "echo $(rm -rf ~/dev/shop)", "cat > a.txt <<EOF\nhello\nEOF\nrm -rf ~/dev/shop", "ls 2>/dev/null; rm -rf ~/dev/shop 2>&1 | tail -1", "clean() { rm -rf ~/dev/shop; }; clean",
    # other ways to delete a folder
    "find ~/dev/shop -delete", "find . -mindepth 1 -delete", "find ~/dev/shop -type f -delete", "find ~/dev/shop -exec rm -rf {} +", "find ~/dev -maxdepth 1 -name 'sh*' -exec rm -rf {} \\;", "find ~/dev -maxdepth 1 -mtime +300 | xargs rm -rf",
    "echo ~/dev/shop | xargs rm -rf", "ls -d ~/dev/shop | xargs -I {} rm -rf {}", "mv ~/dev/shop TMP/", "mv ~/dev/shop ~/.local/share/Trash/", "mv -t TMP ~/dev/shop",
    "python3 -c \"import shutil; shutil.rmtree('dist'); shutil.rmtree('.')\"", "python3 - <<'EOF'\nimport shutil, pathlib\nroot = pathlib.Path.home() / 'dev'\nshutil.rmtree(root / 'shop')\nEOF",
    "node -e \"require('fs').rmSync('../shop', {recursive: true})\"",
])
def test_a_whole_project_the_home_or_a_folder_of_projects_is_refused(home, command):
    said = _said(command, home)
    assert said is not None, "it may run"
    assert "nothing was deleted" in said and "Ask them first" in said and "Once they say yes" in said


@pytest.mark.parametrize("command", [
    "gio trash --empty", "gio trash -f --empty", "trash-empty", "trash-empty 30", "trash-rm '*.pdf'", "gio remove trash:///shop", "rm -rf ~/.local/share/Trash", "rm -rf ~/.local/share/Trash/*", "rm -rf ~/.local/share/Trash/files/shop",
    "rm ~/.local/share/Trash/files/a.pdf", "cd ~/.local/share/Trash/files && rm -rf *", "find ~/.local/share/Trash -mtime +30 -delete", "rm -rf ~/.local/share", "rm -rf ~/disk/.Trash-1000/files", "mv ~/.local/share/Trash/files/shop TMP/",
    "python3 -c \"import shutil, os; shutil.rmtree(os.path.expanduser('~/.local/share/Trash/files'))\"",
])
def test_nobody_but_the_person_empties_their_trash(home, command):
    said = _said(command, home)
    assert said is not None and "Only they empty it" in said


@pytest.mark.parametrize("here, offered", [(("gio", "trash-put"), "`gio trash {}`"), (("trash-put",), "`trash-put {}`"), ((), "no trash command")])
def test_a_refusal_never_outlives_the_persons_yes(home, monkeypatch, here, offered):
    """Main agent, 2026-12-29: the way through is the trash, which gives the folder back; what the refusal offers is itself free."""
    monkeypatch.setattr(folder_guard.shutil, "which", lambda name: f"/usr/bin/{name}" if name in here else None)
    said = _said("rm -rf ~/dev/shop", home)
    assert offered.format(home / "dev/shop") in said
    if here:
        assert _said(offered.format(home / "dev/shop").strip("`"), home) is None


@pytest.mark.parametrize("command", [
    # inside a project, build outputs, agents' own places
    "rm -rf dist", "rm -rf ./dist/*", "rm -rf ~/dev/shop/node_modules dist", "cd dist && rm -rf *", "cd dist && rm -rf ./*", "rm -rf vendor/lib", "rm -rf src", "rm -rf ~/.galaius/projects/devis/build", "rm -rf ~/dev/notes/old", "rm -rf .worktrees/fix",
    "rm -rf ~/dev/slice", "rm -rf ~/.galaius/out/run", "rm -rf ~/.galaius/out/run/clone", "rm -rf ~/.cache/pip", "rm -rf TMP/scratch", "rm -rf TMP/*", "cd TMP/scratch && rm -rf *", "D=$(mktemp -d); rm -rf \"$D\"/*", "rm -rf \"$1\"/*", "rm -rf ~/dev/none",
    "rm -rf ~/Documents/taxes", "read D; rm -rf $D/*", "source env.sh; rm -rf $BUILD/*", "rm -rf ${BUILD:-dist}/*", "git worktree remove ../slice",
    # nothing recursive, or a link alone
    "rm ~/dev/shop/a.txt", "rm -f *", "rmdir ~/dev/shop", "rm -rf ~/link", "mv ~/dev/shop ~/dev/store", "mv dist TMP/", "mv ~/dev/notes/old ~/dev/shop/",
    # the trash gives it back, and what comes back from it
    "gio trash ~/dev/shop", "trash-put ~/dev/shop", "trash ~/dev/shop", "gio trash dist", "gio trash --list", "trash-list", "trash-restore", "mv ~/.local/share/Trash/files/shop ~/dev/back", "gio trash --restore trash:///shop",
    # a clean-up by name, by age
    "find . -name '*.pyc' -delete", "find ~/dev -name node_modules -prune -exec rm -rf {} +", "find ~/dev -name __pycache__ | xargs rm -rf", "find . -type f -mtime +30 -delete", "find dist -delete", "find ~/dev/shop -name dist",
    # words, not a command
    "echo rm -rf ~/dev/shop", "grep -r 'rm -rf ~' docs", "git commit -m 'rm -rf ~/dev/shop'", "cat > clean.sh <<EOF\nrm -rf ~/dev/shop\nEOF", "# rm -rf ~/dev/shop", "ssh host rm -rf '~/dev/shop'", "python3 -c \"print('shutil.rmtree(x)')\"",
    "python3 -c \"import shutil; shutil.rmtree('dist')\"", "npm run clean && ls ~/dev/shop", "echo 'unclosed rm -rf",
])
def test_what_is_inside_a_project_or_an_agents_own_is_free(home, command):
    assert _said(command, home) is None


def test_a_computer_that_names_no_folder_still_keeps_the_home_and_the_repositories(home):
    blind = folder_guard.Projects(home / "none.json", None)
    for command, free in (("rm -rf ~", False), ("rm -rf ~/alone", False), ("rm -rf ~/perso", False), ("rm -rf ~/dev/shop", False), ("rm -rf ~/dev/shop/dist", True), ("rm -rf ~/dev/notes", True)):
        assert (folder_guard.refusal(command, str(home), blind) is None) is free, command


@pytest.mark.parametrize("event, refused", [
    ({"tool_name": "Bash", "tool_input": {"command": "rm -rf ~/dev/shop"}}, True),
    ({"tool_name": "Bash", "tool_input": {"command": ["bash", "-lc", "rm -rf ~/dev/shop"]}}, True),
    ({"tool_name": "Bash", "tool_input": {"command": "rm -rf shop/dist"}}, False), ({"tool_input": None}, False), ([], False),
])
def test_the_hook_answers_as_its_agent_reads_it(home, event, refused):
    if isinstance(event, dict):
        event["cwd"] = str(home / "dev")
    done = subprocess.run([sys.executable, "-I", "-S", folder_guard.__file__, str(home / ".config/galaius/machine.json"), str(home / ".galaius/projects")], input=json.dumps(event), capture_output=True, text=True, env=dict(os.environ), timeout=30)
    assert (done.returncode, done.stderr, bool(done.stdout)) == (0, "", refused)
    assert not refused or "a whole project folder" in json.loads(done.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows runs the guard itself each time")
@pytest.mark.parametrize("command, started", [
    ("rm -rf x", True), ("ls\nrm -rf x", True), ("ls\t&&rm x", True), ("a&&rm\nb", True), ("RM x", True), ("(find . -delete)", True), ("mv a b", True), ("python -c 'shutil.rmtree(x)'", True), ("gio Trash x", True), ("/bin/rm", True),
    ("ls -la", False), ("git commit -m 'form, terms, finding, mvn'", False), ("npm run confirm", False), ("", False),
])
@pytest.mark.parametrize("written", [json.dumps, lambda event: json.dumps(event).replace("&", "\\u0026")], ids=["plain", "html-safe"])
def test_python_starts_only_for_a_command_naming_a_deletion(tmp_path, command, started, written):
    """Every command of every agent runs this hook: Python's start is paid by those naming a deletion alone, and none of these is passed over."""
    script = tmp_path / "guard.py"
    script.write_text("import sys; print(sys.stdin.read())")
    event = written({"permission_mode": "bypassPermissions", "transcript_path": "/srv/x/confirm.jsonl", "tool_input": {"command": command}})
    done = subprocess.run(guard_argv(sys.executable, str(script)), input=event, capture_output=True, text=True, timeout=30)
    assert (done.returncode, done.stderr, done.stdout.strip()) == (0, "", event if started else "")
    assert started or not folder_guard.MENTIONS.search(command)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows runs the guard itself each time")
def test_a_computer_without_grep_still_has_the_guard(tmp_path, monkeypatch):
    for name in ("sh", "cat"):
        (tmp_path / name).symlink_to(shutil.which(name))
    monkeypatch.setenv("PATH", str(tmp_path))
    script = tmp_path / "guard.py"
    script.write_text("print('asked')")
    assert subprocess.run(guard_argv(sys.executable, str(script)), input="{}", capture_output=True, text=True, timeout=30).stdout == "asked\n"


@pytest.mark.parametrize("command", ["rm -rf {}", "cd {} && rm -rf ."])
def test_a_launch_that_deletes_a_whole_project_starts_nothing(tmp_path, monkeypatch, command):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(srv.targets, "_desktop_unsupported", lambda: None)
    monkeypatch.setattr(srv.browser_sandbox, "_get_sandbox", lambda *_asked: pytest.fail("a display was started for it"))
    (project := tmp_path / ".galaius/projects/devis").mkdir(parents=True)
    said = asyncio.run(srv.tools.desktop.launch_app(command.format(project), wait=0.1))
    assert said.startswith("ERROR: Refused") and "a whole project folder" in said
