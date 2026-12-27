"""The owner's switch for the runs other of his PCs place on this one: OFF can be set anywhere, ON only by the server (his web session).

A file beside the machine file: present = off. The local command `galaius machine peer off` writes it; the server's `peer_switch` message (sent when
his web session turns peer runs on) removes it. No local command turns it on, so a run placed here cannot switch itself back on: the file gone
without that message leaves it off (`KeptFile`)."""

from galaius.host.kept_file import KeptFile
from galaius.host.paths import UserPaths


class PeerSwitch:
    @staticmethod
    def path():
        return UserPaths.config() / "peer-off"

    @classmethod
    def _file(cls) -> KeptFile:
        return KeptFile(path=cls.path(), without="runs from your other PCs stay off here", again="Turn them on again for this PC on the web.")

    @classmethod
    def is_off(cls) -> bool:
        if cls.path().exists():
            cls._file().keep()
            return True
        return bool(cls.lost())

    @classmethod
    def lost(cls) -> str:
        """Why it is off with no file there: it was, and is gone; "" otherwise."""
        return str(cls._file().gone() or "")

    @classmethod
    def off(cls) -> None:
        cls.path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        cls.path().touch(mode=0o600)
        cls._file().keep()

    @classmethod
    def on(cls, said_by_server: bool) -> None:
        """Only the server's message passes True."""
        if said_by_server:
            cls._file().drop()
