"""Levels per folder of this PC (`galaius_core.PlaceLevel`): what workflows, the Data screen and
agents may do in each folder, set by the PC's owner and held here, never on the server.

A folder's level is the one set on it or on its nearest parent; a folder nobody set is `hidden`.
Every path is walked part by part from the working directory without following a link, and each
part is checked against `NEVER_GRANTABLE` (credential and configuration stores, casefolded, per
OS) and the runner's own folders: no level opens them, whatever an ancestor's level says."""

import re
import stat
import sys
import time
from pathlib import Path
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from galaius_core import CREDENTIAL_STORES, PLACE_LEVELS, PROJECTS_ROOT, CredentialStores, LentPlaces, MachinePlace, MachinePlaceEntry, PlaceLevel, WorkspaceName

from galaius.account.holdings import AccountHoldings
from galaius.host.pinned_directory import PinnedDirectory

#: One project folder's name, as the web names them (`WorkspaceName`).
PROJECT_NAME: TypeAdapter[str] = TypeAdapter(WorkspaceName)
LEVEL_RANK: dict[PlaceLevel, int] = {level: rank for rank, level in enumerate(PLACE_LEVELS)}
#: Levels whose folder a workflow step or an agent writes in place.
IN_PLACE_WRITES: frozenset[PlaceLevel] = frozenset({"sandbox", "write"})
#: The folder offered as the first sandbox ("a folder where it can do things").
SUGGESTED_SANDBOX = "galaius/fichiers"
#: Files an agent or an editor starting in a folder obeys: a workflow never writes them in place
#:; a review shows them to the owner first.
INSTRUCTION_NAMES = frozenset({"claude.md", "agents.md", "gemini.md", "copilot-instructions.md"})
#: Characters no reachable name holds: Windows streams / separators, trailing dots or spaces.
FORBIDDEN = re.compile(r"[:\\]|[. ]$")


class NeverGrantable(CredentialStores):
    """Credential, configuration and startup stores no level opens: the credential stores wherever they appear on a
    path (`secret`: the fence, a copy to another PC, the levels and a project files view read the same list), `home`
    folders beneath the home folder per platform (`sys.platform` prefix). For a level every hidden (dot) name is
    refused too, which covers `.config` and `.local` on every OS."""

    home: dict[str, tuple[str, ...]]

    def refusal(self, parts: tuple[str, ...], below_home: tuple[str, ...] | None, platform: str = sys.platform) -> str | None:
        """Why `parts` (walked from the working directory; `below_home`: the same folder relative to
        the home folder, None when outside it) may never be opened, or None."""
        for part in parts:
            if part.startswith("."):
                return f"{part}: hidden files and folders are never opened"
            if self.secret(part):
                return f"{part}: credential stores are never opened"
        if below_home:
            joined = "/".join(part.casefold() for part in below_home)
            for prefix in next((paths for key, paths in self.home.items() if platform.startswith(key)), ()):
                if joined == prefix or joined.startswith(prefix + "/"):
                    return f"{prefix}: this system's credential and startup stores are never opened"
        return None


NEVER_GRANTABLE = NeverGrantable(
    home={
        "darwin": ("library/keychains", "library/launchagents", "library/cookies", "library/mail", "library/messages", "library/safari",
                   "library/group containers", "library/containers", "library/application support/google/chrome",
                   "library/application support/firefox", "library/application support/1password", "library/application support/bitwarden",
                   "library/application support/microsoft edge", "library/application support/bravesoftware", "bin"),
        # AppData holds browser profiles, saved credentials and Start Menu\Programs\Startup; the
        # PowerShell profiles run at every shell start (Documents may sit in OneDrive).
        "win32": ("appdata", "ntuser.dat", *(f"{documents}/{shell}" for documents in ("documents", "onedrive/documents") for shell in ("windowspowershell", "powershell"))),
        # Snap applications keep their profiles (browsers, password managers) here; ~/bin is on PATH.
        "linux": ("snap", "bin"),
    },
    **dict(CREDENTIAL_STORES),
)
#: Folders never walked or copied (dependencies, build output, caches): rebuilt where needed, never the project's own.
DEPENDENCY_FOLDERS = frozenset({"node_modules", ".venv", "venv", "__pycache__", ".cache", "target", "dist", "build", ".next", ".tox", ".mypy_cache", ".gradle",
                                ".pytest_cache", "site-packages"})


