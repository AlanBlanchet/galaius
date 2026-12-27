"""An access file that was here and is gone refuses and says why (`galaius.host.kept_file`): one row per file, through the
class that owns it. A computer that never had one works as on its first day."""

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import pytest
from galaius_core import PROJECTS_ROOT, MachineWorkspaceJob

from galaius.account.holdings import AccountHoldings
from galaius.host.kept_file import KeptFile
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.peer.switch import PeerSwitch
from galaius.machine.projects.workspaces import WorkspaceJobs
from galaius.upgrade.store import RuntimeStore


def _jobs() -> WorkspaceJobs:
    PRIVATE_FILES.directory(UserPaths.config())
    return WorkspaceJobs(path=UserPaths.config() / "machine-workspaces.json")


def _store() -> RuntimeStore:
    return RuntimeStore(root=UserPaths.data() / "runtimes")


def _peer() -> bool:
    """Its state, its absence said as the others say theirs: raised by whoever refuses with it (`MachineAgents._peer_fenced`)."""
    off = PeerSwitch.is_off()
    if lost := PeerSwitch.lost():
        assert off
        raise ValueError(lost)
    return off


class Kept(NamedTuple):
    path: Callable[[], Path]
    write: Callable[[], object]
    read: Callable[[], object]
    #: What `read` says on a computer that never had it.
    never: object


KEPT = {
    "accounts": Kept(lambda: AccountHoldings().path, lambda: AccountHoldings().join("https://pc.example", uuid4(), uuid4(), "her"), lambda: AccountHoldings().closed("projects"), frozenset()),
    "projects put here": Kept(lambda: _jobs().path, lambda: _jobs().put(MachineWorkspaceJob(id=uuid4(), root=PROJECTS_ROOT, name="offers", state="ready", source="clone", started_at=datetime.now(UTC))),
                              lambda: _jobs().read(), ()),
    "retired release keys": Kept(lambda: _store().retired_path, lambda: _store().retire({"sha256:" + "a" * 64}), lambda: _store().retired(), set()),
    "runs from other PCs": Kept(PeerSwitch.path, PeerSwitch.off, _peer, False),
}


