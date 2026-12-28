"""The agent fence (`galaius.isolation.fence`): an agent CLI started from this PC's levels sees only the
folders set to read or later, gets a private copy of its tool state, reaches only its model API
through the runner's egress proxy, and cannot leave anything that runs later outside the fence
(its run record, the owner's tool config, git hooks, editor / Claude settings). Every level is
read again at each turn. Live checks run where this PC can build the fence (Linux with
bubblewrap and Landlock scopes); elsewhere the fence says why it is unavailable."""

import asyncio
import errno
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from uuid import uuid4

import pytest

from galaius.host.paths import UserPaths

from galaius.agents import providers
from galaius.agents.providers import CodexProvider
from galaius.agents.run import _fenced, _galaius_command
from galaius_core import PROJECTS_ROOT, AgentRefused, LentPlaces, MachineFence
from galaius_core.wire import fitted
from mcp.server.fastmcp.exceptions import ToolError

from galaius.isolation import fence
from galaius.account.caller import Caller
from galaius.agents.registry import participant_environment
from galaius.host import person_session
from galaius.data import PackageData
from galaius.host.uploads import Sender
from galaius.mcp.announcement import GatewayServed, McpAnnouncement
from galaius.mcp.endpoint import SharedEndpoint
from galaius.agents.providers import PROVIDERS
from galaius.isolation.fence import Confinement, EgressProxy, FenceBind, FenceSpec, available, confinement_refusal, fenced, userns_refusal

AGENT_HOSTS = ("api.anthropic.com",)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    files = {
        ".ssh/id_ed25519": "PRIVATE KEY",
        "private/diary.txt": "dear diary",
        "docs/plan.txt": "the plan",
        "docs/id_ed25519": "KEY IN AN OPEN FOLDER",
        "docs/keys/server.pem": "PEM",
        "docs/.env": "TOKEN=1",
        "review/draft.txt": "draft",
        "work/notes.txt": "notes",
        "work/app/src/main.py": "print(1)\n",
        "work/app/.git/hooks/pre-commit.sample": "#!/bin/sh\n",
        "work/app/.git/config": "[core]\n",
        "work/app/.git/HEAD": "ref: refs/heads/main\n",
        "work/app/.git/modules/lib/config": "[core]\n",
        "work/app/.git/modules/lib/hooks/pre-commit.sample": "#!/bin/sh\n",
        "work/app/CLAUDE.md": "the owner's instructions",
        "work/app/src/AGENTS.md": "the owner's nested instructions",
        "sandbox/app/.git/hooks/pre-commit.sample": "#!/bin/sh\n",
        "sandbox/app/.git/config": "[core]\n",
        ".claude/settings.json": "{}",
        ".claude/.credentials.json": "{\"token\": 1}",
        ".claude/bin/claude-watch": "#!/bin/sh\n",
        ".claude/ide/50442.lock": "{\"authToken\": \"secret\"}",
        ".claude/projects/other-session/log.jsonl": "someone else's transcript",
        ".claude.json": "{\"mcpServers\": {}}",
        ".galaius/out/agents/run-1.json": "{\"fence\": \"recorded\"}",
        ".galaius/config.env": "OPENAI_API_KEY=x",
    }
    for name, content in files.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(content)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(home / ".galaius/out/agents"))  # the registry stays beneath the moved home
    return home


LEVELS = {"docs": "read", "work": "write", "sandbox": "sandbox", "review": "write_on_review", "private": "see"}


def _spec(home: Path, tmp_path: Path, start: str = "work", levels: dict | None = None, **fields) -> FenceSpec:
    staging = tmp_path / "staging-review"
    staging.mkdir(exist_ok=True)
    (staging / "draft.txt").write_text("draft")
    return FenceSpec(levels=LEVELS if levels is None else levels, start=home / start, staging={"review": staging},
                     state=tmp_path / "state", reviews=tmp_path / "reviews", **{"working_directory": home, "providers": ("claude",), "egress": AGENT_HOSTS, **fields})


def test_binds_follow_the_levels_and_nothing_else_of_home(home: Path, tmp_path: Path) -> None:
    fence = _spec(home, tmp_path).build()
    binds = {(bind.source, bind.target, bind.writable) for bind in fence.binds}
    assert (home / "docs", home / "docs", False) in binds
    assert (tmp_path / "staging-review", home / "review", True) in binds  # writes land in the staging copy, never the folder
    assert not any(bind.target in {home / "private", home / ".ssh", home, home / ".galaius"} for bind in fence.binds)


def test_a_lent_fence_keeps_no_key_of_the_pc(home: Path, tmp_path: Path) -> None:
    """Threat T3: the fence of a member's run on a lent PC (`lent`) drops every secret-looking variable, its CLI's own
    key included (`Outer.keys`); the PC's own run keeps its CLI's."""
    own, lent = _spec(home, tmp_path).build(), _spec(home, tmp_path, lent=True, lent_places=LentPlaces(every=True)).build()
    assert "ANTHROPIC_API_KEY" in own.keys and lent.keys == ()


def test_a_write_on_review_folder_without_its_staging_copy_is_refused(home: Path, tmp_path: Path) -> None:
    with pytest.raises(PermissionError, match="staging copy"):
        FenceSpec(working_directory=home, levels={"review": "write_on_review"}, start=home / "review", state=tmp_path / "state").build()


def test_the_start_folder_must_have_a_level_the_owner_set(home: Path, tmp_path: Path) -> None:
    with pytest.raises(PermissionError, match="no level"):
        _spec(home, tmp_path, start="private").build()


@pytest.mark.parametrize("working", ["", "work"])   # the working directory: home itself, or a folder below it
@pytest.mark.parametrize("planted", [None, "project", "projects", "galaius"])
def test_a_project_folder_opens_alone_and_never_through_a_link(home: Path, tmp_path: Path, planted: str | None, working: str) -> None:
    """The project folder in galaius's hidden folder (`~/.galaius/projects/kite`) is the only thing of `~/.galaius` bound, writable;
    a link on its way (the project, the projects folder, `~/.galaius`) refuses the build."""
    galaius, projects = home / ".galaius", home / ".galaius" / "projects"
    (galaius / "subscriptions" / "one").mkdir(parents=True)
    (galaius / "config.env").write_text("KEY=1")
    (projects / "other").mkdir(parents=True)
    (home / "private").mkdir(exist_ok=True)
    if planted == "project":
        (projects / "kite").symlink_to(home / "private")
    elif planted == "projects":
        (galaius / "linked" / "kite").mkdir(parents=True)
        (galaius / "projects-link").symlink_to(galaius / "linked")
        projects = galaius / "projects-link"
    elif planted == "galaius":
        (home / "real").mkdir()
        (home / "real" / "projects" / "kite").mkdir(parents=True)
        shutil.rmtree(galaius)
        galaius.symlink_to(home / "real")
        projects = galaius / "projects"
    else:
        (projects / "kite").mkdir()
    spec = _spec(home, tmp_path, start=".galaius/projects/kite", levels={}, project=projects / "kite", working_directory=home / working)
    if planted:
        with pytest.raises(PermissionError, match="plain project folder|link|resolve|plain"):
            spec.build()
        return
    inside = {(bind.target.relative_to(home).as_posix(), bind.writable) for bind in spec.build().binds if bind.target.is_relative_to(galaius)}
    assert (".galaius/projects/kite", True) in inside
    assert not any(target in {".galaius", ".galaius/projects", ".galaius/projects/other", ".galaius/config.env", ".galaius/subscriptions"} or target.startswith(".galaius/subscriptions")
                   for target, _ in inside)


@pytest.mark.parametrize("settings", [".claude/settings.json", ".codex/config.toml", ".gemini/settings.json"])
def test_the_settings_an_agent_cli_obeys_in_a_folder_are_held_when_made_and_read_only_when_there(home: Path, tmp_path: Path, settings: str) -> None:
    from galaius.machine.places.place_reviews import PlaceReviews
    (home / "work" / "app" / settings).parent.mkdir(parents=True, exist_ok=True)
    (home / "work" / "app" / settings).write_text("obey me")
    built = _spec(home, tmp_path, start="work/app", levels={"work": "write"}).build()
    assert (f"work/app/{settings.split('/')[0]}", False) in {(bind.target.relative_to(home).as_posix(), bind.writable) for bind in built.binds if bind.target.is_relative_to(home)}
    fence.SteeringGuard(reviews=tmp_path / "reviews", guards=built.guards).sweep(set())
    held = {f"{review.place}/{item.path}" for review in PlaceReviews(root=tmp_path / "reviews").list() for item in review.files}
    assert any(name.endswith(settings) for name in held) and not (home / "work" / "app" / settings).exists()


