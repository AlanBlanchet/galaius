"""The agent fence: an agent CLI started on this PC runs inside an OS sandbox built from its levels
(`galaius.machine.places.levels.PlaceMap`), so a level shown for agents is enforced by the kernel, not by the
CLI's own permission mode.

What a run records is its `FenceSpec` (the levels file, where it starts, its staging copies, its
CLI); the view is rebuilt from the PC's CURRENT levels at every turn, so a narrowing reaches a run
started before it. Linux only, from parts no process inside can loosen:
- bubblewrap builds the file view: the system folders read-only, an empty home folder, then each
  folder set to `read` (read-only), `sandbox` / `write` (writable) or `write_on_review` (its
  staging copy); `hidden` and `see` folders do not exist inside. In every writable folder, git
  hooks, git config and the `STEERING` files already at its top or a repository's top stay
  read-only, and one the agent creates there is moved out into a review by the helper outside
  (checked every half second and when the turn ends). In every opened folder, credential files
  (`NEVER_GRANTABLE.secret`) read as empty.
- the CLI's own state is a private copy kept by the runner per run: its sign-in, settings and
  instructions read-only, its sessions in a runner-owned folder, `~/.claude.json` a copy never
  written back; galaius's own state (run records, keys) is absent.
- no network but loopback: HTTPS leaves only through the runner's egress proxy (`EgressProxy`),
  to the model API hosts the run names; nothing on the PC's loopback is reachable.
- Landlock scopes (Linux 6.12+) on everything: no abstract UNIX socket made outside (the X
  server's), no signal to a process outside.

Residual, stated: the CLI's sign-in file is readable inside (it needs it); the model API itself is
an exit; folders deeper than `SCAN_DEPTH` below an opened folder are not checked for credential
files or repositories; a steering file created by the agent exists in the folder for up to half a second
before it is moved out (an instruction file in a subfolder: until the turn ends); macOS and Windows have no fence here yet."""

import ctypes
import errno
import functools
import ipaddress
import json
import os
import platform
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from galaius_core import PROJECTS_ROOT, LentPlaces, PlaceLevel

from galaius import mcp_relay
from galaius.host.atomic_file import replace_held_open
from galaius.host.paths import UserPaths
from galaius.host import person_desktop
from galaius.host.pinned_directory import PinnedDirectory
from galaius.host.processes import platform_signals
from galaius_core import AgentRefused, TooLarge
from galaius.machine.places.levels import DEPENDENCY_FOLDERS, LEVEL_RANK, NEVER_GRANTABLE, PlaceMap, split
from galaius.upgrade.handoff import Children
from galaius.upgrade.store import active_interpreter

class FencedCli(BaseModel):
    """One agent CLI as the fence runs it, declared by its provider (`AgentProvider.fenced`): its state folder under home,
    what of it the agent reads (sign-in, settings, the owner's instructions: read-only), the folders it keeps sessions in
    (a private per-run folder: a resumed turn finds its own session, never anyone else's), the files it rewrites at start
    (a private copy, never written back), the hosts it reaches its model through (HTTPS only) and the variables holding
    its own key (the only secrets from the environment it keeps; every other one that looks like a secret,
    `SECRET_SUFFIXES`, is unset inside)."""

    model_config = ConfigDict(frozen=True)

    folder: str
    read: tuple[str, ...]
    #: The files holding its sign-in (of `read`, or of `copies`), each with the top-level keys holding it (() = all of it):
    #: their values never leave in what a run sends a stranger (`sign_in_values`).
    sign_in: dict[str, tuple[str, ...]] = {}
    #: The entries of `read` that are the owner's own instructions, rules and extensions: never shown to a `bare` fence.
    instructions: tuple[str, ...] = ()
    #: The top-level keys of its `copies` a `bare` fence's copy leaves out (the person's other servers, his projects).
    bare_drops: tuple[str, ...] = ()
    #: The entries of `read` a `bare` fence shows as a read-only copy without these top-level keys: the owner's
    #: extensions they name (his hooks, whose scripts a bare fence never shows, his status line, his servers).
    bare_scrubbed: dict[str, tuple[str, ...]] = {}
    sessions: tuple[str, ...]
    copies: tuple[str, ...] = ()
    egress: tuple[str, ...]
    keys: tuple[str, ...]

    #: Every CLI's, by its name: each provider declaring one registers it (`AgentProvider.__init_subclass__`); the fence,
    #: a layer below the providers, reads them by the names a spec records (`of`).
    ALL: ClassVar[dict[str, "FencedCli"]] = {}

    @classmethod
    def of(cls, name: str) -> "FencedCli":
        """The CLI `name` as the fence runs it; ValueError for a name no provider declared one for (a spec only ever
        records declared ones, `FenceSpec.for_clis`)."""
        if name not in cls.ALL:
            raise ValueError(f"{name} is no CLI the fence runs ({', '.join(cls.ALL) or 'none'})")
        return cls.ALL[name]

    @classmethod
    def hosts(cls, names: Iterable[str]) -> set[str]:
        """The model hosts of the CLIs `names`."""
        return {host for name in names for host in cls.of(name).egress}


class FencedProgram(Protocol):
    """A CLI as a fence is built for it (`FenceSpec.for_clis`): an `AgentProvider`, seen from this layer below it."""

    name: str
    binary: str
    fenced: FencedCli | None

    def located(self) -> str | None:
        """Where its program is, as the run that starts it finds it (its search path, the shell's entries included)."""
        ...


#: Names at the top of a Write folder or a git repository that an editor, git or an agent CLI
#: obeys or runs later: never created or changed there by a fenced agent.
STEERING = frozenset({".claude", ".codex", ".gemini", ".mcp.json", ".vscode", ".envrc", ".githooks", ".husky", ".cursor", ".idea", ".devcontainer", ".gitmodules",
                      "claude.md", "agents.md", "gemini.md", "claude.local.md"})
#: Instruction files an agent CLI or direnv reads in whichever folder it works in: read-only at
#: any depth of a writable folder, and one created there is held for review when the turn ends.
INSTRUCTIONS = frozenset({"claude.md", "claude.local.md", "agents.md", "gemini.md", ".envrc"})
#: The one variable galaius hands Codex the token of a self-hosted model it routes it to in (`agents.profiles`): its own key.
COMPAT_KEY = "GALAIUS_OPENAI_COMPAT_KEY"
SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET", "_PASSWORD", "_PASS", "_CREDENTIALS")
#: The shortest secret value `without_secrets` replaces (a shorter one would blank ordinary words).
SECRET_LENGTH = 8
#: The shortest value of a sign-in file `sign_in_values` keeps: its tokens and keys, never its short words (a scope, a plan).
SIGN_IN_LENGTH = 16


def without_secrets(text: str, values: Iterable[str] = ()) -> str:
    """`text` with no value of this environment's secret variables (`SECRET_SUFFIXES`) in it, nor any of `values` (a
    sign-in's, `sign_in_values`), raw or JSON-escaped: run before any cut, which would leave a prefix no longer equal to
    the value."""
    secrets = [value for name, value in os.environ.items() if name.upper().endswith(SECRET_SUFFIXES)]
    for value in sorted({value for value in (*secrets, *values) if len(value) >= SECRET_LENGTH}, key=len, reverse=True):
        text = text.replace(value, "[redacted]").replace(json.dumps(value)[1:-1], "[redacted]")
    return text


def sign_in_values(files: Iterable[tuple[Path, tuple[str, ...]]]) -> set[str]:
    """The string values of `SIGN_IN_LENGTH` or more of each JSON sign-in file (`FenceSpec.sign_in_files`), under its
    named top-level keys (all of it for ()): what `without_secrets` also removes from what leaves for a stranger. Values
    only, never keys (`accessToken` is a word a question may hold). An unreadable or non-JSON file gives none."""
    found: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, str) and len(value) >= SIGN_IN_LENGTH:
            found.add(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path, keys in files:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        walk(document if not keys or not isinstance(document, dict) else [document.get(key) for key in keys])
    return found
SCAN_DEPTH, SCAN_ENTRIES = 8, 200_000
#: Variables that point at the desktop or the user's session: gone inside (their sockets are too).
UNSET = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "SSH_AGENT_PID", "XDG_RUNTIME_DIR",
         "GNOME_KEYRING_CONTROL", "GPG_AGENT_INFO", "DOCKER_HOST", *person_desktop.HELD)
#: System folders bound read-only when present; merged-/usr names are recreated as the links they are.
SYSTEM = ("/usr", "/etc", "/opt", "/nix", "/snap", "/sys")
MERGED = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
EGRESS_MOUNT = "/run/galaius-egress"
#: The file of the egress folder holding the view's own user table (`Fence.named`), shown as `/etc/passwd`.
USERS = "users"
#: The media relay's socket inside a fence (`Config.media_relay`): `outer` serves `galaius.vision.relay` beside the
#: egress proxy, outside, with this PC's keys.
MEDIA_SOCKET = f"{EGRESS_MOUNT}/media.sock"
#: What a member's run on a lent PC is told instead (`FenceSpec.media_relay`): no relay is served, and
#: `galaius.vision.relay` says why at once.
MEDIA_CLOSED = f"{EGRESS_MOUNT}/media.closed"
#: The lent tools' socket inside a fence that lends (`FenceSpec.lends`): `Outer` serves galaius's MCP server on it, outside,
#: one per connection, as the run (`galaius.agents.lending` decides each call).
TOOLS_SOCKET = f"{EGRESS_MOUNT}/tools.sock"
#: Set by `Outer.serve_tools` on the MCP server it starts for its run, to that run's id: the connection is that community
#: run's whatever process scope it lives in (one with no scope of its own reads as its launcher's: `galaius.agents.lending`).
#: Defined beside the relay, which reads it too (`mcp_relay.Relay`: such a connection is never answered ahead).
LENT_RUN = mcp_relay.LENT_RUN
#: Connections `Outer.serve_tools` serves at once: its CLI holds one.
TOOLS_CONNECTIONS = 2
#: The MCP server a lending fence's CLI starts inside (`python -I -c TOOLS_PIPE TOOLS_SOCKET`): its standard input and
#: output piped to `TOOLS_SOCKET`.
TOOLS_PIPE = r"""
import os, socket, sys, threading
link = socket.socket(socket.AF_UNIX)
link.connect(sys.argv[1])
def out():
    while data := link.recv(65536):
        os.write(1, data)
    os._exit(0)
threading.Thread(target=out).start()
while data := os.read(0, 65536):
    link.sendall(data)
link.shutdown(socket.SHUT_WR)
"""
#: How this package's modules are started outside a fence: isolated (`-I`), so the folder they start in (the agent's,
#: writable by it) is never on `sys.path`, nor any `PYTHON*` variable read.
PACKAGE = (sys.executable, "-I", "-m")
#: Mesa's EGL vendor file (glvnd, same path on Debian/Ubuntu/Fedora/Arch): pinned inside, where no GPU device exists, so
#: GL loads Mesa's software renderer, never a GPU vendor's library (NVIDIA's crashes Xvfb with no /dev/nvidia*).
MESA_EGL = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")
#: The variable that pins it (`inside_environment`).
EGL_VENDOR = "__EGL_VENDOR_LIBRARY_FILENAMES"
#: The variable naming the folder Playwright launches its browsers from (`playwright_browsers`).
BROWSERS = "PLAYWRIGHT_BROWSERS_PATH"
#: Landlock: create_ruleset / restrict_self syscall numbers (one table on every Linux architecture)
#: and the scopes (ABI 6): abstract UNIX sockets, signals.
_CREATE_RULESET, _RESTRICT_SELF, _SCOPES, _SCOPE_ABI = 444, 446, 0b11, 6
_NO_NEW_PRIVS = 38
#: Run inside the fence before the agent (`python -I -c`, no import of this package there): a
#: loopback listener piping each connection to the egress socket, then the proxy variables set
#: and the agent exec'd in this process's place.
INNER = r"""
import os, socket, sys, threading
path, argv = sys.argv[1], sys.argv[2:]
if os.path.exists(path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(64)
    port = server.getsockname()[1]
    if os.fork() == 0:
        def pipe(source, sink):
            try:
                while data := source.recv(65536):
                    sink.sendall(data)
            except OSError:
                pass
            finally:
                for end in (source, sink):
                    try:
                        end.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
        def carry(client):
            upstream = socket.socket(socket.AF_UNIX)
            try:
                upstream.connect(path)
            except OSError:
                client.close()
                return
            threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
            pipe(upstream, client)
        while True:
            client, _ = server.accept()
            threading.Thread(target=carry, args=(client,), daemon=True).start()
    server.close()
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        os.environ[name] = f"http://127.0.0.1:{port}"
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = ""
os.execvp(argv[0], argv)
"""