def split(path: str) -> tuple[str, ...]:
    """"a/b" -> ("a", "b"); "" -> (); refuses absolute, relative ('.', '..'), empty and Windows parts."""
    if not path:
        return ()
    if path.startswith("/") or "\\" in path:
        raise PermissionError("a place is a folder relative to the working directory")
    parts = tuple(path.split("/"))
    if any(not part or part in {".", ".."} or ":" in part for part in parts):
        raise PermissionError(f"{path}: empty, '.', '..' and ':' parts are never reachable")
    return parts


class PlaceMap(BaseModel):
    """The owner's levels over one working directory, as every reader here applies them."""

    model_config = ConfigDict(frozen=True)
    working_directory: Path
    levels: dict[str, PlaceLevel] = Field(default_factory=dict)
    #: The runner's own folders (settings, installed runtimes, data): never opened.
    internal: tuple[Path, ...] = ()
    #: The projects kept for another account of this computer (`AccountHoldings.closed_projects`): as closed, however their name is written.
    others: frozenset[tuple[int, int] | Path] = frozenset()
    #: The projects folder (`UserPaths.projects`, `~/.galaius/projects`; `ConnectionConfig.projects_root`: a plain folder,
    #: resolved). The ONE place inside galaius's hidden folder whose projects stay reachable when the working directory is the
    #: home folder: a project and what is beneath it is exempt from the hidden-name and runner-folder rules, every other
    #: `.galaius` child (`config.env`, `out`, `subscriptions`, tool files, browser profiles) stays closed.
    projects: Path | None = None
    #: Names one browse page carries.
    PAGE: ClassVar[int] = 200
    #: Deepest folder a browse reaches (parts below the working directory).
    DEPTH: ClassVar[int] = 24

    @property
    def base(self) -> Path:
        return self.working_directory.resolve()

    def level(self, parts: tuple[str, ...]) -> PlaceLevel:
        """The level set on `parts` or on its nearest parent; `hidden` where none is."""
        for depth in range(len(parts), 0, -1):
            found = self.levels.get("/".join(parts[:depth]))
            if found is not None:
                return found
        return "hidden"

    def place_of(self, parts: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
        """The folder whose level `parts` takes (its path) and `parts` below it; ("", parts) when none."""
        for depth in range(len(parts), 0, -1):
            if "/".join(parts[:depth]) in self.levels:
                return "/".join(parts[:depth]), parts[depth:]
        return "", parts

    def inherited(self, parts: tuple[str, ...]) -> PlaceLevel:
        """The level `parts` would have with nothing set on it."""
        return self.level(parts[:-1]) if parts else "hidden"

    def lent(self, loan: LentPlaces) -> Self:
        """This map as a member's run reads it: the levels set on a folder lent him or beneath it, nothing else; a lent folder
        taking its level from one around it has it set on itself. A loan never opens more than its owner's levels do. The
        projects folder takes no level: a project is opened by its own run (`FenceSpec.project`). Lent to read, a folder is read at most:
        one its owner reviews needs no working copy."""
        most = LEVEL_RANK["read" if loan.level == "read_only" else PLACE_LEVELS[-1]]
        levels = {path: "read" if LEVEL_RANK[level] > most else level for path, level in self.levels.items()}
        capped = self.model_copy(update={"levels": levels})
        if loan.every:
            return capped
        roots = [split(root) for root in loan.roots if root != PROJECTS_ROOT]
        around = {"/".join(root): level for root in roots if (level := capped.level(root)) != "hidden"}
        beneath = {path: level for path, level in levels.items() if any(split(path)[:len(root)] == root for root in roots)}
        return self.model_copy(update={"levels": around | beneath})

    def below_projects(self, target: Path) -> tuple[str, ...] | None:
        """`target`'s names beneath one project folder of `projects` (the project's own name first), None when it is not
        there: spelled below it with no `..` and reached there for real (every link followed), never the folder itself."""
        if self.projects is None or not target.is_relative_to(self.projects) or target == self.projects:
            return None
        names = target.relative_to(self.projects).parts
        return names if ".." not in names and target.resolve().is_relative_to(self.projects.resolve()) else None

    def _in_internal(self, target: Path, *, encloses: bool) -> bool:
        """Whether `target` is in one of the runner's own folders (`encloses`: or holds one). Galaius's hidden folder, for a
        project beneath `projects`, is not one: the folders inside it that are stay closed."""
        exempt = self.below_projects(target) is not None
        return AccountHoldings.within(target, self.others) or any((target == folder or target.is_relative_to(folder) or (encloses and folder.is_relative_to(target)))
                   for folder in self.internal if not (exempt and self.projects is not None and folder in self.projects.parents))

    @staticmethod
    def project_place(place: str) -> bool:
        """Whether `place` (a review's) names a project folder (`PROJECTS_ROOT/<name>`), never a path of the working directory."""
        return place.startswith(PROJECTS_ROOT + "/")

    def review_folder(self, place: str) -> Path:
        """The folder a review held at `place` reads and writes: a project's below `projects`, any other place below the
        working directory. PermissionError when it is a link or a file, or in the runner's own folders (a path kept from
        an earlier working directory never lands in `~/dev/.galaius`)."""
        if self.project_place(place):
            name = place[len(PROJECTS_ROOT) + 1:]
            try:
                PROJECT_NAME.validate_python(name)   # one project folder's name, as the web names them
            except ValueError:
                raise PermissionError(f"{place}: no project folder of this PC") from None
            if self.projects is None:
                raise PermissionError(f"{place}: no project folder of this PC")
            folder = self.projects / name
        else:
            folder = self.base.joinpath(*split(place))
        try:
            facts = folder.lstat()
        except FileNotFoundError:
            facts = None   # a place not made yet (a review of a new folder): its parents are pinned at the write
        if (facts is not None and (not stat.S_ISDIR(facts.st_mode) or PinnedDirectory.link_like(facts))) or self._in_internal(folder.resolve(), encloses=True):
            raise PermissionError(f"{place}: a link, a file or one of this runner's own folders: nothing is read or written there")
        return folder

    def refusal(self, parts: tuple[str, ...]) -> str | None:
        """Why no level opens `parts`: a never-grantable part, a link on the way, a runner
        folder, the working directory itself. None: it may be opened."""
        if not parts:
            return "the whole working directory never takes a level; set one on a folder inside it"
        home = Path.home().resolve()
        target = self.base.joinpath(*parts)
        beneath = self.below_projects(target)   # a project's own names are checked, not the `.galaius/projects` on the way to it
        below_home = None if beneath is not None else target.relative_to(home).parts if target.is_relative_to(home) else None
        if (said := NEVER_GRANTABLE.refusal(beneath if beneath is not None else parts, below_home)) is not None:
            return said
        current = self.base
        for part in parts:
            current = current / part
            try:
                facts = current.lstat()
            except FileNotFoundError:
                break  # not made yet: nothing further on the way exists, so nothing is a link
            except OSError as error:
                return f"{'/'.join(parts)}: {error.strerror or type(error).__name__}"
            if PinnedDirectory.link_like(facts):
                return f"{current.relative_to(self.base).as_posix()} is a link: links are never followed"
        resolved = target.resolve()
        if resolved != target or self._in_internal(resolved, encloses=True):
            return "this runner's own folders (settings, runtimes, data) are never opened"
        return None

    def closed(self, target: Path) -> bool:
        """Whether a read-only view of a folder beneath an agent root leaves `target` (absolute, unresolved) out: its
        owner set it, or a folder above it, `hidden`; it lies in this runner's own folders or the home folder's
        credential and startup stores (`NEVER_GRANTABLE.home`). Names and links are the view's own to check."""
        parts = target.relative_to(self.base).parts if target.is_relative_to(self.base) else None
        if parts and (place := self.place_of(parts)[0]) and self.levels[place] == "hidden":
            return True
        if self._in_internal(target, encloses=False):
            return True
        home = Path.home().resolve()
        return target.is_relative_to(home) and NEVER_GRANTABLE.refusal((), target.relative_to(home).parts) is not None

    def web_refusal(self, parts: tuple[str, ...]) -> str | None:
        """Why the web may not open `parts` further (`refusal`, and more): only a folder strictly
        inside the home folder; the home folder itself, everything outside it and system folders
        are opened on this PC only (`galaius machine places`)."""
        if (said := self.refusal(parts)) is not None:
            return said
        home, folder = Path.home().resolve(), self.base.joinpath(*parts).resolve()
        if folder == home or not folder.is_relative_to(home):
            return "the home folder itself and folders outside it are opened only on this PC (`galaius machine places`)"
        return None

    def entries(self) -> tuple[MachinePlace, ...]:
        """Every level set here, with why it is not in force (when it is not)."""
        return tuple(MachinePlace(path=path, level=level, refused="" if level == "hidden" else self.refusal(split(path)) or "")
                     for path, level in sorted(self.levels.items()))

    def in_force(self, minimum: PlaceLevel = "see") -> dict[str, tuple[Path, PlaceLevel]]:
        """The folders set at `minimum` or later whose level is in force: path -> (folder, level)."""
        return {path: (self.base.joinpath(*split(path)), level) for path, level in sorted(self.levels.items())
                if LEVEL_RANK[level] >= LEVEL_RANK[minimum] and self.refusal(split(path)) is None}

    def reach(self, parts: tuple[str, ...]) -> PlaceLevel:
        """The level in force on `parts`: its level, or `hidden` when that is refused."""
        level = self.level(parts)
        return "hidden" if level == "hidden" or self.refusal(parts) is not None else level

    def with_level(self, path: str, level: PlaceLevel) -> dict[str, PlaceLevel]:
        """The levels after setting `path` to `level`: a level equal to the inherited one drops the
        entry; anything later than `hidden` on a folder no level may open is refused."""
        parts = split(path)
        if level != "hidden" and (said := self.refusal(parts)) is not None:
            raise PermissionError(said)
        levels = dict(self.levels)
        if level == self.inherited(parts):
            levels.pop(path, None)
        else:
            levels[path] = level
        if len(levels) > 256:
            raise PermissionError("a PC holds at most 256 folder levels")
        return levels

    def widens(self, path: str, level: PlaceLevel) -> bool:
        """Setting `level` on `path` opens it further than now."""
        return LEVEL_RANK[level] > LEVEL_RANK[self.level(split(path))]

    def browse(self, path: str, cursor: int, everywhere: bool = False) -> tuple[tuple[MachinePlaceEntry, ...], int | None]:
        """One page of folder names beneath `path` inside the home folder (links, hidden and
        never-grantable names left out), each with the level in force; the next cursor or None.
        `everywhere` (the PC's own `browse` switch): plain file names too, and outside the home folder."""
        parts = split(path)
        if len(parts) > self.DEPTH:
            raise PermissionError(f"browsing stops {self.DEPTH} folders deep")
        if parts and (said := self.refusal(parts)) is not None:
            raise PermissionError(said)
        home = Path.home().resolve()
        if not everywhere and not self.base.joinpath(*parts).resolve().is_relative_to(home):
            raise PermissionError("only folders inside the home folder are listed from the web; its owner lists the rest with `galaius machine browse on`")
        entries = []
        with PinnedDirectory.open(self.base, *parts) as folder:
            for name in folder.names():
                target = self.base.joinpath(*parts, name)
                if NEVER_GRANTABLE.refusal((name,), target.relative_to(home).parts if target.is_relative_to(home) else None) is not None or FORBIDDEN.search(name):
                    continue
                try:
                    facts = folder.stat(name)
                except OSError:
                    continue
                if folder.link_like(facts) or not (stat.S_ISDIR(facts.st_mode) or (everywhere and stat.S_ISREG(facts.st_mode))):
                    continue
                entries.append((name, "folder" if stat.S_ISDIR(facts.st_mode) else "file"))
        entries.sort(key=lambda item: (item[1] != "folder", item[0].casefold()))
        page = tuple(MachinePlaceEntry(name=name, kind=kind, level=self.reach((*parts, name))) for name, kind in entries[cursor:cursor + self.PAGE])
        return page, cursor + self.PAGE if cursor + self.PAGE < len(entries) else None


class BrowseBudget:
    """How many browse pages the web may read in a window: one session cannot mirror the
    whole tree quickly. Held by the runner for as long as it runs."""

    def __init__(self, pages: int = 240, window: float = 600.0) -> None:
        self.pages, self.window = pages, window
        self._taken: list[float] = []

    def take(self) -> None:
        now = time.monotonic()
        self._taken = [moment for moment in self._taken if now - moment < self.window]
        if len(self._taken) >= self.pages:
            raise PermissionError(f"browsing is limited to {self.pages} pages every {int(self.window // 60)} minutes on this PC; try again shortly")
        self._taken.append(now)