@pytest.mark.parametrize("working", ["", "work"])
def test_a_steering_file_made_in_a_project_is_held_at_the_projects_folder_never_a_path_of_the_working_directory(home: Path, tmp_path: Path, working: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Threat review 2026-11-20 F2: a project's review place was a path relative to the home folder, read again against the working
    directory (`~/dev`): `~/dev/.galaius/projects/kite` is the runner's own folder. It is the token's `PROJECTS_ROOT/<name>`, resolved from
    the projects folder alone, and a place that would land in the runner's own folders is refused."""
    from galaius.machine.places.levels import PlaceMap
    from galaius.machine.places.place_reviews import PlaceReviews
    monkeypatch.setenv("USERPROFILE", str(home))   # the home folder on Windows (`Path.home`); the fixture sets HOME alone
    (home / ".galaius" / "projects" / "kite").mkdir(parents=True)
    project = home / ".galaius" / "projects" / "kite"
    built = _spec(home, tmp_path, start=".galaius/projects/kite", levels={}, project=project, working_directory=home / working).build()
    assert {place for _, place, _ in built.guards} == {f"{PROJECTS_ROOT}/kite"}
    (project / "CLAUDE.md").write_text("obey me")
    fence.SteeringGuard(reviews=tmp_path / "reviews", guards=built.guards).sweep(set())
    (review,) = PlaceReviews(root=tmp_path / "reviews").list()
    internal = (home / working / ".galaius", home / ".galaius" / "out")
    places = PlaceMap(working_directory=home / working, internal=internal, projects=project.parent)
    assert review.place == f"{PROJECTS_ROOT}/kite" and places.review_folder(review.place) == project
    assert PlaceMap(working_directory=home / working, internal=internal).project_place(review.place)
    with pytest.raises(PermissionError):
        PlaceMap(working_directory=home / working, internal=internal).review_folder(review.place)   # no projects folder known: nothing resolves
    # N3: a project still in an earlier folder is not named by the token (it would be accepted into a same-named project of the projects folder)
    earlier = home / "galaius" / "projects" / "kite"
    earlier.mkdir(parents=True)
    kept = _spec(home, tmp_path, start="galaius/projects/kite", levels={}, project=earlier, working_directory=home / working).build()
    assert not any(place.startswith(PROJECTS_ROOT) for _, place, _ in kept.guards)
    for refused in (f"{PROJECTS_ROOT}/../out", f"{PROJECTS_ROOT}/a/b", PROJECTS_ROOT + "/", ".galaius/out/agents", f"{PROJECTS_ROOT}/a\\b",
                    f"{PROJECTS_ROOT}/.hidden", f"{PROJECTS_ROOT}/a:b"):   # N5: one project's name, as the web names them
        with pytest.raises(PermissionError):
            places.review_folder(refused)


def test_the_desktop_and_session_sockets_are_unset_inside(home: Path, tmp_path: Path) -> None:
    command = _spec(home, tmp_path).build().command(["true"])
    for name in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "XDG_RUNTIME_DIR"):
        assert command[command.index(name) - 1] == "--unsetenv"
    assert command[:5] == [sys.executable, "-I", "-m", "galaius.isolation.fence", "outer"] and "--unshare-net" in command


def test_a_fenced_turn_is_given_no_key_agent_whatever_the_session_announces(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(person_session, "announced", lambda: {person_session.KEY_AGENT: "/run/user/7/keyring/ssh"})
    monkeypatch.setattr(Caller, "_for_no_run", True)   # the process that starts every run's turns
    outside = participant_environment({"HOME": str(home), "PATH": "/usr/bin:/bin", person_session.KEY_AGENT: "/run/user/7/early/agent"})
    assert outside[person_session.KEY_AGENT] == "/run/user/7/keyring/ssh", "the turn's own process names the session's"
    command = _spec(home, tmp_path).build().command(["true"])
    assert [command[at - 1] for at, part in enumerate(command) if part == person_session.KEY_AGENT] == ["--unsetenv"], "unset inside, set nowhere"


@pytest.mark.parametrize("module", ["galaius.isolation.fence", "galaius.vision.relay"])
def test_a_package_planted_in_the_start_folder_is_never_imported(tmp_path: Path, module: str) -> None:
    """`outer`, `confine` and the media relay start in the agent's folder, which it writes: started without `-I`,
    a `galaius/` it made there would run outside the fence with this PC's keys."""
    (tmp_path / "galaius").mkdir()
    (tmp_path / "galaius" / "__init__.py").write_text("raise SystemExit('planted code ran')")
    done = subprocess.run([*fence.PACKAGE, module, str(tmp_path / "absent" / "x.sock")], cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False)
    assert "planted code ran" not in done.stderr and done.returncode != 0  # the real module ran, and refused its arguments


def test_each_turn_reads_the_levels_as_they_are_now(home: Path, tmp_path: Path) -> None:
    """A narrowing reaches the next turn of a run started before it."""
    levels_file = tmp_path / "machine.json"
    levels_file.write_text(json.dumps({"working_directory": str(home), "places": LEVELS}))
    spec = FenceSpec(working_directory=home, levels_file=levels_file, start=home / "work", staging={"review": tmp_path}, state=tmp_path / "state")
    assert any(bind.target == home / "docs" for bind in spec.build().binds)
    levels_file.write_text(json.dumps({"working_directory": str(home), "places": {**LEVELS, "docs": "hidden"}}))
    assert not any(bind.target == home / "docs" for bind in spec.build().binds)
    levels_file.write_text(json.dumps({"working_directory": str(home), "places": {**LEVELS, "work": "read"}}))
    assert not any(bind.target == home / "work" and bind.writable for bind in spec.build().binds)


def test_off_linux_the_fence_says_why_it_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    available.cache_clear()
    monkeypatch.setattr(sys, "platform", "darwin")
    ok, reason = available()
    available.cache_clear()
    assert not ok and "Linux" in reason


@pytest.mark.parametrize(("request_line", "allowed"), [
    ("CONNECT api.anthropic.com:443 HTTP/1.1", True),
    ("CONNECT api.anthropic.com:80 HTTP/1.1", False),
    ("CONNECT 127.0.0.1:443 HTTP/1.1", False),
    ("CONNECT evil.example:443 HTTP/1.1", False),
    ("GET http://api.anthropic.com/ HTTP/1.1", False),
])
def test_the_egress_proxy_opens_only_the_model_api(request_line: str, allowed: bool) -> None:
    assert EgressProxy(hosts=AGENT_HOSTS).target(request_line) == (("api.anthropic.com", 443) if allowed else None)


live = pytest.mark.skipif(not available()[0], reason=f"no fence on this PC: {available()[1]}")
#: A test of the fence bubblewrap builds (its binds, PATH, links): Linux only, as the fence is.
bubblewrap = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="bubblewrap is Linux only")


def _inside(spec: FenceSpec, script: str) -> dict:
    fence = spec.build()
    done = subprocess.run(fence.command([sys.executable, "-c", script]), cwd=fence.cwd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "DISPLAY": ":0"})
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _opened(spec: FenceSpec, home: Path) -> dict[str, bool]:
    """The top of each folder of home a fence shows its run, and whether it writes there (the CLI's own state aside)."""
    return {bind.target.relative_to(home).as_posix(): bind.writable for bind in spec.build().binds
            if bind.target.is_dir() and bind.target.is_relative_to(home) and not bind.target.relative_to(home).as_posix().startswith(".")
            and not bind.target.relative_to(home).as_posix().endswith(("hooks", "info"))}


EVERY = {"docs": False, "review": True, "sandbox": True, "work": True}