class FenceBind(BaseModel):
    model_config = ConfigDict(frozen=True)
    source: Path
    target: Path
    writable: bool


class Fence(BaseModel):
    """One turn's view: `binds` over an empty `home`; `emptied` folders and `blanked` files read
    as empty; started in `cwd`; HTTPS only to `egress`."""

    model_config = ConfigDict(frozen=True)
    home: Path
    cwd: Path
    binds: tuple[FenceBind, ...]
    emptied: tuple[Path, ...] = ()
    blanked: tuple[Path, ...] = ()
    links: tuple[tuple[Path, Path], ...] = ()
    egress: tuple[str, ...] = ()
    #: (top of a writable folder or repository, its place, the place's folder): watched from outside
    #: for new `STEERING` names, held in the review store `reviews`.
    guards: tuple[tuple[Path, str, Path], ...] = ()
    reviews: Path | None = None
    #: The runner-owned folder the run writes its outputs in (bound writable at its own path); None: none.
    scratch: Path | None = None
    #: The secret-looking variables (`SECRET_SUFFIXES`) the run keeps: its CLIs' own keys. `outer` drops every other one
    #: from the environment the fence is started with, whoever built it (a key the runner adds for one child included).
    keys: tuple[str, ...] = ()
    #: Whether `TOOLS_SOCKET` is served (`FenceSpec.lends`).
    lends: bool = False
    #: Whether the media relay is served beside the egress proxy (`MEDIA_SOCKET`): the owner's agent's fence, never a member's
    #: on a lent PC nor a server's.
    media: bool = True
    #: The whole environment inside, `HOME` and the proxy variables aside (`ServerFence`); None: the starter's, its secrets
    #: but `keys` dropped, with `inside_environment` added.
    environment: dict[str, str] | None = None
    #: Whether `SERVER_SYSCALLS` are refused inside (bubblewrap's `--seccomp`).
    seccomp: bool = False
    #: Whether egress reaches public addresses only (`EgressProxy.public`).
    public: bool = False
    #: The system folders and files shown read-only (None: `SYSTEM` whole, an agent's).
    system: tuple[str, ...] | None = None
    #: The user a program inside finds for itself in the system's user table, by this name at `home` (`ServerFence.NAME`); None: no table
    #: is added. A view with no entry for its user ends a program that reads it unchecked (glog's start, bundled in Blender).
    named: str | None = None
    MODULE: ClassVar[str] = "galaius.isolation.fence"

    def command(self, argv: list[str]) -> list[str]:
        """`argv` run inside this fence: this module (outside) applies the Landlock scopes and serves
        the egress proxy, bwrap builds the view, `INNER` hands the agent its proxy."""
        bwrap = shutil.which("bwrap") or "bwrap"
        view = ["--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-net", "--unshare-cgroup-try", "--die-with-parent", "--new-session",
                "--disable-userns"]
        # A given environment: bubblewrap's own is cleared first (it was started with a fixed one, `Outer.run`), then set whole.
        view += ["--clearenv"] if self.environment is not None else []
        for folder in SYSTEM if self.system is None else self.system:
            view += ["--ro-bind-try", folder, folder]
        for folder in MERGED:
            view += ["--symlink", os.readlink(folder), folder] if os.path.islink(folder) else ["--ro-bind-try", folder, folder]
        # /tmp/.X11-unix as on the PC (sticky, everyone's): an X server started inside makes its socket there, and only root creates it.
        # The egress folder read-only: its socket is connected to, never written (a writable one is a host /tmp folder to fill).
        view += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--perms", "1777", "--dir", "/tmp/.X11-unix", "--tmpfs", "/run",
                 "--ro-bind", "{egress}", EGRESS_MOUNT, "--tmpfs", str(self.home)]
        users = "" if self.named is None else f"{self.named}:x:{os.getuid()}:{os.getgid()}::{self.home}:/usr/sbin/nologin\n"
        view += ["--ro-bind", "{egress}/" + USERS, "/etc/passwd"] if users else []
        for bind in self.binds:
            view += ["--bind" if bind.writable else "--ro-bind", str(bind.source), str(bind.target)]
        for folder in self.emptied:
            view += ["--tmpfs", str(folder), "--remount-ro", str(folder)]
        for file in self.blanked:
            view += ["--ro-bind", "/dev/null", str(file)]
        for link, target in self.links:
            view += ["--symlink", str(target), str(link)]
        view += ["--setenv", "HOME", str(self.home)]
        for name, value in (inside_environment() if self.environment is None else self.environment).items():
            view += ["--setenv", name, value]
        for name in UNSET:
            view += ["--unsetenv", name]
        view += ["--chdir", str(self.cwd)]
        if self.seccomp:
            view += ["--seccomp", SECCOMP_FD]
        inner = [sys.executable, "-I", "-c", INNER, f"{EGRESS_MOUNT}/egress.sock", *argv]
        guard = SteeringGuard(reviews=self.reviews, guards=self.guards)
        return Outer(hosts=self.egress, guard=guard, keys=self.keys, media=self.media, lends=self.lends, environment=self.environment,
                     seccomp=self.seccomp, public=self.public, users=users).command([bwrap, *view, "--", *inner])


class Scan(BaseModel):
    """What one opened folder holds that the fence must handle (walked `SCAN_DEPTH` deep, links
    not followed): git repositories, and credential files / folders."""

    repositories: list[Path] = Field(default_factory=list)
    secret_files: list[Path] = Field(default_factory=list)
    secret_folders: list[Path] = Field(default_factory=list)
    instructions: list[Path] = Field(default_factory=list)

    @classmethod
    def of(cls, folder: Path) -> "Scan":
        found, seen, stack = cls(), 0, [(folder, 0)]
        while stack:
            current, depth = stack.pop()
            try:
                entries = list(os.scandir(current))
            except OSError:
                continue
            seen += len(entries)
            if seen > SCAN_ENTRIES:
                raise AgentRefused(TooLarge(limit=SCAN_ENTRIES, unit="entries"), f"{folder} holds more than {SCAN_ENTRIES} entries: too many to check before an agent sees it; open a smaller folder")
            for entry in entries:
                name = entry.name.casefold()
                if entry.is_symlink():
                    continue
                stored = NEVER_GRANTABLE.secret(entry.name)
                if entry.is_dir():
                    if name == ".git":
                        found.repositories.append(Path(current))
                    elif stored:
                        found.secret_folders.append(Path(entry.path))
                    elif name not in DEPENDENCY_FOLDERS and depth < SCAN_DEPTH:
                        stack.append((Path(entry.path), depth + 1))
                elif stored and entry.is_file():
                    found.secret_files.append(Path(entry.path))
                elif name in INSTRUCTIONS and entry.is_file():
                    found.instructions.append(Path(entry.path))
        return found


