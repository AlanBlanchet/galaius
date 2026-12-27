"""The tray icon drawn by the native program (`galaius-front machine tray`, `rust/front/src/tray`): this process becomes it.

Where `Config.native_machine_link` is on, this computer's icon goes with its link. The native icon becomes `python -m
galaius.machine.tray` again once a newer release is active or the settings file changed, and what draws it is decided anew here."""

import os
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from galaius.config.switches import switched
from galaius.config.user import UserConfig
from galaius.host.file_stamp import FileStamp
from galaius.host.front import answers, native_program
from galaius.machine.presence import PresenceFiles
from galaius.machine.tray.launch import TrayLauncher
from galaius.machine.tray.words import TrayWords
from galaius.upgrade.store import RuntimeStore


class NativeTray(BaseModel):
    """What the native icon is started with."""

    model_config = ConfigDict(frozen=True)
    files: Path
    words: TrayWords
    runtime: Path
    settings: Path
    again: list[str]
    start: list[str]
    stop: list[str]
    #: What asks, on this screen, whether to share it.
    screen: list[str]

    @staticmethod
    def settings_read() -> FileStamp | None:
        """Which settings file there is now: another one than the icon started with, and it starts again (`begin`)."""
        return FileStamp.at(UserConfig.PATH) if sys.platform == "linux" else None

    @staticmethod
    def again() -> None:
        """This process starts anew as the icon's own command: from the active runtime, by the settings as they are now."""
        os.execv((command := TrayLauncher.command())[0], command)

    @classmethod
    def begin(cls) -> None:
        """Before the icon loads what draws it: this process becomes the active runtime's icon when it is another one's, the native
        program where it is used; it returns when this process draws the icon itself."""
        if sys.platform != "linux":
            return
        if TrayLauncher.moved_on():
            cls.again()
        if not switched("native_machine_link") or (program := native_program()) is None or not answers(program, "machine", "tray"):
            return
        active = RuntimeStore.default().active()
        icon = cls(files=PresenceFiles.default().folder, words=TrayWords.current(), runtime=active.path, settings=UserConfig.PATH, screen=active.command(("screen", "switch")),
                   again=TrayLauncher.command(), **{action: active.command(("machine", "service", action)) for action in ("start", "stop")})
        os.execv(program, [program, "machine", "tray", icon.model_dump_json()])