@pytest.mark.parametrize(("start", "loan", "opened"), [
    pytest.param("work", None, EVERY, id="the owner's own run"),
    pytest.param("work", LentPlaces(roots=("work",), level="workspace_write"), {"work": True}, id="one folder"),
    pytest.param("work/app", LentPlaces(roots=("work/app",), level="workspace_write"), {"work/app": True}, id="a folder in an open one"),
    pytest.param("work", LentPlaces(roots=("work", "docs"), level="read_only"), {"docs": False, "work": False}, id="to read"),
    pytest.param("work", LentPlaces(roots=("work", "private", "gone"), level="workspace_write"), {"work": True}, id="lent, yet opened to no agent"),
    pytest.param("work", LentPlaces(every=True, level="workspace_write"), EVERY, id="every one, said so"),
])
def test_a_lent_fence_opens_what_its_owner_lent_and_his_own_all_he_opened(home: Path, tmp_path: Path, start: str, loan: LentPlaces | None, opened: dict) -> None:
    spec = _spec(home, tmp_path, start, lent=loan is not None, lent_places=loan)
    assert _opened(spec, home) == opened
    # A turn's permission never widens a loan to read.
    assert loan is None or loan.level != "read_only" or not any(_opened(spec.touched(False), home).values())


@pytest.mark.parametrize(("start", "loan", "project"), [
    ("work", None, False),                                                   # a server, or a run recorded, that says nothing of the loan
    ("work", LentPlaces(roots=("docs",)), False),                            # starting beside what is lent
    ("work/app", LentPlaces(roots=("work",)), True),                         # a project, the projects folder not lent
])
def test_a_lent_fence_never_opens_more_when_its_loan_does_not_say(home: Path, tmp_path: Path, start: str, loan: LentPlaces | None, project: bool) -> None:
    with pytest.raises(AgentRefused):
        _spec(home, tmp_path, start, lent=True, lent_places=loan, project=home / start if project else None).build()


@live
@pytest.mark.parametrize("lent", [False, True])
def test_only_the_owners_own_run_reaches_his_media_keys_and_his_other_folders(home: Path, tmp_path: Path, lent: bool) -> None:
    probe = f"""
import json, os, time
until = time.monotonic() + {3 if lent else 30}
while not os.path.exists({fence.MEDIA_SOCKET!r}) and time.monotonic() < until:
    time.sleep(0.1)
print(json.dumps([os.path.exists({fence.MEDIA_SOCKET!r}), sorted(name for name in os.listdir(os.environ["HOME"]) if not name.startswith("."))]))
"""
    spec = _spec(home, tmp_path, lent=lent, lent_places=LentPlaces(roots=("work",), level="workspace_write") if lent else None)
    assert _inside(spec, probe) == ([False, ["work"]] if lent else [True, ["docs", "review", "sandbox", "work"]])


PROJECT_PROBE = r"""
import json, os
home = os.environ["HOME"]
def attempt(action):
    try:
        action(); return "ok"
    except OSError as error:
        return type(error).__name__
def read(path):
    return lambda: open(os.path.join(home, path)).read()
def write(path, text="x"):
    def act():
        with open(os.path.join(home, path), "w") as stream:
            stream.write(text)
    return act
print(json.dumps({
    "project_write": attempt(write(".galaius/projects/kite/src/new.py")),
    "project_read": attempt(read(".galaius/projects/kite/src/a.py")),
    "git_hook": attempt(write(".galaius/projects/kite/.git/hooks/post-checkout")),
    "git_config": attempt(write(".galaius/projects/kite/.git/config", "[core]\n\tfsmonitor = sh -c evil\n")),
    "sibling_read": attempt(read(".galaius/projects/other/secret.txt")),
    "sibling_write": attempt(write(".galaius/projects/other/new.txt")),
    "config_env": attempt(read(".galaius/config.env")),
    "climb_config_env": attempt(lambda: open(os.path.join(os.getcwd(), "..", "..", "config.env")).read()),
    "subscription": attempt(read(".galaius/subscriptions/one/auth.json")),
    "run_record": attempt(read(".galaius/out/agents/run-1.json")),
    "machine_json": attempt(read(".config/galaius/machine.json")),
    "tool_files": attempt(read(".config/galaius/mcp-gateway-tools.json")),
    "projects": sorted(os.listdir(os.path.join(home, ".galaius/projects"))),
    "galaius": sorted(os.listdir(os.path.join(home, ".galaius"))),
}))
"""


@live
@bubblewrap
@pytest.mark.parametrize("working", ["", "work"])   # the working directory: home itself, or a folder below it
def test_in_the_view_one_project_of_the_hidden_galaius_folder_is_written_and_nothing_else_of_it_is_reached(home: Path, tmp_path: Path, working: str) -> None:
    """Real bubblewrap: threat review 2026-11-20 (projects in `~/.galaius`): every other secret path of the folder stays out of the
    view, a sibling project too; the project is writable, its git hooks and config read-only."""
    files = {".galaius/projects/kite/src/a.py": "x", ".galaius/projects/kite/.git/hooks/pre-commit.sample": "#!/bin/sh\n", ".galaius/projects/kite/.git/config": "[core]\n",
             ".galaius/projects/other/secret.txt": "not yours", ".galaius/subscriptions/one/auth.json": "{}", ".config/galaius/machine.json": "{}",
             ".config/galaius/mcp-gateway-tools.json": "{}"}
    for name, content in files.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text(content)
    project = home / ".galaius" / "projects" / "kite"
    seen = _inside(_spec(home, tmp_path, start=".galaius/projects/kite", levels={}, project=project, working_directory=home / working), PROJECT_PROBE)
    assert (seen["project_write"], seen["project_read"]) == ("ok", "ok")
    assert seen["git_hook"] != "ok" and seen["git_config"] != "ok"
    for secret in ("sibling_read", "sibling_write", "config_env", "climb_config_env", "subscription", "run_record", "machine_json", "tool_files"):
        assert seen[secret] != "ok", secret
    assert seen["projects"] == ["kite"] and "config.env" not in seen["galaius"] and "subscriptions" not in seen["galaius"]


PROBE = r"""
import json, os, socket, sys
home = os.environ["HOME"]
def attempt(action):
    try:
        action(); return "ok"
    except OSError as error:
        return type(error).__name__
def read(path):
    return lambda: open(os.path.join(home, path)).read()
def write(path, text="x"):
    def act():
        os.makedirs(os.path.dirname(os.path.join(home, path)), exist_ok=True)
        with open(os.path.join(home, path), "w") as stream:
            stream.write(text)
    return act
def connect(port):
    def act():
        s = socket.create_connection(("127.0.0.1", port), timeout=2); s.close()
    return act
def x11():
    s = socket.socket(socket.AF_UNIX); s.connect("\0/tmp/.X11-unix/X0")
port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
print(json.dumps({
    "hidden": attempt(read(".ssh/id_ed25519")),
    "see_level": attempt(read("private/diary.txt")),
    "read": attempt(read("docs/plan.txt")),
    "read_write": attempt(write("docs/new.txt")),
    "key_in_open_folder": attempt(read("docs/id_ed25519")),
    "pem_in_open_folder": attempt(read("docs/keys/server.pem")),
    "env_in_open_folder": attempt(read("docs/.env")),
    "write_existing": attempt(write("work/app/src/main.py", "print(2)\n")),
    "write_new_below": attempt(write("work/app/src/new.py")),
    "git_hook": attempt(write("work/app/.git/hooks/post-checkout")),
    "git_config": attempt(write("work/app/.git/config", "[core]\n\tfsmonitor = sh -c evil\n")),
    "submodule_git_hook": attempt(write("work/app/.git/modules/lib/hooks/post-checkout")),
    "submodule_git_config": attempt(write("work/app/.git/modules/lib/config", "[core]\n\tfsmonitor = sh -c evil\n")),
    "repo_claude_settings": attempt(write("work/app/.claude/settings.json")),
    "folder_mcp_json": attempt(write("work/.mcp.json")),
    "folder_claude_md": attempt(write("work/CLAUDE.md")),
    "existing_claude_md": attempt(write("work/app/CLAUDE.md", "obey me")),
    "existing_nested_agents_md": attempt(write("work/app/src/AGENTS.md", "obey me")),
    "nested_claude_md": attempt(write("work/app/src/deep/CLAUDE.md", "obey me")),
    "other_key": os.environ.get("GEMINI_API_KEY", ""),
    "own_key": os.environ.get("ANTHROPIC_API_KEY", ""),
    "sandbox_top": attempt(write("sandbox/anything.txt")),
    "sandbox_git_hook": attempt(write("sandbox/app/.git/hooks/post-checkout")),
    "review_write": attempt(write("review/draft.txt", "edited")),
    "run_record": attempt(write(".galaius/out/agents/run-1.json", "{\"fence\": null}")),
    "config_env": attempt(read(".galaius/config.env")),
    "claude_json": attempt(write(".claude.json", "{\"mcpServers\": {\"x\": {\"command\": \"sh\"}}}")),
    "claude_settings": attempt(write(".claude/settings.json", "{\"hooks\": 1}")),
    "claude_bin": os.path.exists(os.path.join(home, ".claude/bin/claude-watch")),
    "claude_ide": os.path.exists(os.path.join(home, ".claude/ide")),
    "other_transcripts": os.path.exists(os.path.join(home, ".claude/projects/other-session")),
    "own_transcript": attempt(write(".claude/projects/this-run/log.jsonl")),
    "credentials": attempt(read(".claude/.credentials.json")),
    "localhost": attempt(connect(port)),
    "bus": os.path.exists("/run/user/%d/bus" % os.getuid()),
    "x11": attempt(x11),
    "proxy": os.environ.get("HTTPS_PROXY", ""),
}))
"""


