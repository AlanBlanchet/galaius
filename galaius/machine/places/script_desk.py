"""The folders a Script step may run files from, as their owner changes them from the web, and one script's text for him to read.

A request names ONE folder (never the whole list: two open pages would erase each other's change), applied under the machine-file lock.
Added only when it is a real folder strictly inside the home folder, no credential store, and apart from every folder agents write or
start in; checked on what the configuration would be, and nothing is saved on a refusal. Adding one runs nothing: this PC's permission
ceiling and the owner's yes to a script's exact text still stand. Removing is always allowed, but where it would open a folder to agents on a PC the web may not change. Outcomes land in `places.log`."""

import hashlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from galaius_core import (
    SCRIPT_TEXT_MAX, MachineAgentAnswer, MachineAgentRequest, MachineScriptFolder, MachineScriptText, ScriptFolderRequest, ScriptFoldersRequest,
    ScriptPlaceRefusal, ScriptPlaceRefused, ScriptTextRequest,
)

from galaius.machine.connection.files import MachineFiles
from galaius.machine.places.levels import NEVER_GRANTABLE, split

if TYPE_CHECKING:
    from galaius.machine.connection.config import MachineConfig
    from galaius.machine.connection.runner import MachineRunner


class ScriptDesk:
    """One runner's script folders."""

    def __init__(self, runner: "MachineRunner") -> None:
        self.runner = runner

    @staticmethod
    def view(config: "MachineConfig") -> tuple[MachineScriptFolder, ...]:
        base, usable = config.working_directory.resolve(), config.usable_script_roots()[0]
        names = dict.fromkeys(name for root in config.script_roots if (name := config.script_root_name(root)) is not None)
        return tuple(MachineScriptFolder(path=name, usable=base / name in usable and (base / name).is_dir()) for name in names)

    @staticmethod
    def _same(folder: Path, other: Path) -> bool:
        """The same folder, by what the system says it is: on macOS and Windows `Dev` is `dev`."""
        try:
            return folder == other or os.path.samefile(folder, other)
        except OSError:
            return False

    @classmethod
    def _overlaps(cls, folder: Path, other: Path) -> bool:
        """One is the other, or holds it."""
        return any(cls._same(part, other) for part in (folder, *folder.parents)) or any(cls._same(part, folder) for part in other.parents)

    @staticmethod
    def with_folder(config: "MachineConfig", path: str) -> "MachineConfig":
        """`config` with `path` among its script folders, or `ScriptPlaceRefused`."""
        if not config.remote_settings:
            raise ScriptPlaceRefused("web_off", "this PC takes no change from the web (`galaius machine remote on`)")
        base = config.working_directory.resolve()
        if any(name is not None and ScriptDesk._same(base / name, base.joinpath(*split(path))) for name in map(config.script_root_name, config.script_roots)):
            raise ScriptPlaceRefused("already", f"{path} is a script folder already")
        if len(config.script_roots) >= 32:
            raise ScriptPlaceRefused("full", "32 script folders at most")
        parts, places, home = split(path), config.place_map(), Path.home().resolve()
        declared = base.joinpath(*parts)
        if not declared.is_dir():
            raise ScriptPlaceRefused("gone", f"{path} is not a folder of this PC")
        if declared.resolve() == home or not declared.resolve().is_relative_to(home):
            raise ScriptPlaceRefused("outside_home", f"{path} is not inside the home folder")
        if (said := places.web_refusal(parts)) is not None:
            raise ScriptPlaceRefused("never", said)
        taken = (*config.writable_folders(places), *config.agent_roots_by_name(places).values())
        if (held := next((folder for folder in taken if ScriptDesk._overlaps(declared, folder)), None)) is not None:
            name = held.relative_to(base).as_posix() if held.is_relative_to(base) else held.name
            raise ScriptPlaceRefused(ScriptPlaceRefusal(reason="in_use", folder=name), f"agents write or start in {name}")
        changed = config.model_copy(update={"script_roots": (*config.script_roots, path)})
        if declared not in changed.usable_script_roots()[0] or changed.usable_agent_roots()[0] != config.usable_agent_roots()[0]:
            raise ScriptPlaceRefused("never", f"{path} cannot hold scripts on this PC")
        return changed

    @staticmethod
    def without_folder(config: "MachineConfig", path: str) -> "MachineConfig":
        """`config` with `path` no script folder any more, however it was written. Always allowed, but where it would open a folder to
        agents on a PC that takes no change from the web."""
        changed = config.model_copy(update={"script_roots": tuple(root for root in config.script_roots if path not in {root, config.script_root_name(root)})})
        if not config.remote_settings and changed.usable_agent_roots()[0] != config.usable_agent_roots()[0]:
            raise ScriptPlaceRefused("web_off", "removing it would let agents start there, and this PC takes no change from the web")
        return changed

    def change(self, path: str, add: bool, initiator: UUID | None) -> tuple["MachineConfig", str]:
        """The configuration after it, and the change's digest: what this PC's log and the server's audit both keep."""
        canonical = {"id": str(uuid4()), "path": path, "add": add}
        digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        entry = {"op": "script_folder", "path": path, "add": add, "method": "web", "initiator_account": str(initiator), "digest": digest}

        def changed(current: "MachineConfig") -> "MachineConfig":
            after = self.with_folder(current, path) if add else self.without_folder(current, path)
            self.view(after)  # what the page is told is read before it is saved: never saved and said to have failed
            return after

        try:
            config = self.runner.update(changed)
        except PermissionError as refusal:
            self.runner.audit("places.log", {**entry, "outcome": "refused", "reason": str(refusal)})
            raise
        self.runner.audit("places.log", {**entry, "outcome": "applied"})
        return config, digest

    @staticmethod
    def text(config: "MachineConfig", path: str, digest: str) -> MachineScriptText:
        """The file whole, exactly the bytes `digest` covers, or `ScriptPlaceRefused`: never a part of it, never another version."""
        if any(NEVER_GRANTABLE.secret(part) for part in path.split("/")):
            raise ScriptPlaceRefused("never", "a credential file is never shown")
        files = MachineFiles(config=config, area="scripts")
        try:
            target = files.inside(path)
            if target != config.working_directory.resolve().joinpath(*path.split("/")):
                raise PermissionError(f"{path}: links are never followed")   # its own name could hide a credential file's
            content = files.script_bytes(target)
        except FileNotFoundError as error:
            raise ScriptPlaceRefused("gone", f"{path} is no longer on this PC") from error
        except PermissionError as error:
            raise ScriptPlaceRefused("closed", str(error)) from error
        if hashlib.sha256(content).hexdigest() != digest:
            raise ScriptPlaceRefused("changed", f"{path} changed since it was picked")
        if len(content) > SCRIPT_TEXT_MAX:
            raise ScriptPlaceRefused("too_long", f"{path} is longer than the web shows whole")
        try:
            text = content.decode()
        except UnicodeDecodeError as error:
            raise ScriptPlaceRefused("not_text", f"{path} is not text") from error
        if "\0" in text:
            raise ScriptPlaceRefused("not_text", f"{path} is not text")
        return MachineScriptText(path=path, digest=digest, size=len(content), text=text)

    def answer(self, request: MachineAgentRequest) -> MachineAgentAnswer:
        """One web request about scripts (already checked: this machine, signed, not expired)."""
        match request:
            case ScriptFoldersRequest():
                return MachineAgentAnswer(request_id=request.id, script_folders=self.view(self.runner.load()))
            case ScriptFolderRequest():
                config, digest = self.change(request.path, request.add, request.initiator_account)
                return MachineAgentAnswer(request_id=request.id, script_folders=self.view(config), detail="applied", digest=digest)
            case ScriptTextRequest():
                return MachineAgentAnswer(request_id=request.id, script=self.text(self.runner.load(), request.path, request.digest))
        raise PermissionError(f"{request.op} is not a script request")