@pytest.fixture(autouse=True)
def _installed_runtimes_of_its_own(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`UserPaths.data()` on Windows follows LOCALAPPDATA, not HOME: every test there shared one folder, and one's mark refused the next."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))


@pytest.mark.parametrize("name", KEPT)
def test_a_file_that_was_here_and_is_gone_refuses_and_names_itself(name: str) -> None:
    kept = KEPT[name]
    assert kept.read() == kept.never and not kept.path().parent.joinpath(f".{kept.path().name}.kept").exists(), "never here: as on the first day, and nothing written by asking"
    kept.write()
    kept.read()
    kept.path().unlink()
    for _ in range(2):   # refusing never makes it read as new
        with pytest.raises(ValueError, match="is gone") as refused:
            kept.read()
        assert str(kept.path()) in str(refused.value)
    assert not kept.path().exists()


@pytest.mark.parametrize("name", KEPT)
def test_one_an_earlier_galaius_wrote_counts_from_the_first_time_it_is_read(name: str) -> None:
    """The file is there with no mark beside it: read, it is his as before, byte for byte; gone after that, it refuses."""
    kept = KEPT[name]
    kept.write()
    for mark in kept.path().parent.glob(".*.kept"):
        mark.unlink()
    before = kept.path().read_bytes(), kept.path().stat().st_mtime_ns
    said = kept.read()
    assert said != kept.never or name == "accounts"
    assert (kept.path().read_bytes(), kept.path().stat().st_mtime_ns) == before
    kept.path().unlink()
    with pytest.raises(ValueError, match="is gone"):
        kept.read()


@pytest.mark.parametrize("name", KEPT)
def test_a_file_put_back_is_read_again(name: str) -> None:
    kept = KEPT[name]
    kept.write()
    said, aside = kept.read(), kept.path().with_name("aside")
    kept.path().rename(aside)
    with pytest.raises(ValueError, match="is gone"):
        kept.read()
    aside.rename(kept.path())
    assert kept.read() == said


@pytest.mark.parametrize("change", [lambda: KEPT["accounts"].write(), lambda: KEPT["projects put here"].write(), lambda: _store().retire({"sha256:" + "b" * 64})],
                         ids=["accounts", "projects put here", "retired release keys"])
def test_nothing_is_written_over_a_file_that_is_gone(change: Callable[[], object], request: pytest.FixtureRequest) -> None:
    kept = KEPT[request.node.callspec.id]
    kept.write()
    kept.path().unlink()
    with pytest.raises(ValueError, match="is gone"):
        change()
    assert not kept.path().exists()


def test_the_servers_word_turns_runs_from_other_pcs_on_again_after_the_switch_file_was_lost() -> None:
    PeerSwitch.off()
    PeerSwitch.path().unlink()
    assert PeerSwitch.is_off() and "is gone" in PeerSwitch.lost()
    PeerSwitch.on(said_by_server=False)
    assert PeerSwitch.is_off()
    PeerSwitch.on(said_by_server=True)
    assert not PeerSwitch.is_off() and not PeerSwitch.lost()


@pytest.mark.parametrize("held", ["null", "5", "{}", '"offers"', "[1]", "[null]", "{"])
def test_projects_put_here_are_a_list_or_do_not_read(held: str) -> None:
    KEPT["projects put here"].write()
    (jobs := _jobs()).path.write_text(held)
    with pytest.raises(ValueError, match="projects put here from the web cannot be read"):
        jobs.read()
    with pytest.raises(ValueError, match="cannot be read"):
        KEPT["projects put here"].write()
    assert jobs.path.read_text() == held


def test_a_switch_whose_file_became_a_link_to_nothing_stays_off() -> None:
    PeerSwitch.off()
    PeerSwitch.path().unlink()
    PeerSwitch.path().symlink_to(PeerSwitch.path().with_name("nothing"))
    assert PeerSwitch.is_off()


def test_the_servers_on_landing_while_the_switch_is_read_is_not_undone(monkeypatch: pytest.MonkeyPatch) -> None:
    PeerSwitch.off()
    PeerSwitch._file().mark.unlink()   # as an earlier galaius left it: this read lays the mark
    keep, turned_on = KeptFile.keep, threading.Thread(target=PeerSwitch.on, args=(True,))

    def on_lands(self) -> None:
        if not turned_on.ident:
            turned_on.start()
            turned_on.join(0.5)   # it lands now, or waits for this read
        keep(self)
    monkeypatch.setattr(KeptFile, "keep", on_lands)
    PeerSwitch.is_off()
    assert turned_on.ident
    turned_on.join(10)
    assert not PeerSwitch.is_off()


def test_starting_again_without_a_file_says_what_that_opens() -> None:
    """Whoever reads the refusal, an agent included, reads the consequence beside the way."""
    for name, consequence in (("accounts", "only if no other account was ever used here"), ("projects put here", "load their own agent settings"), ("retired release keys", "could be trusted again")):
        KEPT[name].write()
        KEPT[name].path().unlink()
        with pytest.raises(ValueError, match=consequence):
            KEPT[name].read()


def test_a_read_during_the_first_write_never_says_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The first write lands between a reader's look at the file and its look at the mark."""
    from galaius.host import private_files
    read, jobs = type(private_files.PRIVATE_FILES).read_text, _jobs()
    late = []

    def first_write_lands(self, path: Path) -> str:
        if not late:
            late.append(path)
            KEPT["projects put here"].write()
            raise FileNotFoundError(path)
        return read(self, path)
    monkeypatch.setattr(type(private_files.PRIVATE_FILES), "read_text", first_write_lands)
    assert [job.name for job in jobs.read()] == ["offers"] and json.loads(jobs.path.read_text())