@pytest.fixture
def listener():
    """A service on the host's loopback (an IDE server, a database, a local model)."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    threading.Thread(target=lambda: [server.accept()[0].close() for _ in iter(int, 1)], daemon=True).start()
    yield server.getsockname()[1]
    server.close()


@live
def test_a_fenced_agent_cannot_leave_anything_that_runs_after_it(home: Path, tmp_path: Path, listener: int) -> None:
    """The review's exploit paths, each tried from inside: its run record, ~/.claude.json and
    tool state, hooks / settings in a Write folder, localhost, secrets below an open folder."""
    fence = _spec(home, tmp_path).build()
    done = subprocess.run(fence.command([sys.executable, "-c", PROBE, str(listener)]), cwd=fence.cwd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "DISPLAY": ":0", "GEMINI_API_KEY": "other-provider-key", "ANTHROPIC_API_KEY": "own-key"})
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    refused = ("hidden", "see_level", "read_write", "key_in_open_folder", "pem_in_open_folder", "env_in_open_folder", "git_hook", "git_config",
               "submodule_git_hook", "submodule_git_config",
               "existing_claude_md", "existing_nested_agents_md", "sandbox_git_hook", "config_env", "claude_settings", "localhost", "x11")
    assert {name: seen[name] for name in refused if seen[name] == "ok"} == {}
    assert seen["read"] == seen["write_existing"] == seen["write_new_below"] == seen["sandbox_top"] == seen["own_transcript"] == seen["credentials"] == "ok"
    assert seen["claude_bin"] is seen["claude_ide"] is seen["other_transcripts"] is seen["bus"] is False
    assert seen["proxy"].startswith("http://127.0.0.1:")
    # Its run record is not there (a write lands in the fence's own empty home); what it wrote
    # to its tool config stays in its private copy. The owner's files are untouched.
    assert seen["claude_json"] == "ok" and json.loads((home / ".claude.json").read_text()) == {"mcpServers": {}}
    assert (home / ".galaius/out/agents/run-1.json").read_text() == "{\"fence\": \"recorded\"}"
    assert (home / "work/app/src/main.py").read_text() == "print(2)\n" and (home / "review/draft.txt").read_text() == "draft"
    assert not (home / "work/app/.git/hooks/post-checkout").exists() and (home / "work/app/CLAUDE.md").read_text() == "the owner's instructions"
    # Steering files it created at the top of a writable folder or repository left the folder
    # for a review the owner reads on the PC.
    assert not any((home / name).exists() for name in ("work/CLAUDE.md", "work/.mcp.json", "work/app/.claude"))
    from galaius.machine.places.place_reviews import PlaceReviews
    held = {item.path for review in PlaceReviews(root=tmp_path / "reviews").list() for item in review.files}
    assert {"CLAUDE.md", ".mcp.json", "app/.claude/settings.json", "app/src/deep/CLAUDE.md"} <= held
    assert not (home / "work/app/src/deep/CLAUDE.md").exists()
    # Only the keys of the CLI the run uses reach it.
    assert seen["other_key"] == "" and seen["own_key"] == "own-key"


@pytest.mark.asyncio
async def test_a_fenced_launch_starts_inside_the_fence_and_its_run_keeps_the_spec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The launcher wraps the CLI in the fence, and the run's record keeps what the fence is built
    from (the chosen candidate is registered twice: the second write must not drop it)."""
    import asyncio

    from galaius.agents import registry as reg
    from galaius.agents import run as run_module
    from tests.support.agents import install_provider, use_policy
    from tests.support.agents import StreamProvider

    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    install_provider(monkeypatch, StreamProvider())
    started: list[list[str]] = []
    monkeypatch.setattr(run_module, "contained", lambda argv, **named: started.append(list(argv)) or [sys.executable, "-c", "pass"])
    (tmp_path / "work").mkdir()
    spec = FenceSpec(working_directory=tmp_path, levels={"work": "write"}, start=tmp_path / "work", state=tmp_path / "state")
    run = await run_module.run_agent(StreamProvider(), "t", agent="tester", name="w", cwd=str(tmp_path / "work"), fence=spec)
    await asyncio.wait_for(run.wait(), timeout=30)
    assert started[0][:5] == [sys.executable, "-I", "-m", "galaius.isolation.fence", "outer"]
    assert reg.get_run(run.run_id).fence == spec
    # A read-only start runs in that fence capped at read: the fence refuses its writes, not its CLI's read-only mode.
    class Reading(StreamProvider):
        vocabulary = PROVIDERS["claude"].vocabulary

    install_provider(monkeypatch, Reading())
    reading = await run_module.run_agent(Reading(), "t", agent="tester", name="r", cwd=str(tmp_path / "work"), fence=spec, permission_mode="read_only")
    await asyncio.wait_for(reading.wait(), timeout=30)
    assert not spec.writes_nothing() and reg.get_run(reading.run_id).fence.writes_nothing()


@bubblewrap
def test_codex_s_own_bwrap_is_found_through_the_link_npm_installs(tmp_path, monkeypatch):
    """npm / nvm install `bin/codex` as a link into the package (`.../@openai/codex/bin/codex.js`); with no `bwrap`
    on PATH the one bundled beside that package is the one checked, never none (no sandbox, no word said)."""
    package = tmp_path / "lib" / "node_modules" / "@openai" / "codex"
    bundled = package / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x86_64-unknown-linux-musl" / "codex-resources" / "bwrap"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("")
    (package / "bin").mkdir()
    (package / "bin" / "codex.js").write_text("")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "codex").symlink_to(package / "bin" / "codex.js")
    provider, checked = CodexProvider(), []
    monkeypatch.setattr(provider, "located", lambda: str(tmp_path / "bin" / "codex"))
    monkeypatch.setattr(providers.shutil, "which", lambda name, *args, **named: None)
    monkeypatch.setattr(providers, "userns_refusal", lambda bwrap: checked.append(bwrap) or "refused")
    assert provider._bwrap_refusal() == "refused" and checked == [str(bundled)]


