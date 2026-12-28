"""Where galaius keeps its files on this computer, as each operating system expects them: the one
owner of the XDG / Windows / macOS folder rules every other module asks."""

import os
import sys
from itertools import pairwise
from pathlib import Path, PureWindowsPath
from typing import ClassVar


class UserPaths:
    """This user's galaius folders."""

    @staticmethod
    def config() -> Path:
        """Settings and credentials (`machine.json`, `login-server`, `functions.json`)."""
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "galaius"

    @staticmethod
    def data() -> Path:
        """Installed runtimes and the installer's own uv."""
        if sys.platform == "win32":
            return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "galaius"
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "galaius"
        return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "galaius"

    @classmethod
    def services(cls) -> Path:
        """The services a person had installed on this PC: their plans, their programs, the applications they drive
        (`galaius.machine.services.store`). In no project; an agent's fence shows it empty."""
        return cls.data().resolve() / "pc-services"

    @classmethod
    def service_work(cls) -> Path:
        """The folders those services write in, one per project and service (`galaius.machine.services.work`): theirs alone."""
        return cls.data().resolve() / "pc-services-work"

    #: Where the agent registry lives when set (`agents`).
    AGENTS_OVERRIDE: ClassVar[str] = "GALAIUS_AGENTS_DIR"

    @staticmethod
    def agents() -> Path:
        """The agent registry (runs, their streams, queues, quota cooldowns): `AGENTS_OVERRIDE` when
        set (a probe or test keeps its runs out of the owner's), else `~/.galaius/out/agents`."""
        override = os.environ.get(UserPaths.AGENTS_OVERRIDE)
        return Path(override).expanduser() if override else Path.home() / ".galaius" / "out" / "agents"

    #: Where subscription folders live when set (`subscriptions`).
    SUBSCRIPTIONS_OVERRIDE: ClassVar[str] = "GALAIUS_SUBSCRIPTIONS_DIR"

    @staticmethod
    def subscriptions() -> Path:
        """One folder per coding-agent subscription signed in on this PC, each its CLI's own home
        (`galaius.agents.limits.subscriptions`): `SUBSCRIPTIONS_OVERRIDE` when set, else `~/.galaius/subscriptions`."""
        override = os.environ.get(UserPaths.SUBSCRIPTIONS_OVERRIDE)
        return Path(override).expanduser() if override else Path.home() / ".galaius" / "subscriptions"

    @staticmethod
    def projects() -> Path:
        """The folder holding the projects put on this PC from the web (`PROJECTS_ROOT` on the wire):
        `PROJECTS_DIR` of the home folder, inside galaius's hidden folder (`~/.galaius/projects`,
        `%USERPROFILE%\\.galaius\\projects` on Windows), never derived from the runner's working directory."""
        from galaius_core import PROJECTS_DIR  # noqa: PLC0415 - every contract with it, 1.1 s of processor time, and a client's relay needs folders alone

        return Path.home().resolve().joinpath(*PROJECTS_DIR.split("/"))

    @staticmethod
    def settings() -> Path:
        """The person's settings file (`UserConfig`)."""
        return Path.home() / ".galaius" / "config.env"

    @staticmethod
    def earlier_projects() -> Path:
        """Where an earlier Galaius kept the projects (`~/galaius/projects`, beside the prompt mirror): moved to `projects`
        at connect (`galaius.machine.projects.relocate`), its name never a prompt folder's (`galaius.prompts.mirror.folders`)."""
        return Path.home().resolve() / "galaius" / "projects"

    @staticmethod
    def launcher() -> Path | None:
        """Where new launches start (`~/.local/bin/galaius`); None on Windows (uv's own entry)."""
        return None if sys.platform == "win32" else Path(os.environ.get("XDG_BIN_HOME") or Path.home() / ".local" / "bin") / "galaius"


#: What a feature Galaius from the Microsoft Store leaves off says, where its owner looks for it.
STORE_OFF = "Not in Galaius from the Microsoft Store: Windows (Smart App Control) blocks the programs it would download."


def from_store() -> bool:
    """This program runs from its Microsoft Store package (Windows keeps one in `WindowsApps\\<package>`): Windows trusts
    the package's own files only, so a program it downloads and runs later is blocked (Smart App Control)."""
    if sys.platform != "win32":
        return False
    parts = [part.lower() for part in PureWindowsPath(sys.executable).parts]
    return any(part == "windowsapps" and "galaius" in package for part, package in pairwise(parts))
