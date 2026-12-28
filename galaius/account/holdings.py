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
Dropped (`DROPPED`), each made or asked again when next needed: the screen's switch (turned on for the account
before), the link's seal, the keys of placed runs, the tools and catalog its company served, the app's language, the error
reports waiting for its yes.
Stopped: its web runs at work, whose tools would act for the next account, and the spawns they left waiting in line. Whatever
one of its web runs still waits for (a message, its agents' reports, a resume after a cut) starts no turn while another account
is here (`others`, asked where every turn, waiting spawn and new run starts); the conversation search finds none of them.
Taken back: what its web runs wrote to an editor session that had not read it. A file receipt (`RunFiles.hand_over`) names the
computer's id: it counts for every id this computer had for the same account (`linked_as`), for no other's.
Kept, granting no account anything: the server's address, this computer's own screen key, its owner's local refusals (paused,
placed runs off), the logs read on this computer only, the run records and their queues (a web request reaches them through the
list above), the instructions installed for the coding agents (the next account's replace them) and those agents' own sign-in,
which is this computer's user's.

The line this draws is between accounts on the web. Whoever uses this computer as the same system user, an agent running unfenced
included, reads that user's files, these with them: two people are kept apart on one computer by two system users."""

import logging
import os
import shutil
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from galaius.host.file_lock import lock_beside
from galaius.host.kept_file import FileGone, KeptFile
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES

if TYPE_CHECKING:
    from galaius.machine.connection.config import MachineConfig

logger = logging.getLogger(__name__)

#: How the session a web run is recorded under starts; the id this computer was enrolled as then follows (`MachineAgents.web_session`).
WEB_SESSION = "web-"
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
    #: Ids only its runs here name: nothing recorded whose they were, so what they started is closed to every other account
    #: (`AccountHoldings.others`) and a file handed over under one is given to nobody (`linked_as`).
    unrecorded: tuple[UUID, ...] = ()
    #: What is closed to every other account, each `<kind>/<name>`; its own while it is the current one.
    closed: tuple[str, ...] = ()

    def started(self, machine_id: str) -> bool:
        """Whether the web runs started under `machine_id` are its own."""
        return machine_id in map(str, (*self.machines, *self.unrecorded))

    def same(self, server: str, workspace_id: UUID, approved_by: str | None) -> bool:
        return (bool(self.approved_by) and bool(approved_by) and self.approved_by.casefold() == approved_by.casefold()
                and (self.server, self.workspace_id) == (server, workspace_id))


class AccountRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    #: The account this computer works for; None: signed out.
    current: UUID | None = None
    accounts: tuple[KeptAccount, ...] = ()
    #: The current account is being left: nothing of it starts from here on, though it is not all put away yet.
    leaving: bool = False

    @property
    def held(self) -> KeptAccount | None:
        return next((account for account in self.accounts if account.id == self.current), None)

    def claims(self, machine_id: str) -> bool:
        """Whether the runs started under `machine_id` are an account's on record."""
        return any(account.started(machine_id) for account in self.accounts)

    def including(self, account: KeptAccount, *, current: bool, leaving: bool = False) -> "AccountRecord":
        return AccountRecord(current=account.id if current else None, leaving=leaving, accounts=(*(kept for kept in self.accounts if kept.id != account.id), account))


class AccountHoldings:
    """The record and the members it governs, for the link whose machine file is in `folder` (this user's when None)."""

    SET_ASIDE: ClassVar[tuple[str, ...]] = ("machine-agent-runs.json", "machine-agent-runs.older.json", "screen-passkeys.json", "functions.json")
    DROPPED: ClassVar[tuple[str, ...]] = ("screen.json", "peer-seal", "peer-keys.json", "mcp-gateway-tools.json", "mcp-given-tools", "app-language", "error-reports")
    #: Members only an account's pages make: one found with no account on record was left by an account an older galaius signed out.
    TRACES: ClassVar[tuple[str, ...]] = ("machine-agent-runs.json", "machine-workspaces.json", "screen-passkeys.json")

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or UserPaths.config()

    @property
    def path(self) -> Path:
        return self.folder / "machine-accounts.json"

    @property
    def _file(self) -> KeptFile:
        return KeptFile(path=self.path, without="which projects, conversations and logins here are another account's is not known, so none of them opens",
                        again="Put the file back. Without it, everything kept here counts as the signed-in account's: only if no other account was ever used here, delete {mark} too.")

    def read(self) -> AccountRecord | None:
        """The record; None before the first (a computer an older galaius signed in). One that does not read, or is gone,
        raises: what it closes is never guessed open."""
        try:
            text = self._file.read_text()
            return None if text is None else AccountRecord.model_validate_json(text)
        except FileGone:
            raise
        except ValueError as error:
            raise ValueError(f"the record of the accounts this computer worked for cannot be read ({self.path})") from error

    def closed(self, kind: Closed) -> frozenset[str]:
        """The names of `kind` here kept for another account than the current one."""
        record = self.read() or AccountRecord()
        return frozenset(name.removeprefix(f"{kind}/") for account in record.accounts if account.id != record.current
                         for name in account.closed if name.startswith(f"{kind}/"))

    def linked_as(self, machine_id: UUID) -> tuple[UUID, ...]:
        """Every id this computer had for the account it is enrolled for as `machine_id`; that one alone when it is not the current account's."""
        held = (self.read() or AccountRecord()).held
        return held.machines if held is not None and machine_id in held.machines else (machine_id,)

    def closed_projects(self) -> frozenset[tuple[int, int] | Path]:
        """The project folders kept for another account, each by what the file system knows it as, however its name is written;
        one that is gone, by its path."""
        folders = (UserPaths.projects() / name for name in self.closed("projects"))
        return frozenset(self._identity(folder) or folder.resolve() for folder in folders)

    @classmethod
    def within(cls, folder: Path, closed: frozenset[tuple[int, int] | Path]) -> bool:
        """Whether `folder` is one of `closed` (`closed_projects`) or lies in one."""
        return bool(closed) and any(each in closed or cls._identity(each) in closed for each in (folder, *folder.parents))

    @staticmethod
    def _identity(folder: Path) -> tuple[int, int] | None:
        try:
            found = os.stat(folder)
        except OSError:
            return None
        return found.st_dev, found.st_ino

    def others(self, session_id: str | None) -> bool:
        """Whether session `session_id` is one of the web's (`WEB_SESSION`) for another account than the one this computer works
        for: nothing recorded under it starts, resumes or is found here. A record that does not read says so of every one."""
        if not (session_id or "").startswith(WEB_SESSION):
            return False
        machine_id = session_id.removeprefix(WEB_SESSION)
        try:
            if (record := self.read()) is None:
                return False
        except (OSError, ValueError) as error:
            logger.warning("web run held: %s", error)
            return True
        if record.leaving:
            return True
        if record.held is not None and record.held.started(machine_id):
            return False
        # An older galaius signed this computer in since, and wrote no record: its machine file says for whom it works.
        return record.claims(machine_id) or machine_id != self._enrolled_as()

    def _enrolled_as(self) -> str | None:
        machine = self._machine()
        return None if machine is None else str(machine.machine_id)

    def _machine(self) -> "MachineConfig | None":
        """What the machine file says; None: there is none, or one an older or another user's galaius wrote."""
        from galaius.machine.connection.store import MachineFile   # circular: it joins here
        try:
            return MachineFile.read(self.folder / "machine.json")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def shared(self) -> bool:
        """Whether something here may be another account's: not on a computer that only ever worked for the one it is signed in to."""
        record = self.read()
        return record is not None and (record.leaving or record.held is None or len(record.accounts) > 1)

    # ---- signing in and out ----------------------------------------------------------------

    def join(self, server: str, workspace_id: UUID, machine_id: UUID, approved_by: str | None = None) -> None:
        """This computer enrolled as `machine_id` for that account, called before its machine file is written: what another
        account had here is left (`leave`), what this one left before is given back. The id alone says it is the same account
        only when no approver is named and the server and workspace are the same (this enrollment written again): the server
        chooses the id. OSError, ValueError: something of the other account could not be put out of reach, or the record does
        not read, so this computer must not be signed in."""
        server, approved_by = server.rstrip("/"), approved_by or None
        with self._writing():
            held = self._held()
            again = held is not None and approved_by is None and machine_id in held.machines and (held.server, held.workspace_id) == (server, workspace_id)
            if held is not None and not again and not held.same(server, workspace_id, approved_by):
                try:
                    self._leave(held)
                except (OSError, ValueError):
                    self._stay(held)
                    raise
                held = None
            record = self.read() or AccountRecord()
            account = held or next((kept for kept in record.accounts if kept.same(server, workspace_id, approved_by)), KeptAccount())
            account = account.model_copy(update={"server": server, "workspace_id": workspace_id, "approved_by": approved_by or account.approved_by,
                                                 "machines": tuple(dict.fromkeys((*account.machines, machine_id)))})
            self._write(record.including(account, current=True))
            self._give_back(account)   # again when the account is already the current one: a give-back cut short ends here

    def _give_back(self, account: KeptAccount) -> None:
        for name in self.SET_ASIDE:
            with lock_beside(self.folder / name):
                if (kept := self._aside(account) / name).exists() and not (self.folder / name).exists():
                    PRIVATE_FILES.replace(kept, self.folder / name)

    def _stay(self, account: KeptAccount) -> None:
        """Another account could not take this computer over: it goes on for `account` when it is still enrolled for it."""
        if self._enrolled_as() not in map(str, account.machines):
            return
        with suppress(OSError, ValueError):   # what refused the switch is what its caller says
            record = self.read() or AccountRecord()
            self._write(record.model_copy(update={"leaving": False}))
            self._give_back(account)

    def moved(self, server: str) -> None:
        """The account's server answers at `server` from now on: the same account, everything of it stays."""
        with self._writing():
            if (held := self._held()) is not None:
                self._write((self.read() or AccountRecord()).including(held.model_copy(update={"server": server.rstrip("/")}), current=True))

    def made(self, name: str, machine_id: UUID) -> None:
        """Project folder `name` was just made here through this computer's link as `machine_id`. For the account at work here,
        it is that account's: one of the same name kept for another was gone, and what closed it goes with it. For one that is
        leaving or has left (its link still up), it is closed like the rest of what it kept."""
        project = f"projects/{name}"
        with self._writing():
            if (record := self.read()) is None or (maker := next((kept for kept in record.accounts if machine_id in kept.machines), None)) is None:
                return
            here = maker.id == record.current and not record.leaving
            self._write(record.model_copy(update={"accounts": tuple(account.model_copy(update={"closed": (
                *(closed for closed in account.closed if closed != project), *((project,) if account.id == maker.id and not here else ()))})
                for account in record.accounts)}))

    def leave(self, approved_by: str | None = None) -> None:
        """This computer signed out: every member put out of the next account's reach. `approved_by`: the account's approver,
        when the server names it and the record does not. OSError: a member could not be; the account then stays the current
        one and the next sign-in as another starts by leaving it."""
        with self._writing():
            if (held := self._held()) is not None:
                self._leave(held if held.approved_by is not None else held.model_copy(update={"approved_by": approved_by or None}))

    def _held(self) -> KeptAccount | None:
        """The account whose members are here: the current one; else, with no record, the machine file's; else a nameless one
        when some of its members are still here (`TRACES`)."""
        record = self.read()
        if record is not None and record.held is not None:
            return record.held
        if record is None and (machine := self._machine()) is not None:
            return KeptAccount(server=machine.server_url.rstrip("/"), workspace_id=machine.workspace_id, machines=(machine.machine_id,),
                               unrecorded=tuple(known for known in self._unclaimed() if known != machine.machine_id))
        elsewhere = {name for account in (record or AccountRecord()).accounts for name in account.closed}
        traces = any((self.folder / name).exists() for name in self.TRACES if name != "machine-workspaces.json" or record is None)
        left = traces or any(name.startswith("subscriptions/") and name not in elsewhere for name in self._closable())
        return KeptAccount(unrecorded=self._unclaimed()) if left else None

    def _unclaimed(self) -> tuple[UUID, ...]:
        """The ids the web runs here were started under that no account on record had: the list that shows them is the account's
        whose members are here."""
        from galaius.agents import registry as reg   # circular: it asks `others`
        record, found = self.read() or AccountRecord(), set()
        for run in reg.list_runs():
            named = (run.session_id or "").removeprefix(WEB_SESSION)
            if named != run.session_id and not record.claims(named):
                with suppress(ValueError):
                    found.add(UUID(named))
        return tuple(sorted(found))

    def _leave(self, account: KeptAccount) -> None:
        from galaius import editor_hook
        from galaius.agents import registry as reg                        # circular: it asks `others`
        from galaius.agents.catalog.connection import CatalogConnection   # circular: its agents' modules read `closed`
        from galaius.agents.spawn_line import SpawnLine                   # circular, the same
        from galaius.machine.editors import claude_projects, inbox_beside   # circular, the same
        from galaius.machine.web_runs import WebRuns                      # circular, the same
        # Nothing of it starts from here on, then what had started is stopped: a run starting meanwhile is either on record by
        # now, and stopped, or refused as it is recorded (`registry.register`).
        if not (known := (*account.machines, *account.unrecorded)):   # a list, and no run left that names an id
            account = account.model_copy(update={"unrecorded": (known := (uuid4(),))})
        self._write((self.read() or AccountRecord()).including(account, current=True, leaving=True))
        runs = WebRuns.in_folder(self.folder)
        def withdrawn() -> bool:
            """Its runs all named, and their spawns out of the line; whether one had no name yet."""
            unnamed = runs.name_session(f"{WEB_SESSION}{known[0]}")
            SpawnLine.here().withdraw_closed()
            return unnamed
        try:
            withdrawn()
        finally:   # one that cannot be named never leaves the others at work
            alive = runs.stop_every(WEB_SESSION)
        if withdrawn():   # recorded meanwhile, its launch begun before
            alive = runs.stop_every(WEB_SESSION)
        if alive:
            raise OSError(f"still at work, though asked to stop: {', '.join(run_id[:8] for run_id in alive)}")
        editor_hook.forget(inbox_beside(claude_projects()), lambda run_id: (run := reg.get_run(run_id) if run_id else None) is None or self.others(run.session_id))
        record = self.read() or AccountRecord()
        elsewhere = {name for other in record.accounts if other.id != account.id for name in other.closed}
        account = account.model_copy(update={"closed": tuple(name for name in self._closable() if name not in elsewhere)})
        self._write(record.including(account, current=True, leaving=True))   # before anything moves: cut short, it is left again from here
        aside = PRIVATE_FILES.directory(self._aside(account))
        for name in self.SET_ASIDE:
            with lock_beside(self.folder / name):   # a writer at work on it ends before it moves, never writes it back after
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
        self._file.write_text(record.model_dump_json())

    @contextmanager
    def _writing(self) -> Iterator[None]:
        PRIVATE_FILES.directory(self.folder)
        with lock_beside(self.path):
            yield
