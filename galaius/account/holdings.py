"""What this computer keeps for the account it works for, and what the next account signed in here may reach of it: nothing.

One record beside the machine file (`machine-accounts.json`) names each account this computer worked for and what is kept for
it. Leaving one (`AccountHoldings.leave`: `galaius logout`, or a sign-in as another account over an enrollment never signed
out) treats every member below; the same account signing in again (`join`: same server, workspace and approver) finds its own
back; any other finds it closed. An account whose approver was never said (enrolled by an older galaius, or by hand) is the
same as no other: what it left stays on this computer, closed.

Set aside, given back (`SET_ASIDE`): the runs started from the web (listed, read, messaged, stopped by that list alone) and
where each asker stands in it, the passkeys that may watch the screen, the functions its workflows may call here.
Closed where they are (`CLOSED`): the coding-agent logins signed in from its pages, the projects put here from the web and the
jobs that made them, the writes waiting for its review. They are folders a program may hold open, so none is moved.
Dropped (`DROPPED`), each made or asked again when next needed: the screen's switch (on with no passkey kept, the next
account's first one would be trusted), the link's seal, the keys of placed runs, the tools and catalog its company served, the
app's language, the error reports waiting for its yes.
Stopped: its web runs at work, whose tools would act for the next account; those a cut stopped never resume for another
(`runs_for`). A file receipt (`RunFiles.hand_over`) names the computer's id: it counts for every id this computer had for the
same account (`linked_as`), for no other's.
Kept, granting no account anything: the server's address, this computer's own screen key, its owner's local refusals (paused,
placed runs off), the logs read on this computer only, the run records (a web request reaches them through the list above)."""

import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from galaius.host.file_lock import exclusive
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES

#: What stays in place, closed to every other account: how `KeptAccount.closed` names it is `<kind>/<name>`.
Closed = Literal["subscriptions", "projects", "reviews", "jobs"]


class KeptAccount(BaseModel):
    """One account this computer worked for, and what is kept for it."""

    model_config = ConfigDict(frozen=True)
    id: UUID = Field(default_factory=uuid4)
    server: str = ""
    workspace_id: UUID | None = None
    #: Who allowed this computer in (`DeviceLoginIssued.approved_by`); None: never said, so no sign-in is known to be the same.
    approved_by: str | None = None
    #: Every id this computer was enrolled as for it.
    machines: tuple[UUID, ...] = ()
    #: What is closed to every other account, each `<kind>/<name>`; its own while it is the current one.
    closed: tuple[str, ...] = ()

    def same(self, server: str, workspace_id: UUID, approved_by: str | None) -> bool:
        return (self.approved_by is not None and approved_by is not None and self.approved_by.casefold() == approved_by.casefold()
                and (self.server, self.workspace_id) == (server, workspace_id))


class AccountRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    #: The account this computer works for; None: signed out.
    current: UUID | None = None
    accounts: tuple[KeptAccount, ...] = ()

    @property
    def held(self) -> KeptAccount | None:
        return next((account for account in self.accounts if account.id == self.current), None)

    def including(self, account: KeptAccount, *, current: bool) -> "AccountRecord":
        return AccountRecord(current=account.id if current else None, accounts=(*(kept for kept in self.accounts if kept.id != account.id), account))


