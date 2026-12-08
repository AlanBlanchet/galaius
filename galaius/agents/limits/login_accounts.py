"""Which account each login of this PC is, by its e-mail, as its own CLI named it (`AgentProvider.login_status`; never a token):
the run lines name a login by it, not by its digest, and a turn that waits on every login names the account this PC had and
no longer holds, the one to connect again (2026-12-03 to 12-07: his editor signed `~/.claude` into the account his other
login already was, his second account left this PC unsaid, and every run waited four days for one weekly reset).

One record per folder a login lives in (`homes`: which login it was last seen holding) and per login (`accounts`: its
account, its program, when last seen). A folder that is gone (a subscription removed) holds nothing."""

from __future__ import annotations

import functools
import time
from contextlib import suppress
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from galaius.host.atomic_file import replace_held_open
from galaius.host.paths import UserPaths

#: An account last seen here longer ago than this is no longer named as one to connect again: he let it go.
FORGOTTEN_AFTER_SECONDS = 14 * 24 * 3600
#: A sighting of the same login in the same folder is written again at most this often (every status check would rewrite it).
SEEN_AGAIN_SECONDS = 3600


class SeenAccount(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str
    #: Its e-mail as its CLI said it ("" when it names none: a held login's status).
    account: str = ""
    seen: float


class LoginAccounts(BaseModel):
    homes: dict[str, str] = Field(default_factory=dict)
    accounts: dict[str, SeenAccount] = Field(default_factory=dict)

    @staticmethod
    def path() -> Path:
        return UserPaths.agents() / "login-accounts.json"

    @classmethod
    def read(cls) -> LoginAccounts:
        with suppress(OSError, ValueError):
            return cls.model_validate_json(cls.path().read_text(encoding="utf-8"))
        return cls()

    def write(self) -> None:
        """Replaces the record in one rename; a failed write leaves the last one (the next sighting writes it again)."""
        with suppress(OSError):
            path = self.path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(self.model_dump_json(), encoding="utf-8")
            replace_held_open(tmp, path)

    def account_of(self, login: str) -> str:
        """The e-mail login digest `login` (or its 8-character start) is signed in as; "" unknown."""
        if not login:
            return ""
        return next((seen.account for digest, seen in self.accounts.items() if digest.startswith(login)), "")

    def present(self, provider: str) -> set[str]:
        """The accounts of `provider` a folder of this PC holds now, by e-mail in lower case."""
        return {seen.account.lower() for home, digest in self.homes.items()
                if (seen := self.accounts.get(digest)) is not None and seen.provider == provider and seen.account and Path(home).is_dir()}

    def gone(self, provider: str, *, now: float | None = None) -> list[SeenAccount]:
        """His accounts of `provider` seen here within `FORGOTTEN_AFTER_SECONDS` that no folder of this PC holds now, last seen first."""
        moment = time.time() if now is None else now
        here, found = self.present(provider), {}
        for seen in self.accounts.values():
            key = seen.account.lower()
            if seen.provider == provider and seen.account and key not in here and moment - seen.seen < FORGOTTEN_AFTER_SECONDS \
                    and (key not in found or found[key].seen < seen.seen):
                found[key] = seen
        return sorted(found.values(), key=lambda seen: -seen.seen)


def email_of(said: str) -> str:
    """The e-mail in a CLI's « signed in as » words (`signed_in_as`: « a@b.fr · Org »); "" when they name none."""
    return next((word for word in said.replace("·", " ").split() if "@" in word), "")


def note(provider: str, home: Path, login: str, said: str, *, now: float | None = None) -> None:
    """Folder `home` holds login `login` of `provider`, signed in as `said` (its CLI's words): kept, at most once per
    `SEEN_AGAIN_SECONDS` for the same sighting. Never raises: a record that cannot be written changes nothing."""
    if not login:
        return
    moment = time.time() if now is None else now
    with suppress(Exception):
        record, where, account = LoginAccounts.read(), str(home), email_of(said)
        last = record.accounts.get(login)
        if record.homes.get(where) == login and last is not None and last.account == (account or last.account) and moment - last.seen < SEEN_AGAIN_SECONDS:
            return
        record.homes[where] = login
        record.accounts[login] = SeenAccount(provider=provider, account=account or (last.account if last is not None else ""), seen=moment)
        record.write()


def account_in(home: Path) -> str | None:
    """The e-mail of the login folder `home` holds as last seen ("" a login naming none); None: never seen here."""
    record = LoginAccounts.read()
    if (login := record.homes.get(str(home))) is None:
        return None
    return seen.account if (seen := record.accounts.get(login)) is not None else ""


def account_of(login: str | None) -> str:
    """The e-mail of login digest `login` as last seen here; "" unknown."""
    return LoginAccounts.read().account_of(login or "")


def gone(provider: str) -> list[SeenAccount]:
    """`LoginAccounts.gone` of the record as it stands."""
    return LoginAccounts.read().gone(provider)


@functools.cache
def _record_once() -> LoginAccounts:
    return LoginAccounts.read()


def label(login: str | None) -> str:
    """How a command line names login digest `login`: its 8 first characters, then its e-mail when known here (the record
    read once per process: a command prints many rows)."""
    digest = (login or "-")[:8]
    return f"{digest} {account}" if (account := _record_once().account_of(login or "")) else digest