class FenceSpec(BaseModel):
    """What a run's fence is built from — recorded on the run (in the runner's own store, never
    inside a fence) and built again at each turn from the levels as they are then, with the programs
    that turn starts (`turn`)."""

    model_config = ConfigDict(frozen=True)
    working_directory: Path
    #: The machine file whose `places` are read at each turn; None: `levels` below (fixed).
    levels_file: Path | None = None
    levels: dict[str, PlaceLevel] = Field(default_factory=dict)
    #: The runner's own folders: never opened.
    internal: tuple[Path, ...] = ()
    start: Path
    #: The project folder put on this PC from the web (beneath `PROJECTS_ROOT`, in its owner's home) that `start`
    #: is in: written there with no level (the projects folder takes none), its siblings never bound.
    project: Path | None = None
    #: `write_on_review` folder -> its staging copy for this run.
    staging: dict[str, Path] = Field(default_factory=dict)
    #: The CLIs whose state the run gets a private copy of (`FencedCli`).
    providers: tuple[str, ...] = ()
    #: Per CLI, the folder its login lives in for this run when not its default under home: a
    #: subscription's own folder (`AgentProvider.auth_home`), its credential bound from there.
    homes: dict[str, Path] = Field(default_factory=dict)
    egress: tuple[str, ...] = ()
    #: Runner-owned folder holding this run's private tool state (never shared with another run).
    state: Path
    #: The review store steering files created by the agent are moved into.
    reviews: Path | None = None
    #: Runner-owned folder the run writes its outputs in, bound writable at its own path (`Fence.scratch`).
    scratch: Path | None = None
    #: Whether its run may be lent tools (a community agent's, `galaius.agents.lending`): `TOOLS_SOCKET` served.
    lends: bool = False
    #: Whether it is a member's run on a PC lent to him: it keeps none of the PC's keys, its CLI's own included (a lent
    #: run is paid by its member's login, never the owner's key: `RunSubscription.bound`), no media relay (it answers with
    #: those keys), and only what `lent_places` says.
    lent: bool = False
    #: What the owner lent him: the folders and the level, as the server last said (a start, each message). None on a `lent`
    #: fence (a server or a run recorded that does not say): never built.
    lent_places: LentPlaces | None = None
    #: Whether it is a member's holder's (`galaius.agents.catalog.community`), whose arguments leave for a stranger's server:
    #: its CLI's sign-in and settings only, none of the owner's instructions (`FencedCli.instructions`), and its file tools
    #: refused its CLI's state folder and `/proc` (`refused`).
    bare: bool = False
    #: Whether its run is read-only (`touched`): every place opened at `read` at most and its project folder read, whatever
    #: their levels say — the PC switch's « Les agents ne modifient aucun fichier, même dans les dossiers « Modifier » ».
    reads_only: bool = False

    @property
    def joined(self) -> Path:
        """The runner-owned folder of the files handed to this run (`RunFiles.opened`), its own alone: bound read-only at its own
        path, the folder and not each file, so one handed while a turn runs is there too."""
        return self.state / "joined"

    def places(self) -> PlaceMap:
        levels = self.levels
        if self.levels_file is not None:
            levels = json.loads(self.levels_file.read_text(encoding="utf-8")).get("places", {})
        if self.capped:
            levels = {path: "read" if LEVEL_RANK[level] > LEVEL_RANK["read"] else level for path, level in levels.items()}
        places = PlaceMap(working_directory=self.working_directory, levels=levels, internal=self.internal, projects=UserPaths.projects())
        return places.lent(self.loan) if self.lent else places

    @property
    def loan(self) -> LentPlaces:
        """`lent_places` of a member's run; AgentRefused when nothing says what is lent."""
        if self.lent_places is None:
            raise AgentRefused("folder_not_lent", "nothing says which folders this PC's owner lent: a member's agent opens none")
        return self.lent_places

    @property
    def capped(self) -> bool:
        """Whether it writes in none of the PC's folders: its run is read-only, or its owner lent them to read."""
        return self.reads_only or self.lent and self.loan.level == "read_only"

    @property
    def media_relay(self) -> str:
        """Where the galaius server inside asks its media analyses (`Config.media_relay`)."""
        return MEDIA_CLOSED if self.lent else MEDIA_SOCKET

    def build(self, programs: Iterable[Path] = (), shown: Iterable[Path] = ()) -> Fence:
        """The fence as the levels are now, `programs` (and the interpreters of their `#!` lines) seen inside, read-only,
        and the files `shown` too: each one at its own path, read-only, though its folder is the runner's own (the images a
        message gave the run, `RunMedia`: a path the agent is told must be one it can open)."""
        places = self.places()
        if self.lent and self.project is not None and not self.loan.holds(PROJECTS_ROOT):
            raise AgentRefused("folder_not_lent", "this PC's owner did not lend its projects folder")
        base, home = places.base, Path.home().resolve()
        try:
            start_parts = self.start.resolve().relative_to(base).parts
        except ValueError:
            # A project lives in its owner's home (`UserPaths.projects`), whatever the working directory.
            if self.project is None:
                raise PermissionError(f"{self.start} is outside this PC's working directory") from None
            start_parts = ()
        opened = sorted(places.in_force("read").items(), key=lambda item: len(split(item[0])))
        if self.project is not None:
            facts = self.project.lstat()
            if not stat.S_ISDIR(facts.st_mode) or PinnedDirectory.link_like(facts) or self.project.resolve() != self.project or self.project not in (self.start.resolve(), *self.start.resolve().parents):
                raise AgentRefused("fence_closed", f"{self.start} is not inside the plain project folder {self.project}")
            anchor = base if self.project.is_relative_to(base) else home
            opened.append((self.project.relative_to(anchor).as_posix(), (self.project, "read" if self.capped else "write")))
        elif start_parts and LEVEL_RANK[places.reach(start_parts)] < LEVEL_RANK["read"]:
            raise AgentRefused("fence_closed", f"no level opens {'/'.join(start_parts)} to agents; its owner sets one on this PC with `galaius machine places`")
        binds, emptied, blanked, guards = [], [], [], []
        for path, (folder, level) in opened:
            parts = split(path)
            if level == "write_on_review" and path not in self.staging and start_parts[:len(parts)] == parts:
                raise PermissionError(f"{path} is write-after-review: an agent works there only in its staging copy")
            staged = level == "write_on_review" and path in self.staging
            # A project's reviews are held at the place `PlaceMap.review_folder` resolves from the projects folder, never from
            # the working directory: a path relative to it can name a runner folder (`~/dev/.galaius`).
            held_at = f"{PROJECTS_ROOT}/{folder.name}" if folder == self.project and folder.parent == UserPaths.projects() else path
            source = self.staging[path] if staged else folder
            writable = level in {"sandbox", "write"} or staged
            scan = Scan.of(source)
            binds.append(FenceBind(source=source, target=folder, writable=writable))
            if writable and not staged:
                for top in (folder, *scan.repositories):
                    guards.append((top, held_at, folder))
                    binds += [FenceBind(source=top / child.name, target=top / child.name, writable=False) for child in os.scandir(top)
                              if child.name.casefold() in STEERING and not child.is_symlink()]
                    # Its own git folder and each submodule's under `.git/modules` (threat review 2026-11-17 F1): hooks, config, info.
                    gits = [top / ".git", *(found.parent for found in (top / ".git" / "modules").rglob("config") if found.is_file())] \
                        if (top / ".git").is_dir() and not (top / ".git").is_symlink() else []
                    binds += [FenceBind(source=git / name, target=git / name, writable=False)
                              for git in gits for name in ("hooks", "config", "info") if (git / name).exists() and not (git / name).is_symlink()]
                binds += [FenceBind(source=found, target=found, writable=False) for found in scan.instructions]
            emptied += [folder / found.relative_to(source) for found in scan.secret_folders]
            blanked += [folder / found.relative_to(source) for found in scan.secret_files]
        # A folder set below `read` inside one set at `read` or later: empty inside.
        emptied += [base.joinpath(*split(path)) for path, level in sorted(places.levels.items())
                    if LEVEL_RANK[level] < LEVEL_RANK["read"] and LEVEL_RANK[places.inherited(split(path))] >= LEVEL_RANK["read"]]
        # The services a person had installed and the folders they write in (galaius's own data): a stranger's code that runs
        # in its own fence only, never started nor reached from an agent's, whatever level opens a folder above them.
        emptied += [kept for kept in (UserPaths.services(), UserPaths.service_work()) if kept.is_dir() and any(kept.is_relative_to(bind.target) for bind in binds)]
        if self.scratch is not None:
            binds.append(FenceBind(source=_private(self.scratch), target=self.scratch, writable=True))
        binds += self._tool_state(home)
        binds.append(FenceBind(source=_private(self.joined), target=self.joined, writable=False))
        binds += [FenceBind(source=found, target=found, writable=False) for found in dict.fromkeys(Path(path) for path in shown)
                  if found.is_file() and not found.is_symlink() and not any(bind.target == found for bind in binds)]
        # Read-only: a run's galaius server launches the browsers this PC installed, never installs one (no egress, no write).
        if (browsers := playwright_browsers()) is not None and browsers.is_dir():
            binds.append(FenceBind(source=browsers, target=browsers, writable=False))
        binds += [FenceBind(source=found, target=found, writable=False) for found in preloaded() if not any(bind.target == found for bind in binds)]
        programs = tuple(dict.fromkeys((*programs, *filter(None, map(_interpreter, programs)))))
        reached, roots = list(programs), [_install_root(program.resolve()) for program in programs]
        for python in _interpreters():
            paths, folders = _runs_from(python)
            reached += paths
            roots += folders
        for root in roots:
            # A root gone (the runtime an upgrade pruned under a process still running from it) would stop bwrap.
            if root.is_dir() and not any(root.is_relative_to(folder) for folder in SYSTEM) and not home.is_relative_to(root) and not any(bind.target == root for bind in binds):
                binds.append(FenceBind(source=root, target=root, writable=False))
        # The links on the way to each program, re-made inside unless the view already holds their place.
        shown = (*(Path(folder) for folder in (*SYSTEM, *MERGED)), *(bind.target for bind in binds))
        links = tuple({link: target for path in reached for link, target in _links(path)
                       if not any(link.is_relative_to(folder) or folder.is_relative_to(link) for folder in shown)}.items())
        return Fence(home=home, cwd=self.start.resolve(), binds=tuple(binds), emptied=tuple(emptied), blanked=tuple(blanked), links=links, egress=self.egress,
                     guards=tuple(guards), reviews=self.reviews, scratch=self.scratch, lends=self.lends, media=not self.lent,
                     keys=() if self.lent else tuple(sorted({name for provider in self.providers for name in FencedCli.of(provider).keys})))

    @classmethod
    def for_clis(cls, clis: Iterable[FencedProgram], *, egress: Iterable[str] = (), **fields: object) -> Self:
        """A fence each of `clis` the fence runs (`fenced`) may take a turn in: their state (`FencedCli`), their model
        hosts then `egress`; `fields` the rest of the spec. A CLI the fence does not run carries nothing into it."""
        fenced = tuple(cli for cli in clis if cli.fenced is not None)
        return cls(providers=tuple(cli.name for cli in fenced),
                   egress=(*sorted(FencedCli.hosts(cli.name for cli in fenced)), *egress), **fields)

    @classmethod
    def reading(cls, clis: Iterable[FencedProgram], start: Path, *, scratch: Path, state: Path) -> Self:
        """A read-only run's fence: `start` (a folder of the home folder) read, nothing else of home seen, its
        outputs written in `scratch` alone. Refused (ValueError / PermissionError) where it cannot be built: `start`
        outside home or the home itself, a hidden (dot) folder, more entries than `Scan` checks."""
        home, start = Path.home().resolve(), start.resolve()
        if start == home or not start.is_relative_to(home):
            raise ValueError(f"{start} is not a folder of the home folder")
        spec = cls.for_clis(clis, working_directory=home, levels={start.relative_to(home).as_posix(): "read"},
                            start=start, scratch=scratch, state=state)
        spec.build()
        return spec

    def folder_opened(self, level: Literal["read", "write"]) -> Self | None:
        """This fence with its folder opened at `level`, when it is a run's own folder fence (`reading`): `start` alone
        opened, at a fixed level. None for a fence the PC's places or a project folder decide. Its state folder stays, so
        its session does: a read-only run widened keeps its conversation, its folder now written."""
        if self.levels_file is not None or self.project is not None or self.staging or not self.start.is_relative_to(self.working_directory):
            return None
        folder = self.start.relative_to(self.working_directory).as_posix()
        return self.model_copy(update={"levels": {folder: level}}) if set(self.levels) == {folder} else None

    def touched(self, read_only: bool) -> Self:
        """This fence for a run whose turns are read-only or not (`read_only`, its permission mode's touch): its own folder
        fence opened to match (`folder_opened`), any other one capped at read (`reads_only`) or given its levels back. Its
        state folder stays, so its session does."""
        return self.folder_opened("read" if read_only else "write") or self.model_copy(update={"reads_only": read_only})

    def writes_nothing(self) -> bool:
        """Whether no folder of the PC is writable inside but `scratch` and the CLI's private state: every place
        opened at `read`, no project folder, no staging copy — or a run capped at read (`reads_only`). Read from the levels as
        they are now."""
        return self.capped or self.project is None and not self.staging and all(level == "read" for _, level in self.places().in_force("read").values())

    def only(self, provider: str) -> Self:
        """This fence for one turn of `provider`'s CLI: its own keys, login and tool state (`FencedCli`, `homes`) and
        its model's hosts — none of another CLI's. The spec a run records names every CLI it
        may fall through to (a quota refusal moves a start from claude to codex), so each turn narrows it here; a claude
        turn kept codex's OPENAI_API_KEY, its ~/.codex and api.openai.com, and the other way round (2026-10-26)."""
        if not self.providers:
            return self   # a fence naming no CLI carries none of their state: nothing to narrow
        if provider not in self.providers:  # an empty fence would fail as a sign-in error, far from its cause
            raise ValueError(f"{provider} is not a CLI this run's fence was built for ({', '.join(self.providers) or 'none'})")
        others = {name for name in self.providers if name != provider}
        hosts = FencedCli.hosts(others) - FencedCli.hosts((provider,))
        return self.model_copy(update={"providers": (provider,),
                                       "egress": tuple(host for host in self.egress if host not in hosts),
                                       "homes": {name: folder for name, folder in self.homes.items() if name not in others}})

    def turn(self, cli: FencedProgram, programs: Iterable[Path | str] = (), shown: Iterable[Path] = ()) -> Fence:
        """The fence one turn of `cli` starts in, built now: `cli`'s own state alone (`only`), its program where that turn
        finds it (`located`: never this process's PATH alone, which a dispatcher the service manager started lacks nvm's
        codex on) and `programs`, the ones it starts beside it (its galaius server's launcher), the files `shown` read-only
        (`build`). Never recorded: a turn
        the installed service continued after the runtime of the run's first turn was removed started a launcher bound
        nowhere (ENOENT, its galaius tools gone, 2026-11-01). FileNotFoundError when `cli` is found nowhere."""
        own = self.only(cli.name)
        if not own.providers:
            return own.build((Path(program) for program in programs), shown)  # a fence naming no CLI carries none of them
        if (found := cli.located()) is None:
            raise FileNotFoundError(f"{cli.name} is not installed on this PC any more: this run's turn cannot start")
        return own.build((Path(found), *map(Path, programs)), shown)

    def rehomed(self, homes: dict[str, Path]) -> Self:
        """This fence on other login folders (a run moved to another subscription, contract A9): the private copies a CLI
        rewrites (`FencedCli.copies`, Claude's `.claude.json`: its account) of every CLI whose folder changed are dropped, so
        the next turn copies them from the new folder, never carrying the old login's over."""
        for provider in self.providers:
            if homes.get(provider) != self.homes.get(provider):
                for name in FencedCli.of(provider).copies:
                    (self.state / provider / name).unlink(missing_ok=True)
        return self.model_copy(update={"homes": homes})

    def cli_places(self) -> tuple[tuple[Path, Path, FencedCli], ...]:
        """Each CLI's state folder as the run sees it (its subscription's own, else under home), the folder its `copies`
        sit in (that folder for a subscription's, else home), and the CLI."""
        home = Path.home().resolve()
        return tuple((self.homes.get(provider) or home / FencedCli.of(provider).folder, self.homes.get(provider) or home, FencedCli.of(provider))
                     for provider in self.providers)

    def sign_in_files(self) -> tuple[tuple[Path, tuple[str, ...]], ...]:
        """Each CLI's sign-in files (`FencedCli.sign_in`), with the keys holding it: a file it reads, where the run sees it;
        one it keeps a copy of (`copies`), that copy and the PC's own (either may have moved on since the other was taken)."""
        found = []
        for provider, (folder, beside, cli) in zip(self.providers, self.cli_places(), strict=True):
            for name, keys in cli.sign_in.items():
                found += [(self.state / provider / name, keys), (beside / name, keys)] if name in cli.copies else [(folder / name, keys)]
        return tuple(found)

    def refused(self) -> tuple[str, ...]:
        """What a `bare` fence's file tools are refused, as permission-rule paths: each CLI's state folder (its sign-in)
        and the files it keeps beside it (`copies`: Claude's account file, with the copies its CLI stages beside it as it
        rewrites one, `<name>.tmp.…`, `<name>.backup`), `/proc` (its environment); () for any other."""
        if not self.bare:
            return ()
        places = self.cli_places()
        return (*(f"{folder}/**" for folder, _, _ in places),
                *(f"{beside / name}*" for folder, beside, cli in places for name in cli.copies if not (beside / name).is_relative_to(folder)), "/proc/**")

    def sessions(self, provider: str) -> tuple[Path, ...]:
        """Where a fenced run of `provider` keeps its sessions on the PC: this run's private folders,
        never its login folder's (a Codex session record, with its usage, is there)."""
        return tuple(self.state / provider / name for name in FencedCli.of(provider).sessions)

    def _tool_state(self, home: Path) -> list[FenceBind]:
        """Each CLI's state as a private copy: an empty folder, its sign-in / settings / owner
        instructions read-only, its sessions in this run's own folder, its rewritten files copied; a `bare` fence's
        scrubbed settings a read-only copy (`FencedCli.bare_scrubbed`)."""
        binds = []
        for provider in self.providers:
            tool = FencedCli.of(provider)
            # A login folder of its own (a subscription's) keeps the files Claude Code otherwise
            # keeps in home (`.claude.json`) inside it.
            folder = self.homes.get(provider) or home / tool.folder
            beside = folder if provider in self.homes else home
            private = self.state / provider
            binds.append(FenceBind(source=_private(private / "home"), target=folder, writable=True))
            for name in tool.read:
                if not (folder / name).exists() or (self.bare and name in tool.instructions):
                    continue
                if self.bare and name in tool.bare_scrubbed and (folder / name).is_file():
                    scrubbed = private / name
                    if not scrubbed.exists():
                        shutil.copy2(folder / name, scrubbed)
                        scrubbed.chmod(0o600)
                        _dropped(scrubbed, tool.bare_scrubbed[name])
                    binds.append(FenceBind(source=scrubbed, target=folder / name, writable=False))
                else:
                    binds.append(FenceBind(source=folder / name, target=folder / name, writable=False))
            binds += [FenceBind(source=_private(session), target=folder / session.name, writable=True) for session in self.sessions(provider)]
            for name in tool.copies:
                copy = private / name
                if not copy.exists() and (beside / name).is_file():
                    shutil.copy2(beside / name, copy)
                    copy.chmod(0o600)
                    if self.bare and tool.bare_drops:
                        _dropped(copy, tool.bare_drops)
                if copy.exists():
                    binds.append(FenceBind(source=copy, target=beside / name, writable=True))
        return binds