class AccountHoldings:
    """The record and the members it governs, for the link whose machine file is in `folder` (this user's when None)."""

    SET_ASIDE: ClassVar[tuple[str, ...]] = ("machine-agent-runs.json", "machine-agent-runs.older.json", "screen-passkeys.json", "functions.json")
    DROPPED: ClassVar[tuple[str, ...]] = ("screen.json", "peer-seal", "peer-keys.json", "mcp-gateway-tools.json", "app-language", "error-reports")
    #: Members only an account's pages make: one found with no account on record was left by an account an older galaius signed out.
    TRACES: ClassVar[tuple[str, ...]] = ("machine-agent-runs.json", "machine-workspaces.json", "screen-passkeys.json")

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or UserPaths.config()

    @property
    def path(self) -> Path:
        return self.folder / "machine-accounts.json"

    def read(self) -> AccountRecord | None:
        """The record; None before the first (a computer an older galaius signed in). One that does not read raises: what it
        closes is never guessed open."""
        try:
            return AccountRecord.model_validate_json(PRIVATE_FILES.read_text(self.path))
        except FileNotFoundError:
            return None

    def closed(self, kind: Closed) -> frozenset[str]:
        """The names of `kind` here kept for another account than the current one."""
        record = self.read() or AccountRecord()
        return frozenset(name.removeprefix(f"{kind}/") for account in record.accounts if account.id != record.current
                         for name in account.closed if name.startswith(f"{kind}/"))

    def linked_as(self, machine_id: UUID) -> tuple[UUID, ...]:
        """Every id this computer had for the account it is enrolled for as `machine_id`; that one alone when it is not the current account's."""
        held = (self.read() or AccountRecord()).held
        return held.machines if held is not None and machine_id in held.machines else (machine_id,)

    def runs_for(self, machine_id: str) -> bool:
        """Whether a run started from the web while this computer was enrolled as `machine_id` is the current account's."""
        record = self.read()
        return record is None or (record.held is not None and machine_id in map(str, record.held.machines))

    # ---- signing in and out ----------------------------------------------------------------

    def join(self, server: str, workspace_id: UUID, machine_id: UUID, approved_by: str | None = None) -> None:
        """This computer enrolled as `machine_id` for that account, called before its machine file is written: what another
        account had here is left (`leave`), what this one left before is given back. OSError: something of the other account
        could not be put out of reach, so this computer must not be signed in."""
        server = server.rstrip("/")
        with self._writing():
            held = self._held()
            if held is not None and machine_id not in held.machines and not held.same(server, workspace_id, approved_by):
                self._leave(held)
                held = None
            record = self.read() or AccountRecord()
            account = held or next((kept for kept in record.accounts if kept.same(server, workspace_id, approved_by)), KeptAccount())
            account = account.model_copy(update={"server": server, "workspace_id": workspace_id, "approved_by": approved_by or account.approved_by,
                                                 "machines": tuple(dict.fromkeys((*account.machines, machine_id)))})
            self._write(record.including(account, current=True))
            for name in self.SET_ASIDE:   # again when the account is already the current one: a give-back cut short ends here
                if (kept := self._aside(account) / name).exists() and not (self.folder / name).exists():
                    PRIVATE_FILES.replace(kept, self.folder / name)

    def leave(self, approved_by: str | None = None) -> None:
        """This computer signed out: every member put out of the next account's reach. `approved_by`: the account's approver,
        when the server names it and the record does not. OSError: a member could not be; the account then stays the current
        one and the next sign-in as another starts by leaving it."""
        with self._writing():
            if (held := self._held()) is not None:
                self._leave(held if held.approved_by is not None else held.model_copy(update={"approved_by": approved_by}))

    def _held(self) -> KeptAccount | None:
        """The account whose members are here: the current one; else, with no record, the machine file's; else a nameless one
        when some of its members are still here (`TRACES`)."""
        record = self.read()
        if record is not None and record.held is not None:
            return record.held
        if record is None:
            from galaius.machine.connection.store import MachineFile   # circular: it joins here
            try:
                machine = MachineFile.read(self.folder / "machine.json")
                return KeptAccount(server=machine.server_url, workspace_id=machine.workspace_id, machines=(machine.machine_id,))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):   # none, or one an older or another user's galaius wrote
                pass
        elsewhere = {name for account in (record or AccountRecord()).accounts for name in account.closed}
        traces = any((self.folder / name).exists() for name in self.TRACES if name != "machine-workspaces.json" or record is None)
        return KeptAccount() if traces or any(name.startswith("subscriptions/") and name not in elsewhere for name in self._closable()) else None

    def _leave(self, account: KeptAccount) -> None:
        from galaius.agents.catalog.connection import CatalogConnection   # circular: its agents' modules read `closed`
        from galaius.machine.web_runs import WebRuns                      # circular, the same
        WebRuns.in_folder(self.folder).stop_live()
        record = self.read() or AccountRecord()
        elsewhere = {name for other in record.accounts if other.id != account.id for name in other.closed}
        account = account.model_copy(update={"closed": tuple(name for name in self._closable() if name not in elsewhere)})
        self._write(record.including(account, current=True))   # before anything moves: cut short, it is left again from here
        aside = PRIVATE_FILES.directory(self._aside(account))
        for name in self.SET_ASIDE:
            if (self.folder / name).exists():
                PRIVATE_FILES.replace(self.folder / name, aside / name)
        for name in self.DROPPED:
            if (path := self.folder / name).is_dir():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        if account.workspace_id is not None:
            CatalogConnection(endpoint=account.server, workspace_id=account.workspace_id, auth_mode="machine").forget_cache()
        self._write(record.including(account, current=False))

    def _closable(self) -> Iterator[str]:
        """Everything here that stays in place (`Closed`), whoever's it is."""
        from galaius.machine.projects.workspaces import WorkspaceJobs   # circular: its places read `closed`
        for kind, root in (("subscriptions", UserPaths.subscriptions()), ("projects", UserPaths.projects()), ("reviews", UserPaths.data() / "place-reviews")):
            if root.is_dir():
                yield from (f"{kind}/{entry.name}" for entry in sorted(root.iterdir()) if not entry.name.startswith("."))
        yield from (f"jobs/{job.id}" for job in WorkspaceJobs(path=self.folder / "machine-workspaces.json").read())

    def _aside(self, account: KeptAccount) -> Path:
        return self.folder / "signed-out" / str(account.id)

    def _write(self, record: AccountRecord) -> None:
        PRIVATE_FILES.write_text(self.path, record.model_dump_json())

    @contextmanager
    def _writing(self) -> Iterator[None]:
        PRIVATE_FILES.directory(self.folder)
        with exclusive(os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
            yield