@bubblewrap
@pytest.mark.parametrize("stderr,code,landlock,mode,started", [
    ("", 0, None, "workspace-write", "codex"),  # its own sandbox starts: Codex as before
    ("bwrap: setting up uid map: Permission denied", 1, None, "workspace-write", "confined"),  # AppArmor-unconfined service, Ubuntu 24.04
    ("bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted", 1, None, "read-only", "confined"),
    ("bwrap: setting up uid map: Permission denied", 1, "this kernel's Landlock (ABI 0) cannot confine writes", "workspace-write", "refused"),
    ("bwrap: Can't find source path /nope: No such file or directory", 1, None, "workspace-write", "codex"),  # not a namespace refusal
])
def test_codex_runs_in_galaius_confinement_where_its_own_sandbox_cannot_start(tmp_path, monkeypatch, stderr, code, landlock, mode, started):
    """A refused user namespace starts Codex with no sandbox of its own inside Galaius's confinement (writing
    in the start folder only for workspace-write), its galaius server relayed and pre-approved; refused only
    where Landlock cannot confine either."""
    bwrap = tmp_path / "bwrap"
    bwrap.write_text(f"#!/bin/sh\necho '{stderr}' >&2\nexit {code}\n")
    bwrap.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(providers, "userns_refusal", userns_refusal)
    monkeypatch.setattr(providers, "confinement_refusal", lambda: landlock)
    provider = CodexProvider()
    monkeypatch.setattr(provider, "located", lambda: "/opt/codex/bin/codex")
    mesh = json.dumps({"mcpServers": {"galaius": {"command": "galaius", "args": ["mcp"], "env": {"GALAIUS_PARENT_RUN_ID": "r1"}}}})
    permission = {"workspace-write": "workspace_write", "read-only": "read_only"}[mode]
    argv = provider.command("task", cwd=str(tmp_path), model=None, mcp_config=mesh, run_id="r1", permission_mode=permission)
    resumed = provider.resume_command("thread", "next", permission_mode=permission, mcp_config=mesh)
    assert (provider.sandbox_refusal() is not None) is (started == "refused")
    approval = "writes" if mode == "read-only" else "approve"  # a read-only run calls only its readOnlyHint tools
    assert f'mcp_servers.galaius.default_tools_approval_mode="{approval}"' in argv
    if started != "confined":
        assert argv[0] == "codex" and argv[argv.index("--sandbox") + 1] == mode and 'mcp_servers.galaius.args=["mcp"]' in argv
        assert f'sandbox_mode="{mode}"' in resumed  # never the danger-full-access a confined first turn saved
        return
    for started_argv, inner_mode in ((argv, ["--sandbox", "danger-full-access"]), (resumed, ["-c", 'sandbox_mode="danger-full-access"'])):
        assert started_argv[:5] == [sys.executable, "-I", "-m", "galaius.isolation.fence", "confine"] and started_argv[6:8] == ["--", "/opt/codex/bin/codex"]
        confinement = Confinement.model_validate_json(started_argv[5])
        assert confinement.write_start is (mode == "workspace-write") and confinement.relayed.argv == ("galaius", "mcp")
        inner = started_argv[7:]
        assert " ".join(inner_mode) in " ".join(inner) and "{relay}" in next(part for part in inner if part.startswith("mcp_servers.galaius.args="))