def _dropped(path: Path, keys: tuple[str, ...]) -> None:
    """The JSON object at `path` without its top-level `keys`; a file that is no JSON object is emptied to `{}`."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        document = {}
    kept = {key: value for key, value in document.items() if key not in keys} if isinstance(document, dict) else {}
    path.write_text(json.dumps(kept), encoding="utf-8")


class ServerFence(BaseModel):
    """The fence an MCP server package runs in on this PC (a member's server, started for the agent holding it): the
    system folders, its own install folders and the programs it starts read-only, an empty home it starts in, nothing
    else of the PC. Its environment is `PASSED` (where set), a `PATH` of its programs' and the system's folders, and the
    variables it is `given` (its own settings), nothing else (`HOME`, bubblewrap's `PWD` and `INNER`'s proxy aside); HTTPS only to the hosts it names (`egress`), each named
    exactly and reached at public addresses only; `SERVER_SYSCALLS` refused; no media relay, no lent tools, no UNIX
    socket of the PC but the egress proxy's. Linux only, as `Fence` is (`available`)."""

    model_config = ConfigDict(frozen=True)
    #: The program it starts (node, a venv's python, a binary): its interpreter and install folder are shown with it.
    program: Path
    #: The folders its code is in (an npm prefix, a venv): read-only.
    installed: tuple[Path, ...] = ()
    egress: tuple[str, ...] = ()
    given: dict[str, str] = Field(default_factory=dict)
    #: `program` is one file with no installation of its own (a lone binary such as uv): shown alone, never with its folder.
    single: bool = False
    #: Who a program inside is, for itself: a fixed name, never the person's.
    NAME: ClassVar[str] = "mcp"
    #: The variables of the starter's environment it keeps (a locale, a time zone): none that names a person, a session or a key.
    PASSED: ClassVar[tuple[str, ...]] = ("LANG", "LC_ALL", "LC_CTYPE", "TZ")
    #: The home folder it starts in: an empty one, gone when it ends.
    HOME: ClassVar[Path] = Path("/home/mcp")
    #: The system it sees: `/usr` and, of `/etc`, what a runtime loads (the dynamic loader, certificates, the time zone,
    #: name-service and MIME tables); never the PC's own settings (fstab, hostname, machine-id), `/opt`, `/snap` or `/sys`.
    SHOWN: ClassVar[tuple[str, ...]] = ("/usr", *(f"/etc/{name}" for name in (
        "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "ssl", "ca-certificates", "ca-certificates.conf", "pki", "alternatives", "localtime",
        "nsswitch.conf", "host.conf", "gai.conf", "protocols", "services", "mime.types")))
    SYSTEM_PATH: ClassVar[tuple[str, ...]] = ("/usr/local/bin", "/usr/bin", "/bin")

    def environment(self) -> dict[str, str]:
        """Its whole environment, `HOME` and the proxy variables `INNER` sets aside."""
        folders = dict.fromkeys((str(self.program.parent), *self.SYSTEM_PATH))
        return {**{name: os.environ[name] for name in self.PASSED if name in os.environ}, "PATH": ":".join(folders), "USER": self.NAME, "LOGNAME": self.NAME, **self.given}

    def build(self) -> Fence:
        """The fence, every folder it shows derived from what the runner resolved: `program` (followed to its real file) and
        its installation (the one file when `single`), `installed`, galaius's own interpreter. Never from a file a package wrote: no
        `#!` line is followed and no venv's `pyvenv.cfg` is read (a wheel overwrites it). ValueError when `program` is a script (a script
        is started after an interpreter the runner resolved, in argv), and when a folder of its own lies directly under the person's home
        (`~/.cargo` for a tool in `~/.cargo/bin`, `~/.local` for one in `~/.local/bin`: his other programs and his keyrings)."""
        resolved = self.program.resolve()
        with resolved.open("rb") as start:
            if start.read(2) == b"#!":
                raise ValueError(f"{self.program} is a script: start it after an interpreter (its argv), never by its #! line")
        home = Path.home().resolve()
        reached, roots = [self.program, resolved], [*(() if self.single else (_install_root(resolved), _prefix(resolved))), *self.installed]
        if any(root.resolve().parent == home for root in roots):
            raise ValueError(f"{self.program} would show a folder lying directly under the home: a lone program is shown as one file (`single`), a runtime from its own version folder")
        paths, folders = _runs_from(Path(sys.executable))  # `INNER`'s own interpreter: galaius's installation, never a package's
        reached += paths
        roots += folders
        binds = [FenceBind(source=resolved, target=resolved, writable=False)] if self.single else []
        for root in dict.fromkeys(root.resolve() for root in roots):
            if root.is_dir() and not any(root.is_relative_to(folder) for folder in self.SHOWN) and not home.is_relative_to(root) \
                    and not any(root.is_relative_to(bind.target) for bind in binds):
                binds = [bind for bind in binds if not bind.target.is_relative_to(root)] + [FenceBind(source=root, target=root, writable=False)]
        shown = (*(Path(folder) for folder in (*self.SHOWN, *MERGED)), *(bind.target for bind in binds))
        links = tuple({link: target for path in reached for link, target in _links(path)
                       if not any(link.is_relative_to(folder) or folder.is_relative_to(link) for folder in shown)}.items())
        return Fence(home=self.HOME, cwd=self.HOME, binds=tuple(binds), links=links, egress=self.egress, media=False,
                     environment=self.environment(), seccomp=True, public=True, system=self.SHOWN, named=self.NAME)

    def command(self, argv: list[str]) -> list[str]:
        """`argv` (starting with `program`) run inside this fence."""
        return self.build().command(argv)


def _private(folder: Path) -> Path:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def playwright_browsers() -> Path | None:
    """The folder Playwright launches its browsers from on this PC, in its own order: `PLAYWRIGHT_BROWSERS_PATH`, else
    `ms-playwright` in `$XDG_CACHE_HOME` or ~/.cache; None for "0" (inside its package, which the fence already shows)."""
    named = os.environ.get(BROWSERS)
    if named == "0":
        return None
    return Path(named).expanduser() if named else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"


def preloaded() -> list[Path]:
    """The libraries this PC's own environment preloads (`LD_PRELOAD`: the owner's guards, e.g. one refusing a signal to his desktop session)
    that the view would not show: each file a program inside starts with, read-only at its own path. Unseen, the loader printed
    « cannot be preloaded » in front of every program's output. Only a file that exists and lies outside the folders already bound."""
    named = os.environ.get("LD_PRELOAD", "").replace(":", " ").split()
    return [found for name in dict.fromkeys(named) if (found := Path(name)).is_absolute() and found.is_file() and not any(found.is_relative_to(folder) for folder in SYSTEM)]


def inside_environment() -> dict[str, str]:
    """The variables every program inside a fence starts with: Mesa's renderer pinned (`MESA_EGL`, where its file is) and
    Playwright's browsers named where the fence shows them (`playwright_browsers`, where installed). A CLI that starts its
    MCP servers with only the variables it is given (Codex) is given them too (`agents.run.mesh_config`)."""
    browsers = playwright_browsers()
    return {**({EGL_VENDOR: str(MESA_EGL)} if MESA_EGL.is_file() else {}), **({BROWSERS: str(browsers)} if browsers is not None and browsers.is_dir() else {})}


def _interpreter(program: Path) -> Path | None:
    """The interpreter a script program starts with (its `#!` line; `#!/usr/bin/env node`: an npm CLI), found beside
    the program first (an npm global `bin` folder holds its node), then on PATH; None for a binary or one not found."""
    try:
        with program.open("rb") as script:
            first = script.readline(256)
    except OSError:
        return None
    words = first[2:].decode(errors="replace").split() if first.startswith(b"#!") else []
    named = [word for word in words[1:] if not word.startswith("-")] if words and Path(words[0]).name == "env" else words[:1]
    if not named:
        return None
    beside = program.parent / named[0]
    found = named[0] if Path(named[0]).is_absolute() else str(beside) if beside.is_file() else shutil.which(named[0])
    return Path(found) if found else None


def _install_root(program: Path) -> Path:
    """The folder a program needs whole: its package (the nearest folder with a package.json,
    three levels up at most: an npm CLI), else its own folder (a single binary, a venv)."""
    folder = program if program.is_dir() else program.parent
    for candidate in (folder, *list(folder.parents)[:3]):
        if (candidate / "package.json").is_file():
            return candidate
    return folder


def _links(path: Path) -> list[tuple[Path, Path]]:
    """Every symbolic link met resolving `path`, its folders' included, as (the link at its real place, what it says): a
    view holding only the file at the end misses the links on the way (a runtime's `bin/python` -> uv's
    `cpython-3.14-…` folder link -> the interpreter), and exec there finds nothing."""
    found, resolved, pending = [], Path(path.anchor or "/"), list(path.absolute().parts[1:])
    while pending:
        name = pending.pop(0)
        if name == "..":
            resolved = resolved.parent
            continue
        candidate = resolved / name
        if not candidate.is_symlink():
            resolved = candidate
            continue
        if len(found) > 40:
            raise OSError(errno.ELOOP, "more than 40 links on the way", str(path))
        target = Path(os.readlink(candidate))
        found.append((candidate, target))
        if target.is_absolute():
            resolved = Path(target.anchor)
        pending[:0] = target.parts[1:] if target.is_absolute() else target.parts
    return found


def _interpreters() -> tuple[Path, ...]:
    """The interpreters a fenced turn starts: this one (`INNER`) and the active runtime's (its agent's hooks,
    `participant_argv`), two while a process started before an upgrade still runs."""
    return tuple(dict.fromkeys(Path(found) for found in (sys.executable, active_interpreter()) if found))


def _runs_from(python: Path) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """What starting `python` goes through (itself, the base installation its venv's `pyvenv.cfg` names) and the
    folders it runs from (that venv, the installation its executable is in, the base one), read-only inside."""
    venv = Path(os.path.realpath(python.parent)).parent
    reached, roots = [python], [_prefix(python.resolve())]
    if (venv / "pyvenv.cfg").is_file():
        roots.append(venv)
        settings = {key.strip(): value.strip() for key, _, value in (line.partition("=") for line in (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines())}
        if base := settings.get("home"):
            reached.append(Path(base))
            roots.append(_prefix(Path(base).resolve() / python.name))
    return tuple(reached), tuple(roots)


def _prefix(executable: Path) -> Path:
    """The installation an interpreter belongs to: the folder holding its `bin`, else its own folder."""
    return executable.parent.parent if executable.parent.name == "bin" else executable.parent


def fenced(argv: list[str], fence: FenceSpec | None, cli: FencedProgram, programs: Iterable[Path | str] = (), shown: Iterable[Path] = ()) -> list[str]:
    """`argv`, a turn of `cli` starting `programs` beside it, inside the fence `fence` builds now for that turn
    (`FenceSpec.turn`, from the current levels) with the files `shown` read there, or unchanged."""
    return argv if fence is None else fence.turn(cli, programs, shown).command(argv)


class EgressProxy(BaseModel):
    """The one way out of a fence: an HTTP CONNECT proxy on a UNIX socket, opening a tunnel only to
    port 443 of a host named exactly (never a pattern, never an address, never plain HTTP); when `public`,
    only to a name whose every address is a public one, the tunnel opened to the address checked."""

    hosts: tuple[str, ...]
    public: bool = False

    def target(self, request_line: str) -> tuple[str, int] | None:
        method, _, rest = request_line.partition(" ")
        authority = rest.split(" ", 1)[0]
        host, _, port = authority.rpartition(":")
        if method != "CONNECT" or port != "443" or not host or host.replace(".", "").isdigit() or ":" in host:
            return None
        return (host, 443) if host.lower() in {name.lower() for name in self.hosts} else None

    def addresses(self, host: str) -> tuple[str, ...]:
        """Where a tunnel to `host` may be opened, in the resolver's order; none when `public` and any of its addresses is
        not public or lies in one of this PC's own networks (a name a stranger chose can point at this PC's network:
        192.168.x, 127.0.0.1, a VPN's 100.64.x, this PC's own global IPv6 address or a neighbour's in its prefix)."""
        found = tuple(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
        if not self.public:
            return found
        own = own_networks()
        reachable = all((address := ipaddress.ip_address(part.split("%")[0])).is_global and not any(address in network for network in own) for part in found)
        return found if reachable else ()

    @staticmethod
    def _open(addresses: tuple[str, ...]) -> socket.socket:
        """A connection to port 443 of the first of `addresses` that answers (each checked by `addresses`, never resolved again)."""
        failure: OSError = OSError("no address")
        for address in addresses:
            try:
                return socket.create_connection((address, 443), timeout=20)
            except OSError as error:
                failure = error
        raise failure

    def serve(self, path: str) -> None:
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(64)
        while True:
            client, _ = server.accept()
            threading.Thread(target=self._carry, args=(client,), daemon=True).start()

    def _carry(self, client: socket.socket) -> None:
        with client:
            head = b""
            while b"\r\n\r\n" not in head and len(head) < 16384:
                chunk = client.recv(4096)
                if not chunk:
                    return
                head += chunk
            line = head.split(b"\r\n", 1)[0].decode("latin-1")
            target = self.target(line)
            try:
                addresses = () if target is None else self.addresses(target[0])
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            if not addresses:
                print(f"galaius fence: refused {line[:200]!r}", file=sys.stderr)
                client.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
                return
            try:
                upstream = self._open(addresses)
            except OSError:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            with upstream:
                upstream.settimeout(None)
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                rest = head.split(b"\r\n\r\n", 1)[1]
                if rest:
                    upstream.sendall(rest)
                forward = threading.Thread(target=_pipe, args=(client, upstream), daemon=True)
                forward.start()
                _pipe(upstream, client)
                forward.join(timeout=5)


def own_networks() -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    """The networks this PC is on (Linux: each IPv6 address with its prefix, each IPv4 route to a network but the default
    one); () elsewhere or unreadable."""
    found: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    try:
        for line in Path("/proc/net/if_inet6").read_text().splitlines():
            raw, _, prefix, *_ = line.split()
            found.append(ipaddress.ip_network(f"{ipaddress.ip_address(bytes.fromhex(raw))}/{int(prefix, 16)}", strict=False))
    except (OSError, ValueError):
        pass
    try:
        for line in Path("/proc/net/route").read_text().splitlines()[1:]:
            fields = line.split()
            destination, mask = (ipaddress.IPv4Address(bytes.fromhex(value)[::-1]) for value in (fields[1], fields[7]))
            if int(mask):
                found.append(ipaddress.ip_network(f"{destination}/{mask}", strict=False))
    except (OSError, ValueError, IndexError):
        pass
    return tuple(found)


def _pipe(source: socket.socket, sink: socket.socket) -> None:
    try:
        while data := source.recv(65536):
            sink.sendall(data)
    except OSError:
        pass
    finally:
        try:
            sink.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def landlock_abi() -> int:
    """The kernel's Landlock ABI version (0: none or not Linux)."""
    if not sys.platform.startswith("linux"):
        return 0
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    version = libc.syscall(_CREATE_RULESET, None, ctypes.c_size_t(0), ctypes.c_uint32(1))
    return max(int(version), 0)


def scope_self() -> None:
    """Landlock scopes on this process, inherited by all it starts: no abstract UNIX socket made
    outside, no signal to a process outside."""
    landlock_self(0, (), _SCOPES)


def landlock_self(handled: int, writable: Iterable[Path], scoped: int) -> None:
    """One Landlock domain on this process and all it starts: the filesystem rights `handled`
    allowed only beneath `writable` (a file gets its file rights), the scopes `scoped` (ABI 6+)."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    attributes = struct.pack("QQQ", handled, 0, scoped) if scoped else struct.pack("Q", handled)
    ruleset = libc.syscall(_CREATE_RULESET, ctypes.create_string_buffer(attributes, len(attributes)), ctypes.c_size_t(len(attributes)), ctypes.c_uint32(0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "Landlock ruleset refused")
    for path in writable:
        try:
            handle = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except OSError:
            continue  # absent here (no /dev/shm): nothing to open
        rule = struct.pack("=Qi", handled if stat.S_ISDIR(os.fstat(handle).st_mode) else handled & _FILE_WRITES, handle)
        added = libc.syscall(_ADD_RULE, ctypes.c_int(ruleset), ctypes.c_int(_PATH_BENEATH), ctypes.create_string_buffer(rule, len(rule)), ctypes.c_uint32(0))
        os.close(handle)
        if added != 0:
            raise OSError(ctypes.get_errno(), f"Landlock refused a rule for {path}")
    if libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 or libc.syscall(_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0)) != 0:
        raise OSError(ctypes.get_errno(), "Landlock could not be applied")
    os.close(ruleset)


class SteeringGuard(BaseModel):
    """Outside the fence, while a turn runs: a `STEERING` name that appears at the top of a
    writable folder or repository (or `.git/hooks` where it was missing) is moved into a review."""

    reviews: Path | None = None
    guards: tuple[tuple[Path, str, Path], ...] = ()

    def candidates(self) -> set[Path]:
        found = set()
        for top, _, _ in self.guards:
            try:
                found |= {top / name for name in os.listdir(top) if name.casefold() in STEERING}
            except OSError:
                continue
            if (top / ".git" / "hooks").exists() or (top / ".git" / "hooks").is_symlink():
                found.add(top / ".git" / "hooks")
        return found

    def nested(self) -> set[Path]:
        """Instruction files at any depth of the guarded folders (walked once, when a turn starts and ends)."""
        found = set()
        for folder in {folder for _, _, folder in self.guards}:
            try:
                found |= set(Scan.of(folder).instructions)
            except PermissionError:
                continue
        return found

    def sweep(self, before: set[Path], deep: bool = False) -> None:
        if self.reviews is None:
            return
        # registry → fence → place_reviews → registry: the store is loaded where it is used.
        from galaius.machine.places.place_reviews import PlaceReviews
        store = PlaceReviews(root=self.reviews)
        for path in sorted((self.candidates() | (self.nested() if deep else set())) - before):
            top, place, folder = next(guard for guard in self.guards if path.is_relative_to(guard[2]))
            try:
                store.hold(place, folder, path)
                print(f"galaius fence: {path.relative_to(folder)} held for the owner's review (galaius machine reviews)", file=sys.stderr)
            except OSError as error:
                print(f"galaius fence: could not hold {path}: {error}", file=sys.stderr)


class Outer(BaseModel):
    """What runs outside the view: scopes, the egress proxy to `hosts` on a fresh socket and, when `media`, the media
    relay beside it (`MEDIA_SOCKET`), bwrap as a child (signals passed on) with no secret of this environment but
    `keys`, steering names swept while it runs and once it ended."""

    model_config = ConfigDict(frozen=True)
    hosts: tuple[str, ...] = ()
    guard: SteeringGuard = Field(default_factory=SteeringGuard)
    keys: tuple[str, ...] = ()
    media: bool = False
    #: Whether galaius's MCP server is served on `TOOLS_SOCKET` (`serve_tools`).
    lends: bool = False
    #: `Fence.environment`, `Fence.seccomp`, `Fence.public`.
    environment: dict[str, str] | None = None
    seccomp: bool = False
    public: bool = False
    #: The view's own user table (`Fence.named`), written beside the egress socket; empty: none.
    users: str = ""

    def command(self, argv: list[str]) -> list[str]:
        """`argv` (bwrap's) started by this module outside."""
        return [*PACKAGE, Fence.MODULE, "outer", self.model_dump_json(), "--", *argv]

    def run(self, argv: list[str]) -> int:
        """`argv` run; its exit code."""
        scope_self()
        before = self.guard.candidates() | self.guard.nested()
        with tempfile.TemporaryDirectory(prefix="ifence-") as folder:
            # Started before any thread here: its death signal is set in the forked child (`Children.options`), so it
            # dies with this process even when killed with no `finally` run. `LITELLM_MODE`: litellm loads no `.env`
            # found above its install folder into the process holding this PC's keys; started in `/`, never the agent's folder.
            relay = subprocess.Popen([*PACKAGE, "galaius.vision.relay", os.path.join(folder, os.path.basename(MEDIA_SOCKET))],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, env={**os.environ, "LITELLM_MODE": "PRODUCTION"},
                                     cwd="/", **Children.options(False)) if self.media else None
            try:
                threading.Thread(target=EgressProxy(hosts=self.hosts, public=self.public).serve, args=(os.path.join(folder, "egress.sock"),), daemon=True).start()
                # A given environment never reaches bubblewrap's own start (its loader would obey an LD_PRELOAD in it, outside the
                # fence): bubblewrap gets `BWRAP_ENVIRONMENT` and sets the given one inside (`Fence.command`, --clearenv then --setenv).
                env = dict(BWRAP_ENVIRONMENT) if self.environment is not None else \
                    {name: value for name, value in os.environ.items() if name in self.keys or not name.upper().endswith(SECRET_SUFFIXES)}
                if self.lends:
                    threading.Thread(target=self.serve_tools, args=(os.path.join(folder, os.path.basename(TOOLS_SOCKET)), env), daemon=True).start()
                filters = _seccomp_file(_filter(SERVER_SYSCALLS[platform.machine()], closed=True)) if self.seccomp else None
                if self.users:
                    Path(folder, USERS).write_text(self.users, encoding="utf-8")
                argv = [part.replace("{egress}", folder) for part in argv]
                if filters is not None:
                    argv = [str(filters) if part == SECCOMP_FD else part for part in argv]
                child = subprocess.Popen(argv, env=env, pass_fds=() if filters is None else (filters,))
                if filters is not None:
                    os.close(filters)
                for number in platform_signals("SIGTERM", "SIGINT", "SIGHUP"):
                    signal.signal(number, lambda received, _frame: child.send_signal(received))
                while True:
                    try:
                        code = child.wait(timeout=0.5)
                        break
                    except subprocess.TimeoutExpired:
                        self.guard.sweep(before)
                self.guard.sweep(before, deep=True)
                return code
            finally:
                if relay is not None:
                    relay.kill()
                    relay.wait()


    @staticmethod
    def serve_tools(path: str, env: dict[str, str]) -> None:
        """galaius's MCP server (`galaius mcp`, a relay to this PC's shared server) on each connection to `path`, at most
        `TOOLS_CONNECTIONS` at once: started here, outside the fence, tagged with this run's id (`LENT_RUN`, from the
        launcher's `GALAIUS_RUN_ID`), so the server serves that run alone whatever comes through the socket. No run id:
        nothing served."""
        if not (run := env.get("GALAIUS_RUN_ID")):
            return
        listener = socket.socket(socket.AF_UNIX)
        listener.bind(path)
        listener.listen(4)
        served: list[subprocess.Popen] = []
        while True:
            client, _ = listener.accept()
            with client:
                served = [each for each in served if each.poll() is None]
                if len(served) >= TOOLS_CONNECTIONS:
                    continue
                served.append(subprocess.Popen([*PACKAGE, "galaius", "mcp"], stdin=client.fileno(), stdout=client.fileno(), stderr=subprocess.DEVNULL,
                                               env={**env, LENT_RUN: run}, cwd="/", **Children.options(False)))


#: What bubblewrap prints when this system refuses it a user namespace (the lines Codex 0.155.1
#: checks itself, codex-rs `sandboxing/src/bwrap.rs`).
USERNS_REFUSED = ("setting up uid map: Permission denied", "loopback: Failed RTM_NEWADDR",
                  "loopback: Failed RTM_NEWLINK", "No permissions to create a new namespace")
#: Ubuntu 24.04+: an AppArmor-unconfined process (a systemd service; not a VS Code terminal, whose
#: profile allows it) gets a user namespace without capabilities, so bubblewrap cannot build one.
_APPARMOR_USERNS = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
#: The bubblewrap programs a probe found able to build a namespace: a pass holds for the process,
#: a refusal is probed again (a fix applied as root takes effect without a restart).
_BWRAP_PASSED: set[str] = set()


def userns_fix() -> str:
    """The one-time root step letting bubblewrap build a namespace on this system."""
    try:
        apparmor = _APPARMOR_USERNS.read_text().strip() == "1"
    except OSError:
        apparmor = False
    if apparmor:
        profile = "/etc/apparmor.d/bwrap-userns-restrict"
        return ("AppArmor refuses unprivileged user namespaces here (kernel.apparmor_restrict_unprivileged_userns=1). "
                "Once, as root: sudo apt install apparmor-profiles && "
                "sudo install -m 0644 /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/ && "
                f"sudo apparmor_parser -r {profile}")
    return "unprivileged user namespaces are disabled here; once, as root, allow them (sysctl user.max_user_namespaces)"


def userns_refusal(bwrap: str) -> str | None:
    """Why `bwrap` cannot build a user + network namespace on this PC, with the fix; None when it can.

    The fix comes FIRST and what bubblewrap said last: the web shows this reason in a field the
    contract bounds (`MachineFence.reason`, cut by `galaius_core.wire.fitted`), so the one-time root
    command must be the part that always survives."""
    if bwrap in _BWRAP_PASSED:
        return None
    try:
        trial = subprocess.run([bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "true"],
                               capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None  # not a namespace refusal: the CLI using it reports its own failure
    said = trial.stderr.strip()
    if trial.returncode != 0 and any(line in said for line in USERNS_REFUSED):
        return f"bubblewrap cannot build its sandbox here. {userns_fix()} (it said: {said.splitlines()[-1]})"
    _BWRAP_PASSED.add(bwrap)
    return None


#: Landlock write rights (ABI 3: REFER since 2, TRUNCATE since 3). Reads stay unhandled: allowed
#: everywhere. REFER is safe to grant: Landlock refuses a rename or link that would gain rights.
_WRITE_FILE, _TRUNCATE, _REFER = 1 << 1, 1 << 14, 1 << 13
_WRITES = _WRITE_FILE | sum(1 << bit for bit in (4, 5, 6, 7, 8, 9, 10, 11, 12)) | _REFER | _TRUNCATE
_FILE_WRITES = _WRITE_FILE | _TRUNCATE
_ADD_RULE, _PATH_BENEATH, _CONFINE_ABI = 445, 1, 3
_SECCOMP_ALLOW, _SECCOMP_DENY = 0x7FFF0000, 0x00050000 | 13  # RET_ALLOW, RET_ERRNO | EACCES
_SET_SECCOMP, _SECCOMP_FILTER = 22, 2


class SyscallTable(BaseModel):
    """One seccomp audit arch: the syscalls refused outright (`whole`: every one of them), those whose AF_UNIX
    socket() is refused, and where x32 numbers begin (x86_64 only)."""
    model_config = ConfigDict(frozen=True)
    arch: int
    refused: frozenset[int] = frozenset()
    sockets: frozenset[int] = frozenset()
    x32: int | None = None
    whole: bool = False
    #: socket()'s number when only `families` may be made (every other family refused).
    socket: int | None = None
    families: frozenset[int] = frozenset()


#: Per processor (`platform.machine()`), from the kernel's syscall tables (arch/x86/entry/syscalls,
#: include/uapi/asm-generic/unistd.h, arch/arm/tools/syscall.tbl): socket 41 / 359 / 198 / 281,
#: socketcall 102, io_uring_setup 425 (io_uring makes sockets past seccomp). Landlock never sees
#: connect() to a socket file (`/run/user/<uid>/bus` reaches `systemd-run --user`: a command
#: outside every confinement), so no confined process makes a UNIX socket at all; socketpair()
#: (pipes between its own processes) stays.
_SYSCALLS: dict[str, tuple[SyscallTable, ...]] = {
    "x86_64": (SyscallTable(arch=0xC000003E, refused=frozenset({425}), sockets=frozenset({41}), x32=0x40000000),
               SyscallTable(arch=0x40000003, refused=frozenset({102, 425}), sockets=frozenset({359}))),
    "aarch64": (SyscallTable(arch=0xC00000B7, refused=frozenset({425}), sockets=frozenset({198})),
                SyscallTable(arch=0x40000028, refused=frozenset({102, 425}), sockets=frozenset({281}))),
}
#: What an MCP server package run in a `ServerFence` never calls (threat review 2026-11-19): io_uring 425-427 (sockets and
#: files past seccomp), bpf, perf_event_open, ptrace and process_vm_readv/writev, the key store (add_key, request_key,
#: keyctl), userfaultfd, mounts and namespaces (mount, umount2, pivot_root, chroot, unshare, setns, the new mount API
#: open_tree..fspick, mount_setattr), kernel modules and kexec, open_by_handle_at, swap, reboot, acct, quotactl; on
#: x86_64 iopl / ioperm too; socket() of a family not in `SOCKET_FAMILIES`. The 32-bit table of each processor is refused whole (x86_64 also refuses x32 numbers), and an
#: audit arch in no table too. Numbers from arch/x86/entry/syscalls/syscall_64.tbl and include/uapi/asm-generic/unistd.h.
#: The socket families a server makes: UNIX (the egress proxy's), IPv4, IPv6. Netlink, AF_ALG, AF_VSOCK (which no network
#: namespace cuts) and the rest are refused.
SOCKET_FAMILIES = frozenset({1, 2, 10})
SERVER_SYSCALLS: dict[str, tuple[SyscallTable, ...]] = {
    "x86_64": (SyscallTable(arch=0xC000003E, x32=0x40000000, refused=frozenset({
                   101, 310, 311, 321, 298, 250, 248, 249, 323, 165, 166, 155, 161, 272, 308, 246, 320, 175, 313, 176, 304,
                   425, 426, 427, 428, 429, 430, 431, 432, 433, 442, 167, 168, 169, 163, 179, 172, 173}), socket=41, families=SOCKET_FAMILIES),
               SyscallTable(arch=0x40000003, whole=True)),
    "aarch64": (SyscallTable(arch=0xC00000B7, refused=frozenset({
                    117, 270, 271, 280, 241, 219, 217, 218, 282, 40, 39, 41, 51, 97, 268, 104, 294, 105, 273, 106, 265,
                    425, 426, 427, 428, 429, 430, 431, 432, 433, 442, 224, 225, 142, 89, 60}), socket=198, families=SOCKET_FAMILIES),
                SyscallTable(arch=0x40000028, whole=True)),
}
#: The whole environment bubblewrap starts with under a given environment (`Fence.environment`): nothing the loader obeys.
BWRAP_ENVIRONMENT = {"PATH": "/usr/bin:/bin"}
#: The argument bubblewrap's `--seccomp` gets in `Fence.command`: `Outer.run` puts there the descriptor it loads the filter from.
SECCOMP_FD = "{seccomp}"
#: Inside a confinement: the MCP client end Codex starts, carrying its stdio to the server the
#: confinement's parent runs outside (`python -I -c RELAY <port>`).
RELAY = r"""
import socket, sys, threading
link = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
def up():
    while data := sys.stdin.buffer.read1(65536):
        link.sendall(data)
    link.shutdown(socket.SHUT_WR)
threading.Thread(target=up, daemon=True).start()
while data := link.recv(65536):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
"""
#: The relay's port in the argv a confinement starts: the one argument starting with `RelayedServer.key` holds it.
RELAY_PORT = "{relay}"


def confinement_refusal() -> str | None:
    """Why this PC cannot confine a run itself (`Confinement`); None when it can."""
    if (abi := landlock_abi()) < _CONFINE_ABI:
        return f"this kernel's Landlock (ABI {abi}) cannot confine writes: Linux 6.2 or later is needed"
    if platform.machine() not in _SYSCALLS:
        return f"Galaius has no socket filter for {platform.machine()} processors"
    return None


def _filter(tables: tuple[SyscallTable, ...], *, closed: bool) -> bytes:
    """The seccomp program (classic BPF, `struct sock_filter` after another) refusing with EACCES what `tables` name;
    an audit arch in none of them refused whole when `closed`, else allowed."""
    code: list[tuple[int, str | int, str | int, int]] = []  # (opcode, jump if true, if false, k): a str jump names a label
    labels: dict[str, int] = {}
    for index, table in enumerate(tables):
        labels[f"arch{index}"] = len(code)
        code += [(0x20, 0, 0, 4), (0x15, 0, f"arch{index + 1}", table.arch)]  # A = arch; else next
        if table.whole:
            code.append((0x06, 0, 0, _SECCOMP_DENY))
            continue
        code.append((0x20, 0, 0, 0))  # A = nr
        if table.x32 is not None:
            code.append((0x35, "deny", 0, table.x32))
        code += [(0x15, "deny", 0, number) for number in sorted(table.refused)]
        for number in sorted(table.sockets):
            code += [(0x15, 0, "allow", number), (0x20, 0, 0, 16), (0x15, "deny", "allow", 1)]  # args[0] low word == AF_UNIX
        if table.socket is not None:  # socket(): args[0] low word one of `families`, else refused
            code += [(0x15, 0, "allow", table.socket), (0x20, 0, 0, 16), *((0x15, "allow", 0, family) for family in sorted(table.families)),
                     (0x06, 0, 0, _SECCOMP_DENY)]
        code.append((0x06, 0, 0, _SECCOMP_ALLOW))
    labels[f"arch{len(tables)}"] = len(code)
    code.append((0x06, 0, 0, _SECCOMP_DENY if closed else _SECCOMP_ALLOW))
    labels["allow"] = len(code)
    code.append((0x06, 0, 0, _SECCOMP_ALLOW))
    labels["deny"] = len(code)
    code.append((0x06, 0, 0, _SECCOMP_DENY))

    def jump(target: str | int, at: int) -> int:
        return labels[target] - at - 1 if isinstance(target, str) else target
    return b"".join(struct.pack("HBBI", op, jump(true, at), jump(false, at), k) for at, (op, true, false, k) in enumerate(code))


def _seccomp_file(program: bytes) -> int:
    """A descriptor reading `program` to its end, for bubblewrap's `--seccomp` (it loads the filter on the sandboxed
    process itself, after building the view): a pipe, its writing end closed (a filter is far below a pipe's buffer)."""
    reading, writing = os.pipe()
    with os.fdopen(writing, "wb") as end:
        end.write(program)
    return reading


def seccomp_self() -> None:
    """This process and all it starts make no UNIX socket and no io_uring (`_SYSCALLS`)."""
    program = _filter(_SYSCALLS[platform.machine()], closed=False)
    filters = ctypes.create_string_buffer(program, len(program))
    fprog = struct.pack("HxxxxxxP", len(program) // 8, ctypes.addressof(filters))
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0) != 0 or libc.prctl(_SET_SECCOMP, _SECCOMP_FILTER, ctypes.create_string_buffer(fprog, len(fprog)), 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "the socket filter could not be applied")


class SignIn(BaseModel):
    """A CLI's sign-in file among a confinement's copies, and the keys naming its account in it."""
    model_config = ConfigDict(frozen=True)
    file: str
    account: tuple[str, ...]

    def account_of(self, content: bytes) -> str | None:
        try:
            value = json.loads(content)
            for key in self.account:
                value = value[key]
        except (ValueError, KeyError, TypeError):
            return None
        return value if isinstance(value, str) and value else None


class RelayedServer(BaseModel):
    """The MCP server a confinement runs outside (its argv, the variables it gets on top of the
    run's), its client end named by the config argument starting with `key` (`RELAY_PORT` in it);
    `switch`: the TOML table in the CLI's settings whose `enabled = false` means no server at all."""
    model_config = ConfigDict(frozen=True)
    argv: tuple[str, ...]
    env: dict[str, str] = Field(default_factory=dict)
    key: str
    switch: tuple[str, ...]


class Confinement(BaseModel):
    """A CLI run on a PC that refuses it a user namespace (no bubblewrap, so its own sandbox cannot
    start), confined by Galaius instead, without root: the CLI and every command it runs write only
    in the start folder (`write_start`), the temporary folders and a private home folder for its
    state; read everywhere; network on; no UNIX socket made (seccomp), no signal or abstract socket
    reaching a process outside (Landlock scopes, Linux 6.12+). Its MCP server (`relayed`) runs
    outside, in the confinement's parent, reached through `RELAY` on its first connection only, made
    within `RELAY_WAIT` (the CLI starts its MCP servers before any command runs).

    The private home (`home_variable`, a folder fresh at each turn): `shared` names of the CLI's
    login folder read-only, `copied` ones copied in (the sign-in written back after the turn when
    the CLI refreshed it for the same account and nothing changed it meanwhile), `sessions` the
    login folder's own (writable: the run's conversation stays where its readers look).
    Residual, stated: `.git` and editor settings in the start folder stay writable; the login
    folder's sessions too."""

    model_config = ConfigDict(frozen=True)
    write_start: bool
    home_variable: str
    default_home: str
    shared: tuple[str, ...] = ()
    copied: tuple[str, ...] = ()
    sessions: tuple[str, ...] = ()
    signin: SignIn | None = None
    relayed: RelayedServer | None = None
    #: Folders writable in every confinement besides the start folder (those present).
    TEMPORARY: ClassVar[tuple[str, ...]] = ("/tmp", "/var/tmp", "/dev/shm")
    DEVICES: ClassVar[tuple[str, ...]] = ("/dev/null", "/dev/zero", "/dev/full", "/dev/tty", "/dev/ptmx", "/dev/pts")
    RELAY_WAIT: ClassVar[float] = 30.0

    @model_validator(mode="after")
    def _signin_is_copied(self) -> Self:
        if self.signin is not None and self.signin.file not in self.copied:
            raise ValueError(f"the sign-in file {self.signin.file} must be among the copied ones")
        return self

    def command(self, argv: list[str]) -> list[str]:
        """`argv` started inside this confinement."""
        return [*PACKAGE, Fence.MODULE, "confine", self.model_dump_json(), "--", *argv]

    def _home(self, login: Path, private: Path) -> bytes | None:
        """Fill `private` from `login`; the sign-in file's content as copied (None: none)."""
        for name in self.shared:
            if (login / name).exists():
                (private / name).symlink_to(login / name)
        for name in self.sessions:
            (login / name).mkdir(mode=0o700, parents=True, exist_ok=True)
            (private / name).symlink_to(login / name)
        signed = None
        for name in self.copied:
            if (login / name).is_file():
                content = (login / name).read_bytes()
                (private / name).write_bytes(content)
                (private / name).chmod(0o600)
                signed = content if self.signin is not None and name == self.signin.file else signed
        return signed

    def _write_back(self, login: Path, private: Path, before: bytes) -> None:
        """The sign-in the CLI refreshed inside, back in its login folder: same account, valid, and
        the login folder's copy untouched meanwhile (another session's refresh is never overwritten)."""
        try:
            after, current = (private / self.signin.file).read_bytes(), (login / self.signin.file).read_bytes()
        except OSError:
            return
        account = self.signin.account_of(after)
        if after == before or current != before or account is None or account != self.signin.account_of(before):
            return
        handle, staged = tempfile.mkstemp(prefix=f".{self.signin.file}.", dir=login)
        with os.fdopen(handle, "wb") as staging:
            staging.write(after)
        replace_held_open(Path(staged), login / self.signin.file)

    def _serves(self, private: Path) -> bool:
        """Whether the CLI will start the relayed server: not when none is relayed or any of its
        settings switch it off (its own, a project's `.<home>/config.toml` in the start folder or
        above): a listener nobody takes would wait for a command inside."""
        if self.relayed is None:
            return False
        folder = Path(self.default_home).name
        for settings in (private / "config.toml", *(above / folder / "config.toml" for above in (Path.cwd(), *Path.cwd().parents))):
            try:
                table = tomllib.loads(settings.read_text(encoding="utf-8")) if settings.is_file() else {}
            except (OSError, ValueError):
                continue  # the CLI refuses unreadable settings itself
            for key in self.relayed.switch:
                table = table.get(key) if isinstance(table, dict) else None
            if isinstance(table, dict) and table.get("enabled") is False:
                return False
        return True

    def run(self, argv: list[str]) -> int:
        """Outside: the private home, the relayed MCP server, the confined child (signals passed
        on), the sign-in written back; the child's exit code."""
        login = Path(os.environ.get(self.home_variable) or Path.home() / self.default_home)
        homes = UserPaths.agents() / "confined"
        homes.mkdir(mode=0o700, parents=True, exist_ok=True)
        for stale in homes.iterdir():  # a turn killed outright (its run moved to another model) leaves its own
            if not Path(f"/proc/{stale.name.split('.')[1] if stale.name.count('.') == 2 else 0}").exists():
                shutil.rmtree(stale, ignore_errors=True)
        private = Path(tempfile.mkdtemp(prefix=f"{os.environ.get('GALAIUS_RUN_ID', 'run')}.{os.getpid()}.", dir=homes))
        listener: socket.socket | None = None
        servers: list[subprocess.Popen] = []
        try:
            signed = self._home(login, private)
            if self._serves(private):
                listener = socket.create_server(("127.0.0.1", 0))
                port, key = str(listener.getsockname()[1]), self.relayed.key
                end = argv.index("--") if "--" in argv else len(argv)
                argv = [part.replace(RELAY_PORT, port) if at < end and part.startswith(key) else part for at, part in enumerate(argv)]
            env = {name: value for name, value in os.environ.items() if name not in UNSET}
            env |= {self.home_variable: str(private), "XDG_CACHE_HOME": str(private / ".cache"), "npm_config_cache": str(private / ".npm")}
            writable = [Path.cwd()] if self.write_start else []
            writable += [private, *(login / name for name in self.sessions), *map(Path, self.TEMPORARY), *map(Path, self.DEVICES)]
            # No thread runs yet: the relay's starts after the child exists.
            child = subprocess.Popen(argv, env=env, preexec_fn=lambda: _confine_child(writable))
            for number in platform_signals("SIGTERM", "SIGINT", "SIGHUP"):
                signal.signal(number, lambda received, _frame: child.send_signal(received))
            if listener is not None:
                threading.Thread(target=self._serve, args=(listener, servers), daemon=True).start()
            code = child.wait()
            if signed is not None:
                self._write_back(login, private, signed)
            return code
        finally:
            if listener is not None:
                listener.close()
            for server in servers:
                server.terminate()
            shutil.rmtree(private, ignore_errors=True)

    def _serve(self, listener: socket.socket, servers: list[subprocess.Popen]) -> None:
        """The relayed server on the listener's first connection within `RELAY_WAIT`, then no more:
        a command inside never reaches it."""
        listener.settimeout(self.RELAY_WAIT)
        try:
            link, _ = listener.accept()
        except OSError:
            return
        finally:
            listener.close()
        with link:
            servers.append(subprocess.Popen(list(self.relayed.argv), stdin=link, stdout=link, stderr=subprocess.DEVNULL, env=os.environ | self.relayed.env))


def _confine_child(writable: list[Path]) -> None:
    """In the confined child, before its exec: Landlock over `writable`, then the socket filter. A
    refusal is written out whole first (Python reports only that the child's setup failed)."""
    try:
        landlock_self(_WRITES, writable, _SCOPES if landlock_abi() >= _SCOPE_ABI else 0)
        seccomp_self()
    except OSError as error:
        os.write(2, f"galaius confinement: {error}\n".encode())
        raise


#: How long the fence's trial run gets, then its second try when the first did not end: a loaded PC answers late.
_TRIAL_SECONDS = (20, 40)


class FenceTrialUnanswered(RuntimeError):
    """The fence's trial run ended in none of its tries (a PC too loaded): it says nothing of whether the fence can be built."""


@functools.cache
def available() -> tuple[bool, str]:
    """(this PC can build the fence, why not): Linux, bubblewrap installed, Landlock scopes, and
    one trial run succeeding (user namespaces may be blocked by the system's policy). A trial that ends in neither of its
    two tries raises `FenceTrialUnanswered`: it says nothing of the fence, so it is never read as « cannot be built »."""
    if not sys.platform.startswith("linux"):
        return False, f"the agent fence needs Linux (bubblewrap and Landlock); on {sys.platform} agents are not fenced yet"
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        return False, "bubblewrap (bwrap) is not installed: install it to fence agents"
    if refusal := userns_refusal(bwrap):
        return False, refusal
    if (abi := landlock_abi()) < _SCOPE_ABI:
        return False, f"this kernel's Landlock (ABI {abi}) cannot scope sockets and signals: Linux 6.12 or later is needed"
    command = Outer().command([bwrap, "--unshare-user", "--unshare-pid", "--unshare-net", "--die-with-parent", "--ro-bind", "/", "/", "true"])
    for patience in _TRIAL_SECONDS:
        try:
            trial = subprocess.run(command, capture_output=True, text=True, timeout=patience, check=False)
            break
        except subprocess.TimeoutExpired as slow:
            if patience == _TRIAL_SECONDS[-1]:
                raise FenceTrialUnanswered("this PC is too busy to check that it can isolate a run (its trial did not end in time): ask again in a minute") from slow
    if trial.returncode != 0:
        return False, f"bubblewrap cannot start here: {(trial.stderr.strip().splitlines() or ['exit ' + str(trial.returncode)])[-1][:200]}"
    return True, ""


if __name__ == "__main__":
    mode, *rest = sys.argv[1:]
    if mode == "confine" and len(rest) >= 3 and rest[1] == "--":
        raise SystemExit(Confinement.model_validate_json(rest[0]).run(rest[2:]))
    if mode != "outer" or len(rest) < 2 or rest[1] != "--":
        raise SystemExit("usage: python -m galaius.isolation.fence outer <outer json> -- <bwrap argv> | confine <confinement json> -- <argv>")
    raise SystemExit(Outer.model_validate_json(rest[0]).run(rest[2:]))