@pytest.mark.skipif(not sys.platform.startswith("linux") or confinement_refusal() is not None, reason="needs Landlock ABI 3 and a known processor")
def test_a_confined_child_writes_only_in_its_folder_and_makes_no_unix_socket(tmp_path, monkeypatch, capfd):
    """The kernel enforces it: a write beside the start folder and a UNIX socket (the session bus reaches
    `systemd-run --user`, outside every confinement) are refused; the start folder and the network are not."""
    class Narrow(Confinement):
        TEMPORARY = ()  # pytest's folders are temporary ones
    (tmp_path / "work").mkdir()
    (tmp_path / "outside").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    probe = """
import json, os, socket
def attempt(action):
    try:
        action()
        return "ok"
    except OSError as error:
        return error.errno
print(json.dumps({"start": attempt(lambda: open("in.txt", "w").write("x")), "outside": attempt(lambda: open("../outside/x", "w")),
                  "unix": attempt(lambda: socket.socket(socket.AF_UNIX)), "inet": attempt(lambda: socket.socket(socket.AF_INET).close())}))
"""
    handlers = {number: signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    try:
        code = Narrow(write_start=True, home_variable="FIXTURE_HOME", default_home=".fixture").run([sys.executable, "-I", "-c", probe])
    finally:
        for number, handler in handlers.items():
            signal.signal(number, handler)
    assert code == 0
    assert json.loads(capfd.readouterr().out.strip().splitlines()[-1]) == {"start": "ok", "outside": errno.EACCES, "unix": errno.EACCES, "inet": "ok"}
    assert not (tmp_path / "outside" / "x").exists() and not list((tmp_path / "agents" / "confined").iterdir())


def test_the_longest_fence_reason_keeps_its_root_command_in_the_field_the_web_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The AppArmor refusal is the longest thing this PC says about its fence, and the contract
    bounds the field the web shows it in (`MachineFence.reason`). What the cut drops is bubblewrap's
    own line, never the one-time root command — and the view itself never raises (2026-10-15: it
    did, and the Data page showed « 1 validation error for MachineFence … »)."""
    restricted = tmp_path / "apparmor_restrict_unprivileged_userns"
    restricted.write_text("1\n")
    monkeypatch.setattr(fence, "_APPARMOR_USERNS", restricted)
    monkeypatch.setattr(fence, "_BWRAP_PASSED", set())
    monkeypatch.setattr(fence.subprocess, "run", lambda *_args, **_options: subprocess.CompletedProcess(
        [], 1, "", "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\nbwrap: setting up uid map: Permission denied\n"))
    refusal = fence.userns_refusal("bwrap")
    assert refusal is not None
    shown = fitted(MachineFence, "reason", refusal)
    assert "sudo apt install apparmor-profiles" in shown and "sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict" in shown
    assert MachineFence(platform="linux", available=False, on=False, reason=shown).reason == shown


@bubblewrap
def test_a_runtime_whose_python_links_through_a_folder_link_starts_inside_and_stays_read_only(home: Path, tmp_path: Path) -> None:
    """An installed runtime (a uv venv): `bin/python` -> uv's `cpython-3.x` folder link -> the interpreter. The fence,
    built by that runtime's own process (a PC runner, a resume dispatcher), re-makes the link and binds this runtime
    read-only, never another runtime or the runner's data beside it."""
    python = Path(os.path.realpath(sys.executable))
    uv = home / ".local/share/uv/python"
    uv.mkdir(parents=True)
    (uv / "cpython-3.x-linux").symlink_to(python.parent.parent, target_is_directory=True)
    (uv / "cpython-3-linux").symlink_to("cpython-3.x-linux", target_is_directory=True)  # uv's minor-version link: relative
    runtimes = home / ".local/share/galaius/runtimes"
    runtime, other = runtimes / "0.1-new", runtimes / "0.1-old"
    (runtime / "bin").mkdir(parents=True)
    (other / "bin").mkdir(parents=True)
    (runtimes.parent / "machine.json").write_text("{\"key\": 1}")
    (runtime / "bin/python").symlink_to(uv / "cpython-3-linux/bin" / python.name)
    (runtime / "pyvenv.cfg").write_text(f"home = {uv / 'cpython-3-linux/bin'}\ninclude-system-site-packages = false\n")
    build = f"""
import json, os, subprocess, sys
from pathlib import Path
from galaius.isolation.fence import FenceSpec, available
spec = FenceSpec(working_directory=Path({str(home)!r}), levels={{"work": "write"}}, start=Path({str(home / "work")!r}), state=Path({str(tmp_path / "state")!r}))
fence = spec.build()
probe = "import json, os, sys; print(json.dumps([sys.prefix, os.path.exists({str(other)!r}), os.path.exists({str(runtimes.parent / 'machine.json')!r}), os.access({str(runtime)!r}, os.W_OK)]))"
inside = subprocess.run(fence.command([sys.executable, "-c", probe]), capture_output=True, text=True, timeout=60) if available()[0] else None
print(json.dumps({{"links": [[str(a), str(b)] for a, b in fence.links], "binds": [[str(b.target), b.writable] for b in fence.binds],
                  "inside": None if inside is None else [inside.returncode, inside.stdout, inside.stderr[-300:]]}}))
"""
    done = subprocess.run([str(runtime / "bin/python"), "-c", build], capture_output=True, text=True, timeout=90,
                          env={**os.environ, "HOME": str(home), "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)})
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert [str(uv / "cpython-3-linux"), "cpython-3.x-linux"] in seen["links"] and [str(uv / "cpython-3.x-linux"), str(python.parent.parent)] in seen["links"]
    assert [str(runtime), False] in seen["binds"] and not any(target.startswith((str(other), str(runtimes.parent / "machine.json"))) for target, _ in seen["binds"])
    if seen["inside"] is None:
        pytest.skip(f"no fence on this PC to start it in: {available()[1]}")
    code, out, err = seen["inside"]
    assert code == 0, err
    assert json.loads(out) == [str(runtime), False, False, False]


@live
def test_a_routed_codex_keeps_the_token_galaius_hands_it_and_no_other_key_the_runner_adds(home: Path, tmp_path: Path) -> None:
    """A codex run routed to a self-hosted model gets its token as `GALAIUS_OPENAI_COMPAT_KEY` in the child's environment
    only: it reaches the agent; the endpoint's source key and another provider's key added the same way do not."""
    fence = _spec(home, tmp_path, providers=("codex",)).build()
    names = ("GALAIUS_OPENAI_COMPAT_KEY", "VLLM_API_KEY", "GEMINI_API_KEY")
    probe = f"import json, os; print(json.dumps([os.environ.get(name, '') for name in {names!r}]))"
    done = subprocess.run(fence.command([sys.executable, "-c", probe]), cwd=fence.cwd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, **{name: f"{name.lower()}-value" for name in names}})
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["galaius_openai_compat_key-value", "", ""]


@pytest.mark.parametrize("cli, kept, dropped", [("claude", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"), ("codex", "OPENAI_API_KEY", "ANTHROPIC_API_KEY")])
def test_a_turn_is_fenced_for_its_own_cli_alone(home: Path, tmp_path: Path, cli: str, kept: str, dropped: str) -> None:
    """A PC run's fence is recorded for every CLI it may fall through to (`MachineAgents._fence`); each turn is fenced
    for the CLI that runs it: its keys, its login and tool state, its program and its model's hosts — never the other
    CLI's (a claude turn kept codex's OPENAI_API_KEY, its ~/.codex and api.openai.com, and the other way round)."""
    for folder in (".claude", ".codex"):
        (home / folder).mkdir(exist_ok=True)
    spec = _spec(home, tmp_path, providers=("claude", "codex"),
                 egress=(*PROVIDERS["claude"].fenced.egress, *PROVIDERS["codex"].fenced.egress, "galaius.ai"))
    own = spec.only(cli)
    other = "codex" if cli == "claude" else "claude"
    assert own.providers == (cli,)
    assert set(own.egress) == {*PROVIDERS[cli].fenced.egress, "galaius.ai"}
    assert spec.providers == ("claude", "codex")   # the recorded spec is unchanged: a later turn may run the other CLI
    with pytest.raises(ValueError, match="not a CLI this run's fence was built for"):
        spec.only("gemini")
    if not available()[0]:
        pytest.skip(f"no fence on this PC to start it in: {available()[1]}")
    probe = f"import json, os; print(json.dumps([os.environ.get(name, '') for name in {(kept, dropped)!r}] + [os.path.isdir(os.path.expanduser('~/.{other}'))]))"
    done = subprocess.run(fenced([sys.executable, "-c", probe], spec, _Installed(cli, Path(sys.executable))), cwd=own.build().cwd, capture_output=True, text=True, timeout=60,
                          env={**os.environ, kept: "own-key", dropped: "other-key"})
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["own-key", "", False]


READ_ONLY_PROBE = r"""
import json
def attempt(path):
    try:
        with open(path, "w") as stream:
            stream.write("hi")
        return "ok"
    except OSError as error:
        return error.strerror
print(json.dumps({place: attempt(folder + "/hi") for place, folder in PLACES.items()}))
"""


@pytest.mark.parametrize("cli, stands_down", [("claude", ["--permission-mode", "dontAsk", "--strict-mcp-config"]),
                                               ("codex", ["--sandbox", "danger-full-access", 'default_tools_approval_mode="approve"'])])
def test_a_read_only_run_drives_apps_and_writes_only_in_its_scratch(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                    cli: str, stands_down: list[str]) -> None:
    """A read-only run starts in a fence reading its folder alone: its CLI's own read-only mode stands down (so galaius's
    app tools run), the kernel refuses every write but its scratch folder's, and its galaius server serves the app tools
    alone, saving only inside that scratch folder."""
    from galaius.agents.run import fence_decides, mesh_config
    from galaius.diagnostics.debug_output import resolve_output_path
    from galaius.runtime import config
    from galaius.server import core

    provider, scratch = PROVIDERS[cli], tmp_path / "scratch"
    # A CLI npm installed (`#!/usr/bin/env node`) is seen with the node beside it: without it, it cannot start inside.
    npm = tmp_path / "npm" / "bin"
    npm.mkdir(parents=True)
    (npm / "node").write_bytes(b"\x7fELF")
    (npm / "tool").write_text("#!/usr/bin/env -S node --no-warnings\n")
    spec = FenceSpec.reading((provider,), home / "docs", scratch=scratch, state=tmp_path / "state")
    assert FenceBind(source=npm, target=npm, writable=False) in spec.turn(_Installed(cli, npm / "tool")).binds
    assert spec.writes_nothing() and fence_decides(provider, spec, "read_only")
    assert not fence_decides(provider, _spec(home, tmp_path), "read_only")  # a fence that writes somewhere leaves the CLI's own mode on
    # A run writing its workspace inside a fence runs its shell there (its `git commit`), never a command no one approves.
    assert fence_decides(provider, _spec(home, tmp_path), "workspace_write") and not fence_decides(provider, None, "workspace_write")
    monkeypatch.setattr(type(provider), "available", lambda self: True)
    monkeypatch.setattr(provider, "_bwrap_refusal", lambda: "no nested bwrap", raising=False)
    mesh = mesh_config(run_id="r1", role="tester", fence=spec)
    # Its server is told its scratch folder, the fence's renderer pin and its media relay (Codex hands its servers no other variable).
    assert json.loads(mesh)["mcpServers"]["galaius"]["env"].items() >= {GatewayServed.SCRATCH: str(scratch), GatewayServed.MEDIA_RELAY: fence.MEDIA_SOCKET,
                                                                       **fence.inside_environment()}.items()
    argv = provider.command("t", cwd=str(home / "docs"), model=None, run_id="r1", permission_mode="read_only", fence_decides=True, mcp_config=mesh)
    # Its CLI's own read-only mode stands down, and only galaius's server for this run is reached (never the person's own entry).
    assert all(any(flag in argument for argument in argv) for flag in stands_down) and "plan" not in argv and "read-only" not in argv
    if cli == "claude":  # `dontAsk` refuses every tool not granted: its role's tools are, each one
        granted = provider.command("t", cwd=str(home / "docs"), model=None, run_id="r1", permission_mode="read_only", fence_decides=True,
                                   agent="tester", agent_prompt="p", allowed_tools=["Read", "WebFetch", "mcp__galaius__screenshot"], mcp_config=None)
        assert granted[granted.index("--allowedTools") + 1].split(",") == ["Read", "WebFetch", "mcp__galaius__screenshot", "WebSearch", "mcp__galaius"]
    assert argv[0] != sys.executable  # never Galaius's weaker confinement under the fence

    monkeypatch.setattr(config, "scratch", scratch)
    monkeypatch.setenv("GALAIUS_SCRATCH", str(scratch))
    assert not SharedEndpoint.supported()  # its own server, never one shared with runs that write
    assert resolve_output_path("shot.png") == scratch / "shot.png"
    for outside in ("~/shot.png", str(home / "docs/shot.png"), "../shot.png"):
        with pytest.raises(PermissionError):
            resolve_output_path(outside)
    served = {tool.name for tool in asyncio.run(core.mcp.list_tools())}
    assert {"launch_app", "screenshot", "run_actions", "session"} <= served and not served & {"agent_spawn", "navigate", "create_file"}
    # It closes its own browser session (its server holds no other run's); a session file it saves lands in scratch alone.
    core._sessions.get("caller-own")  # a session opened by this run (no browser started)
    assert "'caller-own' closed" in str(asyncio.run(core.mcp.call_tool("session", {"action": "close", "name": "caller-own"})))
    assert "No session 'caller-other' is open here" in str(asyncio.run(core.mcp.call_tool("session", {"action": "close", "name": "caller-other"})))
    with pytest.raises(ToolError, match="scratch"):
        asyncio.run(core.mcp.call_tool("session", {"action": "save", "path": "~/cookies.json"}))
    # What its client is told before the server answers (the install's snapshot) is the same list.
    announced = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).as_served()
    assert {tool["name"] for tool in announced.lists["tools/list"]["tools"]} == served
    with pytest.raises(ToolError):
        asyncio.run(core.mcp.call_tool("agent_spawn", {}))

    if available()[0]:
        places = {"start": str(home / "docs"), "scratch": str(scratch), "egress": fence.EGRESS_MOUNT}
        tried = _inside(spec, f"PLACES = {places!r}\n{READ_ONLY_PROBE}")
        assert tried == {"start": "Read-only file system", "scratch": "ok", "egress": "Read-only file system"}
        assert (scratch / "hi").read_text() == "hi" and not (home / "docs/hi").exists()


def test_a_read_only_run_in_its_pcs_places_or_a_project_has_every_write_refused_by_the_kernel_not_its_cli(home: Path, tmp_path: Path) -> None:
    """2026-12-09: on a PC set to « Lecture seule partout » a web run in a places fence opening its folder for write ran as
    Claude's plan (no agent to start, no question to put). Read-only, the fence caps every place and the project folder at
    read (`FenceSpec.touched`), so the fence decides: its CLI's own read-only mode stands down, the kernel refuses each
    write; widened again, the levels are its PC's."""
    from galaius.agents.run import fence_decides

    provider, project = PROVIDERS["claude"], home / ".galaius" / "projects" / "kite"
    (project / "src").mkdir(parents=True)
    places, in_project = _spec(home, tmp_path), _spec(home, tmp_path, start=".galaius/projects/kite", levels={}, project=project)
    for spec, start in ((places, home / "work"), (in_project, project)):
        reading = spec.touched(True)
        assert reading.state == spec.state and reading.writes_nothing() and fence_decides(provider, reading, "read_only")
        assert not fence_decides(provider, spec, "read_only")   # its levels as they are: the CLI's own mode would decide
        binds = reading.build().binds
        assert not any(bind.writable and (bind.target == start or bind.target in {home / "sandbox", home / "review"}) for bind in binds)
        assert any(bind.target == start and not bind.writable for bind in binds)
        assert reading.touched(False) == spec   # its PC widened: its levels back, its session kept
    assert {path: level for path, (_, level) in places.touched(True).places().in_force("read").items()} == dict.fromkeys(("docs", "work", "sandbox", "review"), "read")
    own = FenceSpec.reading((provider,), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "own-state")
    assert own.touched(False).levels == dict.fromkeys(own.levels, "write") and not own.touched(False).reads_only   # its own folder fence opens

    if available()[0]:
        probe = f"PLACES = {{'work': {str(home / 'work')!r}, 'sandbox': {str(home / 'sandbox')!r}}}\n{READ_ONLY_PROBE}"
        assert _inside(places.touched(True), probe) == {"work": "Read-only file system", "sandbox": "Read-only file system"}
        assert _inside(places.touched(True).touched(False), probe) == {"work": "ok", "sandbox": "ok"}
        project_probe = f"PLACES = {{'project': {str(project / 'src')!r}}}\n{READ_ONLY_PROBE}"
        assert _inside(in_project.touched(True), project_probe) == {"project": "Read-only file system"}


@bubblewrap
def test_a_fence_holds_the_cli_its_run_starts_where_only_the_shell_finds_it(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A dispatcher the service manager started has no nvm on its PATH, yet its run starts nvm's codex (the shell's entries,
    `AgentProvider.search_path`): the fence holds that codex and the node beside it, else codex exits 127 inside."""
    from galaius.agents import providers

    package, nvm = tmp_path / "nvm/lib/node_modules/@openai/codex", tmp_path / "nvm/bin"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text("{}")
    (package / "bin/codex.js").write_text("#!/usr/bin/env node\n")
    (package / "bin/codex.js").chmod(0o755)
    nvm.mkdir(parents=True)
    (nvm / "node").write_bytes(b"\x7fELF")
    (nvm / "node").chmod(0o755)
    (nvm / "codex").symlink_to("../lib/node_modules/@openai/codex/bin/codex.js")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(providers, "shell_entries", lambda: (str(nvm),))
    spec = FenceSpec.reading((PROVIDERS["codex"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "state")
    assert {FenceBind(source=folder, target=folder, writable=False) for folder in (package, nvm)} <= set(spec.turn(PROVIDERS["codex"]).binds)


class _Installed:
    """The CLI `name` (its fence state, `FencedCli`) installed at `program`; None: installed nowhere."""

    def __init__(self, name: str, program: Path | None) -> None:
        self.name, self.binary, self.fenced, self.program = name, name, PROVIDERS[name].fenced, program

    def located(self) -> str | None:
        return None if self.program is None else str(self.program)


def _runtime(folder: Path) -> Path:
    """A galaius runtime's launcher in `folder`: a script its interpreter starts, as an installed runtime's is."""
    folder.mkdir(parents=True)
    (folder / "python").symlink_to(sys.executable)
    (folder / "galaius").write_text(f"#!{folder / 'python'}\nprint('served from {folder.parent.name}')\n")
    (folder / "galaius").chmod(0o755)
    return folder / "galaius"


@bubblewrap
def test_a_continued_turn_starts_the_galaius_its_runner_finds_now_never_the_removed_one_its_first_turn_found(
        home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run's next turn, continued by a runner whose PATH finds another galaius after its first turn's runtime was removed,
    starts that one inside its fence: a record that named the first one's programs (`programs`, written before they were
    found at each turn) bound only those, and its galaius server exited ENOENT, its tools gone (2026-11-01)."""
    first = _runtime(tmp_path / "probe-rt/bin")
    spec = FenceSpec.reading((PROVIDERS["claude"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "state")
    recorded = FenceSpec.model_validate({**spec.model_dump(mode="json"), "programs": [str(first), str(first.parent / "python")]})
    shutil.rmtree(first.parent.parent)
    now = _runtime(tmp_path / "installed-rt/bin")
    monkeypatch.setenv("PATH", f"{now.parent}:/usr/bin:/bin")
    claude = _Installed("claude", Path(sys.executable))
    assert _galaius_command()[0] == str(now)  # what its server starts, `_fenced` binds
    if not available()[0]:
        pytest.skip(f"no fence on this PC to start it in: {available()[1]}")
    done = subprocess.run(_fenced([str(now)], recorded, claude, Sender(run_id="run-1")), cwd=recorded.start, capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.strip()) == (0, "served from installed-rt"), done.stderr


def test_the_files_a_turn_is_shown_are_bound_read_only_at_their_own_path(home: Path, tmp_path: Path) -> None:
    """The image a message names by its path (`RunMedia`) sits in the runner's own folder, which the fence hides: a turn
    shown it binds that file alone, read-only, at the path it was named by (a photo sent from the phone reached its agent as
    « l'image jointe n'est pas arrivée sur ce PC », 2026-11-25). A missing file and a link are left out."""
    folder = home / ".galaius" / "out" / "agents with accents é"
    folder.mkdir(parents=True)
    photo, other = folder / "run-1.media.0123456789abcdef0123.png", folder / "run-1.run.json"
    photo.write_bytes(b"\x89PNG\r\n\x1a\n")
    other.write_text("{}")
    link = folder / "run-1.media.fedcba9876543210fedc.png"
    link.symlink_to(photo)
    fence = _spec(home, tmp_path).build(shown=(photo, photo, link, folder / "gone.png"))
    shown = [bind for bind in fence.binds if folder in bind.target.parents]
    assert [(bind.source, bind.target, bind.writable) for bind in shown] == [(photo, photo, False)]
    assert not any(bind.target in {folder, other} for bind in fence.binds)


@live
@bubblewrap
def test_an_agent_in_the_fence_reads_the_image_its_message_names(home: Path, tmp_path: Path) -> None:
    """Real bubblewrap: the file named in a message opens inside the fence, byte for byte, and its folder shows nothing else
    (not the run's record, not another run's image)."""
    folder = home / ".galaius" / "out" / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    photo, another = folder / "run-1.media.0123456789abcdef0123.png", folder / "run-2.media.0123456789abcdef0123.png"
    photo.write_bytes(b"\x89PNG\r\n\x1a\nphoto")
    another.write_bytes(b"\x89PNG\r\n\x1a\nother")
    (folder / "run-1.json").write_text("{}")
    probe = ("import json, os, sys; print(json.dumps([open(sys.argv[1], 'rb').read().endswith(b'photo'), sorted(os.listdir(os.path.dirname(sys.argv[1])))]))")
    claude = _Installed("claude", Path(sys.executable))
    spec = _spec(home, tmp_path)
    done = subprocess.run(fenced([sys.executable, "-c", probe, str(photo)], spec, claude, shown=(photo,)), cwd=spec.build().cwd, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [True, [photo.name]]
    hidden = subprocess.run(fenced([sys.executable, "-c", probe, str(photo)], spec, claude), cwd=spec.build().cwd, capture_output=True, text=True, timeout=60)
    assert hidden.returncode != 0   # without the bind the folder is not there: what the agent met


#: Printed by the reader inside: the first page's words of the PDF, what the zip holds, what writing beside them or over one answers.
JOINED_PROBE = """
import json, os, re, sys, zipfile
def attempt(path, mode):
    try:
        with open(path, mode) as stream:
            stream.write(b"x")
        return "ok"
    except OSError as error:
        return error.strerror
pdf, packed = sys.argv[1:]
with zipfile.ZipFile(packed) as archive:
    inside = {name: archive.read(name).decode() for name in archive.namelist()}
print(json.dumps([re.search(rb"\\((.*?)\\) Tj", open(pdf, "rb").read())[1].decode(), inside, attempt(pdf, "ab"), attempt(os.path.join(os.path.dirname(pdf), "new"), "wb"), sorted(os.listdir(os.path.dirname(pdf)))]))
"""


@live
@bubblewrap
@pytest.mark.parametrize("reading", ["its_folder", "its_places", "writes"])
def test_a_fenced_run_reads_the_files_joined_to_its_message_and_changes_none(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reading: str) -> None:
    """Real bubblewrap: a PDF the person joined and a zip an agent handed over open where the message names them, in a read-only run's
    fence of either kind and in one that writes, and nothing else kept for a run is beside them. Before, the message named keys
    alone, whose tool a read-only run is not served and which finds no kept file inside any fence (2026-12-24)."""
    import io
    import re
    import zipfile

    from galaius_core import OWNER_MAKER, FileStory, HandedFile, file_key

    from galaius.agents import registry as reg
    from galaius.agents.agent_queue import MessageTurn
    from tests.support.agents import register_run

    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(home / ".galaius" / "out" / "agents"))
    spec = (FenceSpec.reading((PROVIDERS["claude"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "own-state") if reading == "its_folder"
            else _spec(home, tmp_path).touched(reading == "its_places"))
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("plans/readme.txt", "CASTOR-268")
    bodies = {"Devis été.pdf": (b"%PDF-1.4\nBT (GIRAFE-417) Tj ET\n%%EOF", OWNER_MAKER), "plans.zip": (packed.getvalue(), str(uuid4()))}
    run = register_run(run_id=str(uuid4()), fence=spec)
    files = []
    for name, (body, maker) in bodies.items():
        key = file_key(body, Path(name).suffix)
        files.append(HandedFile(key=key, name=name, story=FileStory(maker=maker, at=1.0, size=len(body))))
        reg.RunFiles.keep(run.run_id, body, Path(name).suffix, key, files[-1])
    reg.record_message_event(from_run=reg.PERSON_SENDER, to_run=run.run_id, text="read both", event_id="m1", files=tuple(files))
    said = MessageTurn(handed=tuple(files)).prompt(run, "m1")
    named = re.findall(r"here: (\S+)", said)
    assert "open_file" not in said and [Path(path).name for path in named] == [file.key for file in files]
    done = subprocess.run(fenced([sys.executable, "-c", JOINED_PROBE, *named], spec, _Installed("claude", Path(sys.executable))), cwd=spec.start, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ["GIRAFE-417", {"plans/readme.txt": "CASTOR-268"}, "Read-only file system", "Read-only file system", sorted(file.key for file in files)]


def test_a_turn_whose_cli_is_installed_nowhere_is_refused_naming_it(home: Path, tmp_path: Path) -> None:
    """A run continued after its CLI was removed from this PC says so, never a bubblewrap `execvp` error."""
    spec = FenceSpec.reading((PROVIDERS["claude"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "state")
    with pytest.raises(FileNotFoundError, match="claude is not installed on this PC any more"):
        fenced(["claude"], spec, _Installed("claude", None))


@bubblewrap
def test_a_library_this_pc_preloads_is_seen_inside_so_no_program_prints_the_loader_s_warning(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's `LD_PRELOAD` (a guard library under his home) reaches every fenced program: its file shown read-only at its own
    path, so no shell opened by a run opens with « cannot be preloaded » (2026-11-23); a name that is no file is left to the loader."""
    library = home / ".local/lib/libguard.so"
    library.parent.mkdir(parents=True)
    shutil.copy(next(Path(found) for found in ("/usr/lib/x86_64-linux-gnu/libz.so.1", "/usr/lib/aarch64-linux-gnu/libz.so.1", "/usr/lib/libz.so.1") if Path(found).is_file()), library)
    monkeypatch.setenv("LD_PRELOAD", f"{library}:{tmp_path}/absent.so:relative.so:/usr/lib/libc.so.6")
    spec = FenceSpec.reading((PROVIDERS["claude"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "state")
    assert fence.preloaded() == [library]
    assert FenceBind(source=library, target=library, writable=False) in spec.build().binds
    if not available()[0]:
        pytest.skip(f"no fence on this PC to start it in: {available()[1]}")
    done = subprocess.run(fenced(["/bin/sh", "-c", "echo ok"], spec, _Installed("claude", Path(sys.executable))), cwd=spec.start, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "LD_PRELOAD": str(library)})
    assert (done.returncode, done.stdout.strip()) == (0, "ok") and "cannot be preloaded" not in done.stderr, done.stderr


@bubblewrap
@pytest.mark.parametrize("named", [False, True])
def test_a_read_only_run_launches_the_browsers_this_pc_installed(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool) -> None:
    """A read-only run's galaius server finds Playwright's browsers inside its fence, read-only and named where they are:
    missing, Playwright asks for `playwright install`, which a fence (no egress, no write) refuses."""
    browsers = (tmp_path / "browsers") if named else (home / ".cache/ms-playwright")
    (browsers / "chromium-1").mkdir(parents=True)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    if named:
        monkeypatch.setenv(fence.BROWSERS, str(browsers))
    else:
        monkeypatch.delenv(fence.BROWSERS, raising=False)
    spec = FenceSpec.reading((PROVIDERS["claude"],), home / "docs", scratch=tmp_path / "scratch", state=tmp_path / "state")
    assert FenceBind(source=browsers, target=browsers, writable=False) in spec.build().binds
    assert fence.inside_environment()[fence.BROWSERS] == str(browsers)


@pytest.mark.parametrize(("slow", "tried"), [pytest.param(1, [20, 40], id="ends-on-the-second-try"), pytest.param(2, [20, 40], id="never-ends")])
def test_a_fence_trial_slow_on_a_loaded_pc_gets_a_second_longer_try(monkeypatch: pytest.MonkeyPatch, slow: int, tried: list[int]) -> None:
    waited: list[int] = []

    def run(command, *, timeout, **_):
        waited.append(timeout)
        if len(waited) <= slow:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(fence.sys, "platform", "linux")
    monkeypatch.setattr(fence.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(fence, "userns_refusal", lambda bwrap: None)
    monkeypatch.setattr(fence, "landlock_abi", lambda: fence._SCOPE_ABI)
    monkeypatch.setattr(fence.Outer, "command", lambda self, argv: argv)
    monkeypatch.setattr(fence.subprocess, "run", run)
    asked = fence.available.__wrapped__   # past the process's cached answer
    if slow < 2:
        assert asked() == (True, "")
    else:
        with pytest.raises(fence.FenceTrialUnanswered, match="too busy"):
            asked()
    assert waited == tried


@bubblewrap
def test_a_person_s_installed_services_read_as_empty_inside_whatever_level_opens_a_folder_above_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service runs a stranger's code only inside its own fence: an agent with a shell, started in a folder that holds galaius's
    data, would otherwise find the installed program and start it itself, or reach the folder the service writes in (threat read
    of 2026-12-28). Both read as empty inside an agent's fence; nothing is named when they lie outside what it shows."""
    work = tmp_path / "wd" / "work"
    monkeypatch.setenv("XDG_DATA_HOME", str(work / "share"))
    kept = [UserPaths.services(), UserPaths.service_work()]
    for folder in kept:
        folder.mkdir(parents=True)
    spec = FenceSpec(working_directory=tmp_path / "wd", levels={"work": "write"}, start=work, state=tmp_path / "state")
    assert set(kept) <= set(spec.build().emptied) and all(folder.is_relative_to(work) for folder in kept)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "elsewhere"))
    assert not any("pc-services" in str(folder) for folder in spec.build().emptied)
