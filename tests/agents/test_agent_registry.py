"""The run registry: what is running, who started it, what it cost, what it's doing now.

Two properties matter more than the rest.

**Status is DERIVED, never trusted.** A record says "running"; the process may have been killed.
Reading liveness from the pid (the same check `server_registry` uses) means a killed agent
reports as interrupted instead of spinning forever in the UI — the difference between a supervisor
and a decoration.

**The registry is a FIXED path, not debug_dir-relative.** It is cross-process IPC: the CLI
writes, the extension reads, another shell stops a run. If one process had GALAIUS_DEBUG_DIR set
and another didn't they would look in different places — exactly the metering bug 0ef5fa4 fixed,
reintroduced at the feature level. `server_registry._runtime_dir` is pinned for the same reason.
"""

import errno
import hashlib
import json
import os
import pickle
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from galaius_core import StopActor, TokenCounts
from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.limits import walk
from galaius.agents.limits import quota
from galaius.agents.transport.events import NO_REPLY, AgentEvent, Relation
from galaius.machine.connection.runs import Runs
from galaius.host.pinned_directory import DescriptorDirectory
from galaius.host.private_files import PRIVATE_FILES
from galaius.host.processes import process_exited
from tests.support import register_run
from tests.support.private_files import loosen
from tests.support.paths import TESTS


@pytest.fixture(autouse=True)
def _debug_dir_is_ignored(monkeypatch, tmp_path):
    """Prove the registry ignores GALAIUS_DEBUG_DIR — conftest already isolates HOME and
    UserConfig.PATH, so only that specific redirection has to be set up here."""
    monkeypatch.setenv("GALAIUS_DEBUG_DIR", str(tmp_path / "somewhere-else"))


@pytest.fixture
def unversioned_tmp_path(tmp_path):
    """These two cases require an actually unversioned filesystem, not a nested checkout."""
    if any((parent / marker).exists() for parent in (tmp_path, *tmp_path.parents)
           for marker in (".git", ".hg", ".svn")):
        pytest.skip("unversioned temporary-directory fixture unavailable inside an enclosing repository")
    return tmp_path


@pytest.mark.parametrize("enabled", [True, False])
def test_registry_persists_explicit_mesh_choice(enabled):
    register_run(mesh_enabled=enabled)
    assert reg.get_run("r1").mesh_enabled is enabled


def test_registry_preserves_ranked_selection_and_tool_denials():
    first = reg.LaunchCandidate(provider="fixture-a", model="top", catalog_id="example/top", rank=0)
    second = reg.LaunchCandidate(provider="fixture-b", model="next", catalog_id="example/next", rank=1)
    original = register_run(candidates=(first, second), skipped=(reg.SkippedCandidate(candidate=first, reason="unauthenticated"),),
                       denied_tools=("mcp__galaius__report_issue",))
    restored = reg.get_run("r1")
    assert restored.candidates == original.candidates
    assert restored.skipped == original.skipped
    assert restored.denied_tools == original.denied_tools
    with pytest.raises(ValueError):
        reg.AgentRun.model_validate({**original.model_dump(), "denied_tools": ["--bad"]})


def test_records_naming_the_same_candidates_share_one_copy_each():
    """2026-11-24: 14 equal ranked candidates per record were 10 of its 23 KB, held in every process that listed the runs."""
    candidate = reg.LaunchCandidate(provider="fixture-a", model="top", catalog_id="example/top", rank=0)
    register_run(candidates=(candidate,), run_id="r1")
    register_run(candidates=(candidate,), run_id="r2")
    first, second = reg.get_run("r1"), reg.get_run("r2")
    assert first.candidates[0] is second.candidates[0]


def test_a_later_listing_looks_only_at_what_moved_and_still_sees_every_change(monkeypatch):
    """2026-11-26: every listing stat-ed 38k files. A later one reads what the system says moved, nothing else."""
    register_run(run_id="r1")
    register_run(run_id="r2")
    listed = lambda: [run.run_id for run in reg._stored_records()]
    assert listed() == listed() == ["r1", "r2"]   # the second listing starts the watch
    looked, look = [], reg._stat_cached_record
    monkeypatch.setattr(reg, "_stat_cached_record", lambda path: looked.append(path.name) or look(path))
    assert listed() == ["r1", "r2"]
    if sys.platform.startswith("linux"):
        assert looked == [], "nothing moved, nothing looked at"
    register_run(run_id="r3")
    reg._update_fields("r1", {"name": "renamed"})
    assert listed() == ["r1", "r2", "r3"]
    assert reg._stored_records()[0].name == "renamed"
    if sys.platform.startswith("linux"):
        assert set(looked) == {"r1.json", "r3.json"}
    reg._record_path("r2").unlink()
    assert listed() == ["r1", "r3"]
    shutil.rmtree(reg.agents_dir())   # the folder replaced under a running poller
    register_run(run_id="r9")
    assert listed() == ["r9"]
    register_run(run_id="r10")
    assert listed() == ["r10", "r9"]


def test_a_record_cache_nobody_listed_from_is_dropped_and_listing_fills_it_again(monkeypatch):
    """2026-11-24: a dispatcher listed the runs once and held 5.4k records for its life (435 MB at rest). A run's own
    record read on every tick of its dispatcher is no listing: the cache goes once no listing came for the idle time."""
    register_run(run_id="r1")
    monkeypatch.setattr(reg, "RECORD_CACHE_IDLE_SECONDS", 0.04)
    reg._cache_trimmer = None
    assert [run.run_id for run in reg._stored_records()] == ["r1"] and reg._RECORD_CACHE
    deadline = time.monotonic() + 5
    while reg._RECORD_CACHE and time.monotonic() < deadline:
        reg.get_run("r1")   # read by its dispatcher meanwhile: not a listing, the cache still goes
        time.sleep(0.02)
    assert not reg._RECORD_CACHE
    assert [run.run_id for run in reg._stored_records()] == ["r1"] and reg._RECORD_CACHE


def _ended_run(run_id: str, **fields: Any) -> reg.AgentRun:
    return reg.save_run(reg.AgentRun(**{
        "run_id": run_id, "provider": "claude", "name": "r", "cwd": str(Path.cwd()), "started_at": 1.0, "finished_at": 2.0, "exit_code": 0, "status": "done",
        "task": "the brief " * 50, "own_task": "own", "capabilities": ["resume"], "usage": {"input": 3, "output": 4}, "tools": ["Bash"], "last": "answered", **fields}))


def _listed_afresh(monkeypatch) -> dict[str, reg.AgentRun]:
    """The records as the next process on this computer lists them."""
    monkeypatch.setattr(reg, "_LISTING", reg._Listing())
    reg._RECORD_CACHE.clear()
    return {run.run_id: run for run in reg._stored_records()}


@pytest.mark.parametrize("from_file", [False, True], ids=["read-from-records", "read-from-the-file-kept-beside-them"])
def test_a_listed_run_answers_every_field_as_its_record(monkeypatch, from_file):
    """2026-12-25: 8,120 runs held whole were 230 MB in every process that lists them. A listing keeps the light part."""
    monkeypatch.setattr(reg.KeptRuns, "WORTH", 1)
    _ended_run("long")
    _ended_run("cut", exit_code=1, status="failed", stream_digest={"source": "s", "events": True, "ending": "error", "ending_text": "limit"})
    _ended_run("bare", task="", own_task="", capabilities=[], usage={}, tools=[], last="")
    register_run(run_id="working")
    listed = _listed_afresh(monkeypatch)
    if from_file:
        if sys.platform != "win32":   # Windows keeps no such mode
            assert reg.KeptRuns.path(reg.agents_dir()).stat().st_mode & 0o777 == 0o600
        read = []
        real = reg._read_record
        monkeypatch.setattr(reg, "_read_record", lambda run_id: read.append(run_id) or real(run_id))
        listed = _listed_afresh(monkeypatch)
        assert read == ["working"], "an ended run is taken from the file"
    assert {run_id: type(run) for run_id, run in listed.items()} == {"bare": reg.KeptRun, "cut": reg.KeptRun, "long": reg.KeptRun, "working": reg.AgentRun}
    for run_id, run in listed.items():
        stored = reg.get_run(run_id)
        assert {name: getattr(run, name) for name in reg.AgentRun.model_fields} == {name: getattr(stored, name) for name in reg.AgentRun.model_fields}
        assert run == stored and stored == run and run.model_dump() == stored.model_dump() and run.model_dump_json() == stored.model_dump_json()
        assert pickle.loads(pickle.dumps(run)) == stored and dict(run) == dict(stored)
        for update in ({"name": "other"}, {"task": "other"}):
            assert run.model_copy(update=update).model_dump() == stored.model_copy(update=update).model_dump()
    assert "task" not in listed["long"].__dict__ and listed["cut"].__dict__["stream_digest"].ending_text == "limit"
    with pytest.raises(TypeError, match="read only"):
        listed["long"].name = "changed"


def test_two_listed_copies_of_a_run_are_compared_without_reading_its_record(monkeypatch):
    """The list the web asks for every few seconds compares each ended run it shows to the one it showed: each side was built whole
    again, 3 ms a run (2026-12-31). They compare as the whole runs do."""
    _ended_run("r1", task="a long task", last="done")
    kept = reg.KeptRun.of(reg.get_run("r1"))
    alike, other = kept.model_copy(update={"status": "done"}), kept.model_copy(update={"last": "else"})
    assert isinstance(kept, reg.KeptRun) and kept.whole() == alike.whole() and kept.whole() != other.whole()
    monkeypatch.setattr(reg.KeptRun, "whole", lambda self: pytest.fail("read whole"))
    assert kept == alike and kept != other


def test_a_run_read_again_is_its_reader_s_own_copy_and_its_record_s_every_change(monkeypatch):
    _ended_run("r1", last="one")
    first, reads, read = reg.get_run("r1"), [], reg._read_record
    monkeypatch.setattr(reg, "_read_record", lambda run_id: reads.append(run_id) or read(run_id))
    first.last = "changed by its reader"
    assert reg.get_run("r1").last == "one" and reads == []
    _ended_run("r1", last="two")
    reads.clear()
    assert reg.get_run("r1").last == "two" and reads == ["r1"]
    assert reg.get_run("") is None and reg.get_run("gone") is None


def test_a_kept_run_is_taken_only_for_the_record_it_was_read_from(monkeypatch):
    monkeypatch.setattr(reg.KeptRuns, "WORTH", 1)
    _ended_run("a")
    _ended_run("b")
    _ended_run("gone")
    _listed_afresh(monkeypatch)
    reg._update_fields("a", {"name": "renamed"})
    reg._record_path("gone").unlink()
    _ended_run("new")
    assert {run_id: run.name for run_id, run in _listed_afresh(monkeypatch).items()} == {"a": "renamed", "b": "r", "new": "r"}
    kept = reg.KeptRuns.path(reg.agents_dir())
    whole = kept.read_text()
    for broken in ("", "[]", '{"a.json": [1]}', whole[:len(whole) // 2], whole.replace('"run_id":"a"', '"other":"a"'), whole.replace('"run_id":"a"', '"run_id":"b"')):
        kept.write_text(broken)
        assert set(_listed_afresh(monkeypatch)) == {"a", "b", "new"}, broken
    kept.unlink()
    monkeypatch.setattr(reg.PRIVATE_FILES.__class__, "write_text", lambda *_a, **_k: (_ for _ in ()).throw(OSError("disk full")))
    assert set(_listed_afresh(monkeypatch)) == {"a", "b", "new"} and not kept.exists()


def test_every_run_listed_again_derives_only_what_moved(monkeypatch):
    """A listing of them all derived each run again in every process: 9 s of a core for 8,120 runs (2026-12-25)."""
    monkeypatch.setattr(reg.KeptRuns, "WORTH", 1)
    line = '{"type":"system","subtype":"compact_boundary","compact_metadata":{"trigger":"auto","pre_tokens":9,"post_tokens":7}}\n'
    for run_id in ("a", "b"):
        _ended_run(run_id, usage={})
        reg.raw_events_path(run_id).write_text(line)
    derived, real = [], reg._derive
    monkeypatch.setattr(reg, "_derive", lambda run, **_how: derived.append(run.run_id) or real(run))
    reg.list_runs()   # writes back what the stream says; the next look reads it
    first = [run.model_dump() for run in reg.list_runs()]
    assert first == [real(reg.get_run(run_id)).model_dump() for run_id in ("a", "b")] and first[0]["compacted_to"] == 7
    derived.clear()
    _listed_afresh(monkeypatch)
    again = [run.model_dump() for run in reg.list_runs()]
    assert [(name, was.get(name), now.get(name)) for was, now in zip(first, again, strict=True) for name in was | now if was.get(name) != now.get(name)] == [] and derived == []
    reg.raw_events_path("b").write_text(line * 2)
    reg.list_runs()
    assert set(derived) == {"b"}


def test_historical_record_does_not_enable_mesh_on_resume():
    original = register_run()
    (reg.agents_dir() / "r1.json").write_text(original.model_dump_json(exclude={"mesh_enabled"}))
    assert reg.get_run("r1").mesh_enabled is False


def test_the_registry_ignores_the_debug_dir_override(tmp_path):
    # It must be findable by a process that never saw GALAIUS_DEBUG_DIR.
    assert "somewhere-else" not in str(reg.agents_dir())
    assert reg.agents_dir() == tmp_path / ".galaius" / "out" / "agents"


@pytest.mark.parametrize(
    ("provider", "model"),
    [("codex", "openai/example-model"), ("fixture/local", "openai/gpt-real")],
)
def test_fixture_identity_cannot_write_without_an_isolated_registry(monkeypatch, provider, model):
    monkeypatch.delenv("GALAIUS_AGENTS_DIR", raising=False)

    with pytest.raises(ValueError, match="isolated GALAIUS_AGENTS_DIR"):
        reg.register(
            run_id="fixture-model-leak",
            pid=None,
            provider=provider,
            name="test harness",
            model=model,
        )

    assert not (reg.agents_dir() / "fixture-model-leak.json").exists()


def test_registry_storage_is_private_despite_a_permissive_umask():
    registry = reg.agents_dir()
    parents = (registry.parents[1], registry.parent, registry)
    for directory in parents:
        directory.mkdir(exist_ok=True)
        loosen(directory)

    existing = (
        registry / "r1.json",
        reg.events_path("r1"),
        reg.messages_path("r1"),
        reg.raw_events_path("r1"),
    )
    for path in existing:
        path.write_text("")
        path.chmod(0o664)

    previous_umask = os.umask(0o002)
    try:
        register_run()
        register_run(run_id="r2")
        reg.append_event("r1", AgentEvent(kind="text", text="private event"))
        assert reg.record_message(from_run="r1", to_run="r2", text="private message")
        with reg.open_raw_events("r2", append=False) as stream:
            stream.write(b"private provider frame\n")
    finally:
        os.umask(previous_umask)

    registry_files = [path for path in registry.iterdir() if path.is_file()]
    assert registry_files
    for path in (*parents, *registry_files):
        PRIVATE_FILES.check(path)
    assert not list(registry.glob("*.new")), "an atomic replacement escaped its write boundary"


@pytest.mark.parametrize("attack", ["directory-component", "append-target"])
def test_registry_symlinks_cannot_redirect_private_bytes(attack: str, tmp_path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / "unchanged.bin"
    external.write_bytes(b"unchanged external bytes")
    original_digest = hashlib.sha256(external.read_bytes()).digest()

    if attack == "directory-component":
        (tmp_path / ".galaius").symlink_to(outside, target_is_directory=True)
        with pytest.raises(OSError):
            register_run(run_id="symlinked-directory")
        assert not (outside / "out").exists()
    else:
        register_run(run_id="symlinked-file")
        reg.events_path("symlinked-file").symlink_to(external)
        with pytest.raises(OSError):
            reg.append_event(
                "symlinked-file",
                AgentEvent(kind="prompt", text="private fixture payload"),
            )

    assert hashlib.sha256(external.read_bytes()).digest() == original_digest


@pytest.mark.parametrize("append", [False, True], ids=["truncate", "append"])
def test_registry_refuses_hostile_writes_through_a_leaf_link(
    append: bool, directory_backend, tmp_path,
) -> None:
    register_run(run_id="hostile-write")
    external = tmp_path / "external-sentinel.bin"
    external.write_bytes(b"unchanged external sentinel")
    original_digest = hashlib.sha256(external.read_bytes()).digest()
    reg.raw_events_path("hostile-write").symlink_to(external)

    with pytest.raises(OSError):
        with reg.open_raw_events("hostile-write", append=append) as stream:
            stream.write(b"private registry payload")
    assert hashlib.sha256(external.read_bytes()).digest() == original_digest


def _open_descriptors() -> int | None:
    """How many descriptors this process holds, where the system lists them (/proc); else None."""
    listed = Path("/proc/self/fd")
    return len(os.listdir(listed)) if listed.is_dir() else None


_COUNTS_DESCRIPTORS = pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="descriptors are counted through /proc")


@_COUNTS_DESCRIPTORS
@pytest.mark.parametrize("cleanup_fails", [False, True], ids=["cleanup-ok", "cleanup-error"])
def test_private_replace_closes_directory_handle_when_replacement_open_fails(
    cleanup_fails: bool, monkeypatch: pytest.MonkeyPatch, directory_backend,
) -> None:
    register_run(run_id="failed-replacement")
    real_open = os.open
    failure = OSError("replacement creation failed")
    descriptors = _open_descriptors()

    def fail_replacement_open(path, flags, *args, **kwargs):
        if str(path).endswith(".new"):
            raise failure
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", fail_replacement_open)
    if cleanup_fails:
        def fail_cleanup(*_args, **_kwargs):
            raise OSError("replacement cleanup failed")
        monkeypatch.setattr(os, "unlink", fail_cleanup)

    with pytest.raises(OSError) as caught:
        reg._replace_private(reg.agents_dir() / "failed-replacement.json", b"payload")
    assert caught.value is failure
    assert _open_descriptors() == descriptors
    assert not list(reg.agents_dir().glob("*.new"))


@_COUNTS_DESCRIPTORS
def test_private_replace_does_not_unlink_an_exclusive_create_collision(
    monkeypatch: pytest.MonkeyPatch, directory_backend,
) -> None:
    register_run(run_id="collision")
    target = reg.agents_dir() / "collision.json"
    original_target = target.read_bytes()
    original_target_mode = stat.S_IMODE(target.stat().st_mode)
    token = "fixedcollision"
    replacement = reg.agents_dir() / f".{target.name}.{token}.new"
    sentinel = b"pre-existing unowned replacement"
    replacement.write_bytes(sentinel)
    replacement.chmod(0o640)
    original_mode = stat.S_IMODE(replacement.stat().st_mode)
    descriptors = _open_descriptors()
    monkeypatch.setattr(reg.secrets, "token_hex", lambda _size: token)

    try:
        with pytest.raises(FileExistsError) as caught:
            reg._replace_private(target, b"new payload")
        assert caught.value.errno == errno.EEXIST
        assert Path(caught.value.filename).name == replacement.name
        assert _open_descriptors() == descriptors
        assert replacement.exists(), "collision cleanup deleted an unowned pre-existing leaf"
        assert target.read_bytes() == original_target
        assert stat.S_IMODE(target.stat().st_mode) == original_target_mode
        assert replacement.read_bytes() == sentinel
        assert stat.S_IMODE(replacement.stat().st_mode) == original_mode
    finally:
        replacement.unlink(missing_ok=True)


@_COUNTS_DESCRIPTORS
def test_private_replace_rejects_candidate_substitution_observed_before_publication(
    monkeypatch: pytest.MonkeyPatch, directory_backend,
) -> None:
    """Detect a substitution already present before publication; this does not claim that the
    later validation-to-rename window is atomic against a malicious same-UID process."""
    register_run(run_id="publication")
    target = reg.agents_dir() / "publication.json"
    original_target = target.read_bytes()
    original_target_mode = stat.S_IMODE(target.stat().st_mode)
    token = "fixedpublication"
    candidate = reg.agents_dir() / f".{target.name}.{token}.new"
    displaced = reg.agents_dir() / f".{target.name}.{token}.owned"
    forged = b"forged unowned publication"
    forged_mode = 0o640
    real_fsync = os.fsync
    owned_descriptor: int | None = None
    owned_identity: tuple[int, int] | None = None
    descriptors = _open_descriptors()

    def substitute_after_fsync(descriptor: int) -> None:
        nonlocal owned_descriptor, owned_identity
        real_fsync(descriptor)
        if owned_descriptor is not None:
            return
        owned_descriptor = descriptor
        opened = os.fstat(descriptor)
        owned_identity = (opened.st_dev, opened.st_ino)
        candidate.rename(displaced)
        attacker = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, forged_mode)
        try:
            assert os.write(attacker, forged) == len(forged)
            os.fchmod(attacker, forged_mode)
        finally:
            os.close(attacker)

    monkeypatch.setattr(reg.secrets, "token_hex", lambda _size: token)
    monkeypatch.setattr(os, "fsync", substitute_after_fsync)

    failure: OSError | None = None
    try:
        try:
            reg._replace_private(target, b"owned payload")
        except OSError as error:
            failure = error
        target_bytes = target.read_bytes()
        target_mode = stat.S_IMODE(target.stat().st_mode)
        candidate_bytes = candidate.read_bytes() if candidate.exists() else None
        candidate_mode = stat.S_IMODE(candidate.stat().st_mode) if candidate.exists() else None
        owned_closed = owned_descriptor is not None
        if owned_descriptor is not None:
            try:
                os.fstat(owned_descriptor)
            except OSError as error:
                owned_closed = error.errno == errno.EBADF
            else:
                owned_closed = False
        directory_closed = _open_descriptors() == descriptors
        actionable = failure is not None and "identity" in str(failure).lower()
        displaced_stat = displaced.stat()
        displaced_identity = (displaced_stat.st_dev, displaced_stat.st_ino)
        assert (
            actionable,
            target_bytes,
            target_mode,
            candidate_bytes,
            candidate_mode,
            owned_closed,
            directory_closed,
            displaced_identity,
        ) == (
            True,
            original_target,
            original_target_mode,
            forged,
            forged_mode,
            True,
            True,
            owned_identity,
        ), "candidate substitution observed before publication must fail without publishing it"
    finally:
        target.write_bytes(original_target)
        target.chmod(original_target_mode)
        candidate.unlink(missing_ok=True)
        displaced.unlink(missing_ok=True)


@pytest.mark.parametrize("failure_point", ["read", "fdopen"])
def test_private_read_preserves_primary_failure_and_closes_descriptor_once(
    failure_point: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    register_run(run_id="failed-read")
    path = reg.agents_dir() / "failed-read.json"
    original = path.read_bytes()
    original_mode = stat.S_IMODE(path.stat().st_mode)
    descriptor_count = _open_descriptors()
    real_close = os.close
    failure = OSError(errno.EIO, "primary read failure")
    descriptor: int | None = None
    close_attempts = 0

    def failing_fdopen(raw_descriptor: int, *_args, **_kwargs):
        nonlocal close_attempts, descriptor
        descriptor = raw_descriptor
        if failure_point == "fdopen":
            raise failure
        stream = MagicMock()
        stream.__enter__.return_value = stream
        stream.read.side_effect = failure

        def close_stream(*_args) -> None:
            nonlocal close_attempts
            close_attempts += 1
            real_close(raw_descriptor)

        stream.__exit__.side_effect = close_stream
        return stream

    def close_raw(raw_descriptor: int) -> None:
        nonlocal close_attempts
        if raw_descriptor == descriptor:
            close_attempts += 1
        real_close(raw_descriptor)

    monkeypatch.setattr(os, "fdopen", failing_fdopen)
    monkeypatch.setattr(os, "close", close_raw)

    with pytest.raises(OSError) as caught:
        reg._read_private(path)

    assert caught.value is failure
    assert close_attempts == 1
    assert descriptor is not None
    with pytest.raises(OSError) as closed:
        os.fstat(descriptor)
    assert closed.value.errno == errno.EBADF
    assert _open_descriptors() == descriptor_count
    assert path.read_bytes() == original
    assert stat.S_IMODE(path.stat().st_mode) == original_mode
    assert not list(reg.agents_dir().glob("*.new"))


@pytest.mark.parametrize("reader", ["get_run", "list_runs"])
def test_registry_record_reads_never_follow_a_link_swapped_in_during_open(
    reader: str, directory_backend, monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    register_run(run_id="race")
    canonical = reg.agents_dir() / "race.json"
    external = tmp_path / "same-inode-record.json"
    original = canonical.read_bytes()
    os.link(canonical, external)
    real_open = os.open
    swaps = 0

    def race_open(path, flags, *args, **kwargs):
        nonlocal swaps
        if str(path).endswith("race.json") and not swaps:
            swaps += 1
            canonical.unlink()
            canonical.symlink_to(external)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", race_open)

    found = reg.get_run("race") if reader == "get_run" else [run for run in reg.list_runs() if run.run_id == "race"]
    assert (swaps, found) == (1, None if reader == "get_run" else [])
    assert external.read_bytes() == original


@pytest.mark.parametrize(
    "seam", ["raw-transcript", "fallback-mirror", "messages", "raw-line-count", "carry-observed-at"],
)
def test_public_registry_reads_never_follow_hostile_private_leaves(
    seam: str, directory_backend, tmp_path,
) -> None:
    register_run(run_id="r1")
    register_run(run_id="r2")
    stored = reg.get_run("r1")
    assert stored is not None
    external = tmp_path / f"external-{seam}.jsonl"
    hostile_text = "forged external transcript"
    if seam == "raw-transcript":
        target = reg.raw_events_path("r1")
        payload = json.dumps({
            "type": "assistant", "session_id": "s",
            "message": {"role": "assistant", "content": [{"type": "text", "text": hostile_text}]},
        }) + "\n"
    elif seam == "fallback-mirror":
        target = reg.events_path("r1")
        payload = AgentEvent(kind="text", text=hostile_text).model_dump_json() + "\n"
    elif seam == "messages":
        target = reg.messages_path("r1")
        payload = AgentEvent(kind="message", text=hostile_text, from_run="r2", to_run="r1").model_dump_json() + "\n"
    elif seam == "raw-line-count":
        target = reg.raw_events_path("r1")
        payload = "hostile\n" * 7
    else:
        reg.raw_events_path("r1").write_text(
            '{"type":"system","subtype":"init","cwd":"/work","tools":[],"session_id":"s"}\n'
        )
        target = reg.events_path("r1")
        payload = AgentEvent(kind="started", text="", at=123.0).model_dump_json() + "\n"
    external.write_text(payload)
    digest = hashlib.sha256(external.read_bytes()).digest()
    target.symlink_to(external)

    if seam == "raw-line-count":
        assert reg.record_message(from_run="r1", to_run="r2", text="safe")
        recorded = [event for event in reg.read_events("r1") if event.kind == "message"]
        assert recorded and recorded[-1].raw_index != 7
    else:
        observed = reg.read_events("r1")
        assert hostile_text not in [event.text for event in observed]
        assert 123.0 not in [event.at for event in observed]
    assert hashlib.sha256(external.read_bytes()).digest() == digest


def test_a_registered_run_is_listed():
    register_run()
    runs = reg.list_runs()
    assert [r.run_id for r in runs] == ["r1"]
    assert runs[0].name == "tester" and runs[0].provider == "claude"


@pytest.mark.parametrize(
    "finish_exit_code, alive, expected_status",
    [
        pytest.param(None, False, "interrupted", id="dead_pid_never_finished"),
        pytest.param(None, True, "running", id="live_pid"),
        pytest.param(0, False, "done", id="finished_exit_0"),
        pytest.param(2, False, "failed", id="finished_exit_nonzero"),
    ],
)
def test_status_is_derived_from_pid_liveness_and_recorded_exit(
    monkeypatch, finish_exit_code, alive, expected_status
):
    """Status is never trusted from the record alone: a live pid overrides a stale 'done', a dead
    pid with no recorded outcome reads as interrupted, and a recorded exit code (clean or not)
    survives the process going away."""
    register_run(pid=999999 if not alive else 1)
    if finish_exit_code is not None:
        reg.finish("r1", exit_code=finish_exit_code, first=0)
    monkeypatch.setattr(reg, "_alive", lambda pid: alive)
    run = reg.list_runs()[0]
    assert run.status == expected_status
    if finish_exit_code is not None:
        assert run.exit_code == finish_exit_code


#: The ONE status rule, as a table: what the record says never decides, the process and the run's
#: own stream do. Every surface that reports a run (the CLI, the mirrored machine records, the
#: every listing surface) answers from this rule and nothing else — the owner saw runs sitting at
#: "still working" for hours because each surface carried its own half of it (2026-09-30).
@pytest.mark.parametrize(
    "alive, reused, terminal, expected_status, ended",
    [
        pytest.param(True, False, (), "running", False, id="live_pid"),
        pytest.param(False, False, (reg.AgentEvent(kind="done", cost_usd=0.4),), "done", True, id="dead_pid_final_event"),
        pytest.param(False, False, (reg.AgentEvent(kind="error", text="blew up"),), "failed", True, id="dead_pid_error_event"),
        pytest.param(False, False, (), "interrupted", True, id="dead_pid_no_final_event"),
        pytest.param(True, True, (), "interrupted", True, id="pid_reused_by_another_process"),
        # 2026-10-16: a tester answered « CHILD-DONE-7Q », then its report went to its parent as its own message (the
        # hand-back); that message after its result line read as unfinished work, and every page listed it « lost ».
        pytest.param(False, False, (reg.AgentEvent(kind="done", text="CHILD-DONE-7Q"),
                                    reg.AgentEvent(kind="message", text="## tester r1 — done\nCHILD-DONE-7Q", from_run="r1", to_run="lead")),
                     "done", True, id="dead_pid_answer_then_its_hand_back"),
        # A message it sent mid-turn is its work: the turn after it never ended.
        pytest.param(False, False, (reg.AgentEvent(kind="message", text="started on it", from_run="r1", to_run="lead"),),
                     "interrupted", True, id="dead_pid_mid_turn_message"),
        # A message sent TO it after its answer asked for another turn that never ran: still cut.
        pytest.param(False, False, (reg.AgentEvent(kind="done", text="first answer"),
                                    reg.AgentEvent(kind="message", text="one more thing", from_run="lead", to_run="r1")),
                     "interrupted", True, id="dead_pid_answer_then_a_message_to_it"),
    ],
)
def test_one_status_rule_answers_every_surface(monkeypatch, alive, reused, terminal, expected_status, ended):
    """A pid its process no longer owns is a DEAD run: the pid alone says "alive" and the record
    would stay "running" forever, which is exactly the stuck row. `pid_started` settles it."""
    register_run(pid=4242)
    reg._update_fields("r1", {"pid_started": 111})
    reg.append_event("r1", reg.AgentEvent(kind="tool", tool="Bash"))
    for event in terminal:
        reg.append_event("r1", event)
    monkeypatch.setattr(reg, "_alive", lambda pid: alive)
    monkeypatch.setattr(reg, "process_started", lambda pid: 222 if reused else 111)
    run = reg.list_runs()[0]
    assert run.status == expected_status
    # An ended run carries WHEN it stopped: the last moment we know it was alive. A row with no
    # end time reads as "1 ms" or "—" wherever the run is listed.
    assert (run.finished_at is not None) is ended
    # And the record itself is fixed on disk, so a surface reading the file sees the same thing.
    assert json.loads((reg.agents_dir() / "r1.json").read_text())["status"] == expected_status


@pytest.mark.parametrize("recorded, expected", [
    pytest.param("done", "done", id="ended-run-whose-bare-pid-was-reused"),
    pytest.param("failed", "failed", id="failed-run-whose-bare-pid-was-reused"),
    pytest.param("running", "running", id="running-record-with-live-bare-pid"),
])
def test_an_ended_run_with_no_process_identity_is_never_revived_by_a_reused_pid(monkeypatch, recorded, expected):
    """2026-10-15: a critic done for 22 days (its pid since given to a Chrome thread) and a researcher failed
    on quota (its pid now a Bun worker) read « running », so each held one of this PC's agent places for good
    and queued spawns waited hours. With no `pid_started` the pid alone cannot say it is still that process."""
    register_run(pid=4242)
    reg._update_fields("r1", {"status": recorded, "pid_started": None})
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    assert [run.status for run in reg.running_runs()] == (["running"] if expected == "running" else [])
    assert reg.get_run("r1").status == expected


linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")


def _child(*argv: str) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", *argv])


@linux_only
def test_a_zombie_run_is_settled_as_interrupted():
    """A run whose process EXITED but was never collected by its parent still answers every pid probe:
    two finished critic runs read « En cours » for two hours that way (2026-10-06)."""
    child = _child("pass")
    try:
        deadline = time.monotonic() + 10
        while not process_exited(child.pid):
            assert time.monotonic() < deadline, "child never became a zombie"
            time.sleep(0.02)
        register_run(pid=child.pid)
        assert not reg._alive(child.pid)
        (settled,) = reg.settle_gone()
        assert settled.status == "interrupted" and settled.interruption is not None
    finally:
        child.wait()


@linux_only
@pytest.mark.parametrize("reused", [False, True], ids=["killed", "pid_reused"])
def test_settle_gone_writes_interrupted_with_the_cause(reused):
    """`kill -9` with nobody watching, or the pid handed to another program: the minute sweep writes
    `interrupted` + when it was seen gone, on disk, and leaves a live run alone."""
    victim, bystander = _child("import time; time.sleep(60)"), _child("import time; time.sleep(60)")
    try:
        register_run(pid=victim.pid)
        register_run(run_id="alive", pid=bystander.pid)
        if reused:
            reg._update_fields("r1", {"pid_started": -1})
        else:
            victim.kill()
            victim.wait()
        before = time.time()
        assert [run.run_id for run in reg.settle_gone()] == ["r1"]
        stored = json.loads((reg.agents_dir() / "r1.json").read_text())
        assert stored["status"] == "interrupted"
        assert stored["interruption"]["cause"] == "process_gone" and stored["interruption"]["at"] >= before - 1
        assert reg.get_run("alive").status == "running" and reg.settle_gone() == []
        assert "process gone at" in reg.get_run("r1").interruption.describe()
    finally:
        for child in (victim, bystander):
            child.kill()
            child.wait()


@pytest.mark.parametrize("unit, recorded", [
    pytest.param("galaius-run-r1-0a1b2c3d.scope", "galaius-run-r1-0a1b2c3d.scope", id="own_scope"),
    pytest.param("galaius-machine.service", None, id="machine_runner"),
    pytest.param("galaius-run-parent-0a1b2c3d.scope", None, id="parent_runs_scope"),
    pytest.param("app-com.microsoft.VSCode-1.scope", None, id="editor"),
])
def test_a_run_records_only_its_own_scope(monkeypatch, unit, recorded):
    """Read at launch, the pid is still in its launcher's unit until `systemd-run --scope` moves it: 2026-10-13,
    159 of 988 recorded units were a parent run's scope, the machine runner's or the editor's, whose journal then
    named the run's cause of death.
    A launcher's unit is never recorded nor read; the run learns its own while it runs."""
    monkeypatch.setattr(reg, "process_unit", lambda pid: unit)
    register_run(pid=os.getpid())
    assert reg.get_run("r1").unit == recorded
    monkeypatch.setattr(reg, "process_unit", lambda pid: "galaius-run-r1-feedc0de.scope")
    reg.settle_gone()
    assert reg.get_run("r1").unit == (recorded or "galaius-run-r1-feedc0de.scope")
    read: list[str | None] = []
    monkeypatch.setattr(reg.Interruption, "_journal", classmethod(lambda cls, name: read.append(name) or []))
    reg._update_fields("r1", {"unit": unit, "pid_started": -1})  # a record from before units were checked, then cut
    reg.settle_gone()
    assert read == ([unit] if recorded else []) and reg.get_run("r1").interruption.cause == "process_gone"


#: The user journal's lines for a scope, as `journalctl --user --all -o json USER_UNIT=…` prints them.
_STARTED = {"MESSAGE_ID": "39f53479d3a045ac8e11786248231fbf", "__REALTIME_TIMESTAMP": "1791277759553166"}
_OOMD = {"MESSAGE_ID": "d989611b15e44c9dbf31e3c81256e4ed", "__REALTIME_TIMESTAMP": "1791288056578685"}
_FAILED_OOM = {"MESSAGE_ID": "d9b373ed55a64feb8242e02dbe79a49c", "UNIT_RESULT": "oom-kill", "__REALTIME_TIMESTAMP": "1791288056853530"}
_CONSUMED = {"MESSAGE_ID": "ae8f7b866b0347b9af31fe1c80b127c0", "__REALTIME_TIMESTAMP": "1791288056854595"}
#: The kernel's kill inside a scope that keeps running (`OOMPolicy=continue`): no failed result follows.
_KERNEL_OOM = {"MESSAGE_ID": "fe6faa94e7774663a0da52717891d8ef", "__REALTIME_TIMESTAMP": "1791288056578685"}


@pytest.mark.parametrize("lines, cause, source, at", [
    pytest.param([_STARTED, _OOMD, _FAILED_OOM, _CONSUMED], "out_of_memory", "journal", 1791288056.854595, id="oomd_killed"),
    pytest.param([_STARTED, _KERNEL_OOM, _CONSUMED], "out_of_memory", "journal", 1791288056.854595, id="kernel_killed_in_scope"),
    pytest.param([_STARTED, _CONSUMED], "process_gone", "journal", 1791288056.854595, id="scope_ended"),
    pytest.param([_STARTED], "process_gone", "observed", 5.0, id="no_ending_in_journal"),
    pytest.param([], "process_gone", "observed", 5.0, id="journal_unreadable"),
])
def test_interruption_reads_the_units_journal(monkeypatch, lines, cause, source, at):
    monkeypatch.setattr(reg.Interruption, "_journal", classmethod(lambda cls, unit: lines))
    found = reg.Interruption.observe("run-r37e1.scope", now=5.0)
    assert (found.cause, found.source) == (cause, source) and found.at == pytest.approx(at)


def test_a_child_killed_before_the_runs_last_output_is_not_its_end(monkeypatch):
    """The agent wrote after the kernel took one of its children: something else ended it."""
    monkeypatch.setattr(reg.Interruption, "_journal", classmethod(lambda cls, unit: [_STARTED, _KERNEL_OOM, _CONSUMED]))
    found = reg.Interruption.observe("run-r37e1.scope", now=5.0, since=1791288056.7)
    assert (found.cause, found.source) == ("process_gone", "journal")


def test_a_stale_reaper_cannot_finish_a_reused_run_pid():
    register_run(pid=111)
    first = reg.get_run("r1")
    assert first is not None and first.lifecycle_token
    reg.begin_turn("r1", pid=111)
    current = reg.get_run("r1")
    assert current is not None and current.lifecycle_token != first.lifecycle_token

    assert reg.finish(
        "r1", exit_code=0, first=0, expected_pid=111,
        expected_lifecycle_token=first.lifecycle_token,
    ) is False
    current = reg.get_run("r1")
    assert current is not None and current.pid == 111 and current.status == "running"

    assert reg.finish(
        "r1", exit_code=0, first=0, expected_pid=111,
        expected_lifecycle_token=current.lifecycle_token,
    ) is True


def test_stop_rejects_a_stale_lifecycle_token():
    register_run(pid=None)
    first = reg.get_run("r1")
    assert first is not None and first.lifecycle_token
    reg.begin_turn("r1", pid=None)
    current = reg.get_run("r1")
    assert current is not None and current.lifecycle_token != first.lifecycle_token

    assert reg.stop("r1", by=None, expected_lifecycle_token=first.lifecycle_token) is False
    assert reg.get_run("r1").status == "running"


def test_stop_fails_closed_when_queue_cancellation_cannot_persist(monkeypatch):
    from galaius.agents import agent_queue

    register_run(pid=None)
    monkeypatch.setattr(
        agent_queue, "cancel_pending_locked",
        lambda run_id: (_ for _ in ()).throw(OSError("queue write failed")),
    )
    terminated = []
    monkeypatch.setattr(reg, "_terminate", lambda pid: terminated.append(pid))

    assert reg.stop("r1", by=None) is False
    assert terminated == []
    assert reg.get_run("r1").status == "running"


def test_derived_fields_cannot_clobber_a_same_pid_new_turn(monkeypatch):
    register_run(pid=111)
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    entered = threading.Event()
    release = threading.Event()
    stale_events = [AgentEvent(kind="text", text="stale reply", cost_usd=1.0)]
    real_reader = reg.StreamReader

    class DelayedReader(real_reader):
        def __iter__(self):
            if self.run_id != "r1":
                return super().__iter__()
            entered.set()
            assert release.wait(timeout=10)
            return iter(stale_events)

    monkeypatch.setattr(reg, "StreamReader", DelayedReader)
    result = {}

    def derive():
        result["runs"] = reg.list_runs()

    worker = threading.Thread(target=derive)
    worker.start()
    assert entered.wait(timeout=10)
    current = reg.begin_turn("r1", pid=111)
    assert current is not None and current.lifecycle_token
    reg._merge_record_locked("r1", {"last": "new turn", "cost_usd": 2.0})
    release.set()
    worker.join(timeout=10)

    stored = reg.get_run("r1")
    assert not worker.is_alive()
    assert stored is not None and stored.lifecycle_token == current.lifecycle_token
    assert stored.last == "new turn" and stored.cost_usd == 2.0


# ── the spawn tree: who launched whom, across providers ──────────────────────────────────────


def test_a_child_records_its_parent():
    register_run(run_id="parent")
    register_run(run_id="child", parent_run_id="parent", provider="codex")
    tree = {r.run_id: r.parent_run_id for r in reg.list_runs()}
    assert tree == {"parent": None, "child": "parent"}


def test_the_tree_spans_providers():
    # The whole point: a Claude agent starting a Codex agent is an ordinary record, not a
    # special case — they met on MCP.
    register_run(run_id="p", provider="claude")
    register_run(run_id="c", provider="codex", parent_run_id="p")
    kids = reg.children_of("p")
    assert [k.provider for k in kids] == ["codex"]


# ── events: what it is doing now, and what it cost ───────────────────────────────────────────


def test_cost_totals_come_from_the_events():
    register_run()
    reg.append_event("r1", reg.AgentEvent(kind="text", usage=TokenCounts(output=10)))
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.25, usage=TokenCounts(output=4)))
    run = reg.list_runs()[0]
    assert run.cost_usd == pytest.approx(0.25)


def test_a_run_with_no_events_reports_no_cost_not_zero():
    # Zero would read as "free"; unknown is the truth before anything has been reported.
    register_run()
    assert reg.list_runs()[0].cost_usd is None


def test_events_survive_a_corrupt_line():
    register_run()
    reg.append_event("r1", reg.AgentEvent(kind="text", text="one"))
    (reg.agents_dir() / "r1.jsonl").open("a").write("{ this is not json\n")
    reg.append_event("r1", reg.AgentEvent(kind="text", text="two"))
    assert reg.read_events("r1")[-1].text == "two"


# ── seeing agents we did NOT spawn ───────────────────────────────────────────────────────────


def test_foreign_sessions_are_listed_without_duplicating_our_own(monkeypatch):
    """`claude agents --json` sees the user's own interactive windows too — that is what makes
    this a view of the machine. But it also sees the runs WE spawned, so they must not appear
    twice: the vendor's sessionId and our run_id are deliberately the same string."""
    register_run(run_id="43840bfe-mine")
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    monkeypatch.setattr(
        reg, "_discover_foreign",
        lambda: [
            {"sessionId": "43840bfe-mine", "cwd": "/tmp", "kind": "background", "name": "ours"},
            {"sessionId": "other-1", "cwd": "/home/x", "kind": "interactive", "name": "theirs"},
        ],
    )
    runs = reg.list_runs(include_foreign=True)
    ids = [r.run_id for r in runs]
    assert ids.count("43840bfe-mine") == 1, "our own run was listed twice"
    assert "other-1" in ids
    foreign = next(r for r in runs if r.run_id == "other-1")
    assert foreign.foreign is True and foreign.name == "theirs"


def test_foreign_runs_are_excluded_by_default(monkeypatch):
    monkeypatch.setattr(reg, "_discover_foreign", lambda: [{"sessionId": "x", "name": "n"}])
    assert reg.list_runs() == []


@pytest.mark.parametrize(("environment", "expected"), [
    ({"GALAIUS_PARENT_RUN_ID": "boss"}, {"kind": "agent", "name": "main", "run_id": "boss", "account_id": None}),
    ({"CLAUDE_CODE_SESSION_ID": "s1", "GALAIUS_RUN_ROLE": "main"}, {"kind": "agent", "name": "main", "run_id": None, "account_id": None}),
    ({}, {"kind": "terminal", "name": None, "run_id": None, "account_id": None}),
    ({reg.STOP_BY_ENV: '{"kind": "person", "name": "Sam", "account_id": "11111111-2222-4333-8444-555555555555"}', "GALAIUS_PARENT_RUN_ID": "boss"},
     {"kind": "person", "name": "Sam", "run_id": None, "account_id": "11111111-2222-4333-8444-555555555555"}),
])
def test_stopping_records_who_stopped_it_until_its_next_turn(monkeypatch, environment, expected):
    run = register_run()
    register_run("boss", pid=2, agent="main")
    killed = []
    monkeypatch.setattr(reg, "_terminate", lambda pid: killed.append(pid) or True)
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    assert reg.stop("r1", by=reg.caller_stop_actor(environment)) is True
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    stopped = reg.get_run("r1")
    assert (stopped.status, killed) == ("stopped", [run.pid])
    assert json.loads(reg._record_path("r1").read_text())["stopped_by"] == expected
    assert reg.begin_turn("r1", pid=os.getpid()).stopped_by is None


def _said(text: str) -> dict:
    return {"type": "assistant", "session_id": "s", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


_INIT = {"type": "system", "subtype": "init", "session_id": "s"}
_ANSWERED = [_INIT, _said("Verdict: PASS."), {"type": "result", "subtype": "success", "is_error": False, "session_id": "s",
                                               "stop_reason": "end_turn", "result": "Verdict: PASS."}]
_WORKING = {"type": "assistant", "session_id": "s", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}}


@pytest.mark.parametrize(("lines", "turn", "alive", "exit_code", "expected"), [
    # Its answer given, then stopped by its parent (owner 2026-10-16: « Why are things always stopping... »).
    (_ANSWERED, None, False, -15, "done"),
    # Its process still up a few seconds after its answer: the stop ends it, the run had finished; reaped through a shell.
    (_ANSWERED, None, True, 143, "done"),
    # A message to it waited, never started: nothing it was doing is cut.
    (_ANSWERED, "pending", False, -15, "done"),
    # That message's turn claimed, its first line not written yet: cut mid-work.
    (_ANSWERED, "running", True, -15, "stopped"),
    # Its next turn under way.
    ([*_ANSWERED, _WORKING], None, True, -15, "stopped"),
    # Never answered.
    ([_INIT, _WORKING], None, True, 143, "stopped"),
])
def test_a_stop_after_its_answer_leaves_the_run_finished(monkeypatch, lines, turn, alive, exit_code, expected):
    """A run whose own stream ended on its answer, no turn claimed since, is done whoever stops it after; only a run cut
    mid-work reads stopped (and offers Continue)."""
    from galaius.agents import agent_queue

    reg.register(run_id="r1", name="tester", provider="claude", task="t", pid=1)
    register_run("boss", pid=2, agent="main")
    reg.raw_events_path("r1").write_text("".join(json.dumps(line) + "\n" for line in lines))
    if turn is not None:
        agent_queue.enqueue("r1", message_id="m1", sender="boss")
        if turn == "running":
            with reg.record_lock("r1"):
                agent_queue.claim_next_locked("r1")
    killed = []
    monkeypatch.setattr(reg, "_terminate", lambda pid: killed.append(pid) or True)
    monkeypatch.setattr(reg, "_alive", lambda pid: alive)
    assert reg.stop("r1", by=reg.caller_stop_actor({"GALAIUS_PARENT_RUN_ID": "boss"})) is True
    assert killed == ([1] if alive else [])
    reg.finish("r1", exit_code=exit_code, first=0)  # its process, ended by that stop, reaped with SIGTERM's code
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    stopped = expected == "stopped"
    for run in (reg.get_run("r1"), next(run for run in reg.list_runs() if run.run_id == "r1")):
        assert (run.status, run.stopped_by is not None, run.exit_code == 0) == (expected, stopped, not stopped)
    assert all(item.state == "cancelled" for item in agent_queue.items("r1"))


_REFUSAL = '{"type":"error","status":400,"error":{"type":"invalid_request_error","message":"The \'gpt-6-astra\' model is not supported when using Codex with a ChatGPT account."}}'
#: Codex's own lines for a launch its vendor refused (run a33587ba, 2026-10-16): a warning item, a turn that failed.
_CODEX_REFUSED = [{"type": "thread.started", "thread_id": "th"},
                  {"type": "item.completed", "item": {"id": "item_0", "type": "error", "message": "Model metadata for `gpt-6-astra` not found."}},
                  {"type": "turn.started"}, {"type": "error", "message": _REFUSAL}, {"type": "turn.failed", "error": {"message": _REFUSAL}}]
#: Claude Code's own notice wears an assistant turn the CLI wrote, never the model.
_CLAUDE_LIMIT = [_INIT, {"type": "assistant", "session_id": "s", "message": {"model": "<synthetic>", "role": "assistant",
                 "content": [{"type": "text", "text": "You've hit your session limit · resets 1:40pm"}]}},
                 {"type": "result", "subtype": "success", "is_error": True, "session_id": "s", "result": "You've hit your session limit"}]


@pytest.mark.parametrize(("lines", "provider", "role", "parent", "session", "replaced"), [
    # Refused by its vendor, relaunched by its parent on another model (owner 2026-10-16: « I hate seeing this message »).
    (_CODEX_REFUSED, "codex", "backend-engineer", "boss", None, True),
    # Claude's own limit notice before any turn of the model: refused too.
    (_CLAUDE_LIMIT, "claude", "backend-engineer", "boss", None, True),
    # A conversation's own run (no parent) refused, its conversation relaunching it.
    # No parent: its session id is a whole PC's web conversations, so no later root run takes it over.
    (_CODEX_REFUSED, "codex", "backend-engineer", None, "web-1", False),
    # It answered before it failed: a cut mid-work, still to continue.
    ([_INIT, {"type": "assistant", "session_id": "s", "message": {"model": "claude-opus-5-5", "role": "assistant", "content": [
        {"type": "text", "text": "Reading the routes."}]}}, {"type": "result", "subtype": "error_during_execution", "is_error": True,
        "session_id": "s"}], "claude", "backend-engineer", "boss", None, False),
    # Another role took no task of it.
    (_CODEX_REFUSED, "codex", "app-engineer", "boss", None, False),
    # Another launcher's run of the same role took no task of it.
    (_CODEX_REFUSED, "codex", "backend-engineer", "other", None, False),
    (_CODEX_REFUSED, "codex", "backend-engineer", None, "web-2", False),
])
def test_a_launch_refused_before_its_first_turn_is_replaced_by_its_relaunch(lines, provider, role, parent, session, replaced):
    """A run that ended before the model wrote anything is taken over by the next run of its role under the same launcher
    (same parent run, else same conversation): it is recorded `replaced_by` that run, never left as a stop to continue."""
    for boss in ("boss", "other"):
        register_run(boss, pid=2, agent="main", session_id="web-1")
    reg.register(run_id="r1", name="refused", provider=provider, task="t", pid=1, agent=role, parent_run_id=parent, session_id=session)
    reg.raw_events_path("r1").write_text("".join(json.dumps(line) + "\n" for line in lines))
    reg.finish("r1", exit_code=1, first=0)
    relaunch = reg.register(run_id="r2", name="relaunch", provider="claude", model="claude-opus-5-5", task="t", pid=3,
                            agent="backend-engineer", parent_run_id="boss" if parent else None, session_id=None if parent else "web-1")
    assert reg.take_over_refused(relaunch) == ("r1" if replaced else None)
    taken = reg.get_run("r1").replaced_by
    assert (taken.run_id, taken.provider, taken.model) == ("r2", "claude", "claude-opus-5-5") if replaced else taken is None
    assert reg.take_over_refused(relaunch) is None  # a run taken over once stays taken by its first relaunch
    if replaced:
        # Resumed since, then ended again: its own ending, « Continuer » offered again.
        reg.begin_turn("r1", pid=4)
        reg.finish("r1", exit_code=1, first=0)
        assert reg.get_run("r1").replaced_by is None


def test_a_run_continued_with_the_task_takes_over_the_launch_refused_before_it():
    """The relaunch can be handed to an idle agent of the role (`Spawn.hand_over`): that run takes the refused one over
    as it is handed the task, from the spawn's parent, though it started long before."""
    register_run("boss", pid=2, agent="main", session_id="web-1")
    idle = reg.register(run_id="idle", name="idle", provider="claude", task="t", pid=3, agent="backend-engineer", parent_run_id="other")
    reg._merge_record_locked("idle", {"started_at": time.time() - 2 * reg.TAKEOVER_WINDOW})
    reg.register(run_id="r1", name="refused", provider="codex", task="t", pid=1, agent="backend-engineer", parent_run_id="boss")
    reg.raw_events_path("r1").write_text("".join(json.dumps(line) + "\n" for line in _CODEX_REFUSED))
    reg.finish("r1", exit_code=1, first=0)

    assert reg.take_over_refused(reg.get_run("idle")) is None  # by its own parent and start: not its launch
    assert reg.take_over_refused(reg.get_run("idle"), parent="boss", at=time.time()) == "r1"
    assert reg.get_run("r1").replaced_by.run_id == "idle"


def test_a_relaunch_takes_over_only_its_newest_refused_launch_within_the_window():
    """A later launch of the role is no replacement of a refusal from hours before (another task, a long conversation),
    and takes over one refused launch, its newest: an older one was taken by the relaunch after it."""
    register_run("boss", pid=2, agent="main", session_id="web-1")
    for run_id, started_at in (("old", 1000.0), ("new", 1100.0), ("later", 1100.0 + reg.TAKEOVER_WINDOW + 500.0)):
        reg.register(run_id=run_id, name=run_id, provider="codex", task="t", pid=1, agent="backend-engineer", parent_run_id="boss")
        with reg.record_lock(run_id):
            reg._merge_record_locked(run_id, {"started_at": started_at})
        if run_id != "later":
            reg.raw_events_path(run_id).write_text(json.dumps(_CODEX_REFUSED[-1]) + "\n")
            reg.finish(run_id, exit_code=1, first=0)
    later = reg.get_run("later")
    assert reg.take_over_refused(later) is None  # 500 s past the window of "new"
    assert reg.take_over_refused(later, window=reg.TAKEOVER_WINDOW * 2) == "new"
    assert reg.get_run("old").replaced_by is None


def test_stopping_an_unknown_run_is_false_not_an_exception():
    assert reg.stop("nope", by=None) is False


def test_a_corrupt_record_does_not_break_the_listing():
    register_run()
    (reg.agents_dir() / "broken.json").write_text("{ not json")
    assert [r.run_id for r in reg.list_runs()] == ["r1"]


@pytest.mark.parametrize("alias", ["mismatched-bytes", "leaf-symlink"])
def test_registry_readers_reject_a_record_that_does_not_bind_its_filename(alias: str) -> None:
    register_run(run_id="run-b")
    genuine_path = reg.agents_dir() / "run-b.json"
    requested_path = reg.agents_dir() / "run-a.json"
    if alias == "mismatched-bytes":
        requested_path.write_bytes(genuine_path.read_bytes())
    else:
        requested_path.symlink_to(genuine_path.name)

    requested = reg.get_run("run-a")
    genuine = reg.get_run("run-b")
    listed = reg.list_runs()

    assert requested is None
    assert genuine is not None and genuine.run_id == "run-b"
    assert [run.run_id for run in listed] == ["run-b"], (
        "listing must use the same canonical no-follow, filename-bound reader as get_run"
    )


def test_the_record_round_trips_through_json():
    register_run(task="a task with \"quotes\" and ünicode")
    raw = json.loads((reg.agents_dir() / "r1.json").read_text())
    assert raw["task"] == 'a task with "quotes" and ünicode'


def test_the_row_keeps_the_last_MEANINGFUL_line(monkeypatch):
    """A real stream interleaves hook/system events that summarise to nothing. Taking the last
    event literally blanks the supervisor row mid-run, so the row keeps the last line that
    actually says something."""
    register_run()
    reg.append_event("r1", reg.AgentEvent(kind="tool", tool="Bash"))
    reg.append_event("r1", reg.AgentEvent(kind="other", raw_type="system"))
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    assert reg.list_runs()[0].last == "using Bash"


def test_the_record_on_disk_carries_cost_and_activity(monkeypatch):
    """The VS Code panel reads these files directly and cannot replay a JSONL per row. If cost and
    the activity line lived only on Python's read path, a finished agent would render there as
    'running, —, blank' — which is exactly what it did before this was folded in."""
    register_run()
    reg.append_event("r1", reg.AgentEvent(kind="tool", tool="Bash"))
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.61))
    reg.finish("r1", exit_code=0, first=0)

    raw = json.loads((reg.agents_dir() / "r1.json").read_text())
    assert raw["cost_usd"] == pytest.approx(0.61)
    assert raw["last"] == "done"
    assert raw["status"] == "done", "a finished run must not still claim to be running on disk"


def test_costs_accumulate_across_events():
    register_run()
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.10))
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.05))
    assert reg.list_runs()[0].cost_usd == pytest.approx(0.15)


@pytest.mark.parametrize(
    "event, expected_status",
    [
        pytest.param(reg.AgentEvent(kind="done", cost_usd=0.6), "done", id="terminal_done_event"),
        pytest.param(reg.AgentEvent(kind="error", text="blew up"), "failed", id="terminal_error_event"),
        pytest.param(reg.AgentEvent(kind="tool", tool="Bash"), "interrupted", id="no_terminal_event"),
    ],
)
def test_status_is_derived_from_the_last_stream_event_when_the_pid_is_gone(
    monkeypatch, event, expected_status
):
    """If the supervising process dies, no exit code is recorded and the pid is gone — but the
    child's own stream says how it ended (or didn't). The transcript outranks our bookkeeping,
    otherwise a successful run is libelled as crashed and a real crash reads as one too."""
    register_run(pid=999999)
    reg.append_event("r1", event)
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    assert reg.list_runs()[0].status == expected_status


def test_bookkeeping_written_after_the_result_does_not_erase_a_clean_ending(monkeypatch):
    """A harness keeps writing after its result line — a background task list changing, a task
    killed, a notification about it. None of that says anything about what the AGENT did, so the
    run ended: reading the stream's literal last line made a turn that finished cleanly read as
    interrupted, and the panel offered to continue it."""
    register_run(pid=999999)
    reg.raw_events_path("r1").write_text("".join(json.dumps(line) + "\n" for line in (
        {"type": "result", "subtype": "success", "is_error": False, "stop_reason": "end_turn",
         "total_cost_usd": 0.4, "usage": {}, "session_id": "s"},
        {"type": "system", "subtype": "background_tasks_changed", "session_id": "s",
         "tasks": [{"task_id": "t1", "task_type": "local_bash", "description": "wait for a build"}]},
        {"type": "system", "subtype": "task_updated", "task_id": "t1", "session_id": "s",
         "patch": {"status": "killed", "end_time": 1792069264727}},
        {"type": "system", "subtype": "task_notification", "task_id": "t1", "status": "stopped",
         "summary": "wait for a build", "session_id": "s"},
    )))
    reg._update_fields("r1", {
        "interruption": reg.Interruption(cause="process_gone", at=100.0, source="journal").model_dump(mode="json"),
    })
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    listed = reg.list_runs()[0]
    assert (listed.status, listed.stream_digest.ending, listed.interruption) == ("done", "done", None)
    # Not read as the ending, and still in the transcript: a reader keeps seeing those lines.
    assert [event.kind for event in reg.read_events("r1")] == ["done", "other", "other", "other"]


def test_a_new_turn_forgets_how_the_previous_one_ended():
    """A cause and hour belong to the turn they ended. Kept on the record they were read as the
    current turn's, so a run cut off today was said to have gone away the day before."""
    register_run(pid=999999)
    reg._update_fields("r1", {
        "status": "interrupted", "exit_code": -9, "finished_at": 100.0,
        "interruption": reg.Interruption(cause="process_gone", at=100.0, source="journal").model_dump(mode="json"),
    })
    resumed = reg.begin_turn("r1", pid=os.getpid())
    assert (resumed.status, resumed.interruption, resumed.exit_code, resumed.finished_at) == ("running", None, None, None)
    assert json.loads(reg._record_path("r1").read_text())["interruption"] is None
    # And a record an older release resumed WITHOUT clearing it: the next listing drops it, so a
    # run working right now stops being described by a cut that happened before it.
    reg._update_fields("r1", {
        "interruption": reg.Interruption(cause="process_gone", at=100.0, source="journal").model_dump(mode="json"),
    })
    listed = reg.list_runs()[0]
    assert (listed.status, listed.interruption) == ("running", None)
    assert json.loads(reg._record_path("r1").read_text())["interruption"] is None


def test_a_healed_status_is_written_back_to_disk(monkeypatch):
    """The panel reads the file, not Python's in-memory view, and only ever downgrades. A status
    healed in memory but left stale on disk shows up there as 'interrupted' regardless."""
    register_run(pid=999999)
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.6))
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    reg.list_runs()
    assert json.loads((reg.agents_dir() / "r1.json").read_text())["status"] == "done"


def test_a_listing_never_waits_for_a_record_lock_held_elsewhere(monkeypatch):
    """2026-11-16: `agents list` / `agent_list` / a spawn's relation check healed each record under its lock and waited
    on one a queue server held while it waited for the spawn line (30 min, a coordinator's turn lost). A record held
    elsewhere is listed as derived, healed on disk by a later read once free."""
    register_run(pid=999999)
    reg.append_event("r1", reg.AgentEvent(kind="done", cost_usd=0.6))
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    held, release = threading.Event(), threading.Event()

    def holder():
        with reg.record_lock("r1"):
            held.set()
            release.wait(30)

    thread = threading.Thread(target=holder)
    thread.start()
    try:
        assert held.wait(10)
        started = time.monotonic()
        assert [run.status for run in reg.list_runs()] == ["done"]
        assert time.monotonic() - started < 5
        assert json.loads((reg.agents_dir() / "r1.json").read_text())["status"] != "done"   # left to a later read
    finally:
        release.set()
        thread.join()
    reg.list_runs()
    assert json.loads((reg.agents_dir() / "r1.json").read_text())["status"] == "done"


def test_an_ended_run_gets_an_observed_end_time(monkeypatch):
    """A dead process never calls finish(), so 'ended, but no end time' is the COMMON case, not an
    edge one — and a timeline cannot draw an interval without one. The last byte the child wrote
    is an honest observed end: the last moment we know it was alive."""
    register_run(pid=999999)
    reg.raw_events_path("r1").write_text(
        '{"type":"result","subtype":"success","is_error":false,"total_cost_usd":0.2,'
        '"usage":{},"session_id":"s"}\n'
    )
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    run = reg.list_runs()[0]
    assert run.status == "done"
    assert run.finished_at is not None and run.finished_at >= run.started_at - 1


def test_a_running_run_is_never_given_an_end_time(monkeypatch):
    register_run()
    reg.raw_events_path("r1").write_text("{}\n")
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    assert reg.list_runs()[0].finished_at is None


def test_the_raw_stream_is_mirrored_into_a_provider_agnostic_file():
    """The panel cannot parse a vendor dialect, and teaching it every provider's JSON would
    duplicate the adapters in TypeScript. Python translates once; the panel reads one shape."""
    register_run()
    reg.raw_events_path("r1").write_text(
        '{"type":"system","subtype":"init","cwd":"/tmp","tools":[],"session_id":"s"}\n'
        '{"type":"result","subtype":"success","is_error":false,"total_cost_usd":0.3,'
        '"usage":{},"session_id":"s"}\n'
    )
    reg.read_events("r1")
    mirrored = [json.loads(l) for l in (reg.agents_dir() / "r1.jsonl").read_text().splitlines()]
    assert [m["kind"] for m in mirrored] == ["started", "done"]
    assert all("kind" in m and "text" in m for m in mirrored)  # the shape agents.ts expects


_CLAUDE_LINES = [
    '{"type":"system","subtype":"init","cwd":"/w","tools":[],"session_id":"s"}',
    '{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"Reading été."}],"usage":{"input_tokens":3,"output_tokens":2}},"session_id":"s"}',
    '{"type":"assistant","message":{"id":"m1","content":[{"type":"tool_use","id":"t1","name":"Read","input":{"file_path":"a.py"}}],"usage":{"input_tokens":3,"output_tokens":2}},"session_id":"s"}',
    '{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","content":"print(1)"}]},"session_id":"s"}',
    '{"type":"assistant","message":{"id":"m2","content":[{"type":"text","text":"Done."}],"usage":{"input_tokens":5,"output_tokens":1}},"session_id":"s"}',
    '{"type":"result","subtype":"success","is_error":false,"total_cost_usd":0.3,"usage":{},"session_id":"s"}',
]


@pytest.mark.parametrize("piece", [reg.StreamMirror.PIECE, 1, 300], ids=["taken-whole", "a-line-at-a-time", "some-lines-at-a-time"])
def test_the_live_mirror_built_from_appended_lines_equals_a_whole_rebuild(piece, monkeypatch):
    """The one process mirroring every live run reads only what each raw stream appended
    (`StreamMirror`); a whole re-parse per append was 0.8 s on an 8.7 MB stream. Pieces cut inside a
    line and inside a UTF-8 character, a message arriving mid-run: the mirror must read as `read_events`
    writes it, every step; the record carries the gauge its whole lines fold to as they arrive (Claude's
    window answered before its first turn: a real reply), as a whole read derives it."""
    monkeypatch.setattr(reg.StreamMirror, "PIECE", piece)
    for run_id in ("lead", "inc", "full"):
        register_run(run_id=run_id, name=run_id, provider="claude", task="t")
    window = (TESTS / "fixtures" / "agents" / "claude_context.jsonl").read_text().splitlines()[0]
    stream = ("\n".join([window, *_CLAUDE_LINES]) + "\n").encode()
    cuts = [0, 40, stream.index("é".encode()) + 1, stream.index(b"tool_use"), stream.index(b'"type":"user"'), stream.index(b"Done"), len(stream)]
    mirror = reg.StreamMirror("inc")

    def mirrored(run_id):
        # A message's recipient (and the id hashed from it) differs between the two runs by construction.
        return [{key: value for key, value in event.items() if key not in ("at", "to_run") and (key != "event_id" or event["kind"] != "message")}
                for event in _mirrored_events(run_id)]

    for step, (start, end) in enumerate(zip(cuts, cuts[1:])):
        for run_id in ("inc", "full"):
            with reg.raw_events_path(run_id).open("ab") as raw:
                raw.write(stream[start:end])
            if step == 3:
                reg.record_message(from_run="lead", to_run=run_id, text="also check b.py")
        mirror.refresh()
        gauge = reg.StreamDigest.of("", reg.read_events("full"), viewer="").context
        assert mirrored("inc") == mirrored("full"), f"step {step}"
        assert reg.ContextGauge.reported(dict(reg.get_run("inc"))) == reg.ContextGauge.reported(dict(gauge)), f"step {step}"
        assert step == 0 or reg.get_run("inc").context_window == 200_000
    assert [event["kind"] for event in mirrored("inc")][-1] == "done"
    assert reg.get_run("inc").provider_session_id == reg.get_run("full").provider_session_id == "s"


#: One turn of each provider's raw stream answering `text`.
_TURN = {
    "claude": lambda text: [_INIT, _said(text), {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": text}],
    "codex": lambda text: [{"type": "turn.started"}, {"type": "item.completed", "item": {"id": "i", "type": "agent_message", "text": text}},
                           {"type": "turn.completed", "usage": {}}],
}


@pytest.mark.parametrize(("provider", "openers", "reply", "quiet"), [
    # Only a report owing no reply opened the turn: its `NO_REPLY` reply is no answer.
    ("claude", [Relation.REPORT], NO_REPLY, True),
    ("claude", [Relation.REPORT, Relation.REPORT], f"  {NO_REPLY}\n", True),
    ("codex", [Relation.REPORT], NO_REPLY, True),
    # His message opened it: shown as written.
    ("claude", [None], NO_REPLY, False),
    # A report asking an answer, or his message beside the report.
    ("claude", [Relation.REPORT_ASKING], NO_REPLY, False),
    ("claude", [Relation.REPORT, None], NO_REPLY, False),
    # More than the marker: shown whole.
    ("claude", [Relation.REPORT], f"{NO_REPLY} The ranking moved.", False),
    # No message opened it (a resume): shown.
    ("claude", [], NO_REPLY, False),
])
def test_a_quiet_wake_reply_is_marked_in_every_mirror_and_says_nothing(provider, openers, reply, quiet):
    """A turn only « no reply » reports opened, answered with exactly `NO_REPLY`, is marked `quiet` on its text and its
    ending, alike in a whole read and in the live mirror; every other reply is left as written. A quiet reply is never
    the run's last line nor a part of its answer."""
    from galaius.agents.catalog.relations import closing_parts

    register_run(run_id="lead", name="lead", provider=provider, task="t")
    register_run(run_id="child", name="child", provider=provider, task="t")
    mirror = reg.StreamMirror("lead")
    write = lambda lines: reg.raw_events_path("lead").open("a").write("".join(json.dumps(line) + "\n" for line in lines))
    write(_TURN[provider]("First answer."))
    for relation in openers:
        reg.record_message_event(from_run="child" if relation else reg.PERSON_SENDER, to_run="lead", text="report", relation=relation)
    write(_TURN[provider](reply))
    mirror.refresh()
    events = reg.read_events("lead")
    second = events[next(index for index, event in enumerate(events) if event.kind == "done") + 1:]
    said = [event for event in second if event.kind in ("text", "done") and event.text.strip() == reply.strip()]
    assert said and all(event.quiet is quiet for event in said)
    assert [event.get("quiet", False) for event in _mirrored_events("lead")] == [event.quiet for event in events]
    assert any(event.kind == "text" for event in said)
    assert all(event.summary(viewer="lead") != reply.strip() for event in said) is quiet  # never the record's last line
    assert (reply.strip() in closing_parts(events)) is not quiet


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_new_lines_alone_are_merged_and_the_mirror_still_equals_a_whole_read(provider, monkeypatch):
    """Whatever moves between two looks (lines, a half line, a message, a queued one handed over late, a quiet wake, nothing), the live
    mirror reads as `read_events`; and while only the stream moves, the lines already merged are not merged again: whole at every line,
    a 40,000-line conversation cost its writer 0.1 to 0.2 s each time (2026-12-31)."""
    from galaius.agents import agent_queue

    for run_id in ("lead", "child"):
        register_run(run_id=run_id, name=run_id, provider=provider, task="t")
    mirror, whole = reg.StreamMirror("lead"), []
    merge = reg._interleave
    raw = lambda text: reg.raw_events_path("lead").open("a").write(text)
    turn = lambda text: "".join(json.dumps(line) + "\n" for line in _TURN[provider](text))
    report = lambda: reg.record_message_event(from_run="child", to_run="lead", text="report", relation=Relation.REPORT)
    queue = lambda: agent_queue.enqueue("lead", message_id=report(), sender="child")

    def hand_over():
        [item] = agent_queue.items_seen("lead")
        now = item.model_copy(update={"raw_index": len(reg.raw_events_path("lead").read_text().splitlines())})
        monkeypatch.setattr(agent_queue, "items_seen", lambda run_id: [now])

    half = turn("Half written.")
    #: (what happens before the look, whether the look may merge the whole again)
    steps = [
        (lambda: raw(turn("First.")), True), (lambda: raw(turn("Second.")), False), (lambda: raw(turn(NO_REPLY)), False),
        (report, True), (lambda: raw(turn(NO_REPLY)), True), (lambda: raw(turn("After the report.")), False),
        (lambda: raw(half[:-30]), True), (lambda: raw(half[-30:]), True), (lambda: raw(turn("Whole again.")), False),
        (queue, True), (lambda: raw(turn("x")), True),
        (hand_over, True), (lambda: raw(turn(NO_REPLY)), False), (lambda: None, False), (lambda: raw(turn("Last.")), False),
    ]
    for step, (happens, may_merge) in enumerate(steps):
        happens()
        monkeypatch.setattr(reg, "_interleave", lambda *given: whole.append(step) or merge(*given))
        mirror.refresh()
        monkeypatch.setattr(reg, "_interleave", merge)
        read = [{**json.loads(event.model_dump_json()), "at": None} for event in reg.read_events("lead")]
        assert [{**event, "at": None} for event in _mirrored_events("lead")] == read, f"step {step}"
        assert may_merge is not False or step not in whole, f"step {step} merged the whole again"


_NOTIFICATION = ('<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n'
                 '<summary>Background command "Wait for the build" completed (exit code 0)</summary>\n</task-notification>')


@pytest.mark.parametrize(("wake", "reply", "quiet"), [
    # A background task's end opened the turn (Claude Code's own notification, a user line): its `NO_REPLY` reply is no answer.
    (_NOTIFICATION, NO_REPLY, True),
    ("<system-reminder>\nThe task tools haven't been used recently.\n</system-reminder>", NO_REPLY, True),
    # More than the marker: shown whole.
    (_NOTIFICATION, f"{NO_REPLY} The build failed.", False),
    # He typed it: shown as written.
    ("Are we done?", NO_REPLY, False),
])
def test_a_reply_to_a_background_task_notification_is_quiet_and_the_notification_is_no_prompt(wake, reply, quiet):
    """Claude Code's notification (a background task ended) is a user line, never something he typed: it reads as the
    harness's input (`injected`, not a `prompt`), and the turn it alone opened answers `NO_REPLY` as a quiet wake."""
    register_run(run_id="note", name="note", provider="claude", task="t")
    mirror = reg.StreamMirror("note")
    user = lambda text: {"type": "user", "message": {"role": "user", "content": text}, "session_id": "s"}
    reg.raw_events_path("note").open("a").write("".join(json.dumps(line) + "\n" for line in [
        *_TURN["claude"]("First answer."), user(wake), _said(reply), {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": reply}]))
    mirror.refresh()
    events = reg.read_events("note")
    opened = next(event for event in events if event.text.strip() == wake.strip())
    assert opened.kind == ("prompt" if wake == "Are we done?" else "injected")
    said = [event for event in events if event.kind in ("text", "done") and event.text.strip() == reply.strip()]
    assert said and all(event.quiet is quiet for event in said)


def _wake_stream(name: str) -> list[str]:
    """A recorded Claude headless stream of a run woken by its background tasks (`tests/fixtures/agents/wake/<name>`)."""
    return (TESTS / "fixtures" / "agents" / "wake" / f"{name}.jsonl").read_text().splitlines()


#: A message of his, a report owing no reply, and a message of his written on the run with no queue holding it.
_HIS = {"from_run": reg.PERSON_SENDER, "text": "Are we done?"}
_REPORT = {"from_run": "peer", "text": "## peer — done", "relation": Relation.REPORT}
_UNQUEUED = {**_HIS, "queued": False}


def _followed(run_id: str, lines: list[str], sent: Mapping[int, dict] | None = None, handed: Collection[int] = (), unsaid: int | None = None) -> list[AgentEvent]:
    """`lines` written to run `run_id`'s raw stream one at a time, each followed by a mirror refresh. Ahead of line `n`,
    the message `sent[n]` is written to the run and queued for it, and for each `n` of `handed` the oldest one waiting is
    handed to it, as this PC's dispatcher and inbox hook claim it. A reader follows the mirror by byte offset, so every
    refresh only appends to it, and before line `unsaid` (every line by default) it never holds a `NO_REPLY` as something
    said. Returns the whole read at the end."""
    register_run(run_id=run_id, name=run_id, provider="claude", task="t")
    register_run(run_id="peer", name="peer", provider="claude", task="t")
    mirror = reg.StreamMirror(run_id)
    held = b""
    for index, line in enumerate(lines):
        if message := dict((sent or {}).get(index, {})):
            queued = message.pop("queued", True)
            message_id = reg.record_message_event(to_run=run_id, **message)
            if queued:
                agent_queue.enqueue(run_id, message_id=message_id, sender=message["from_run"])
        if index in handed:
            with reg.record_lock(run_id):
                assert agent_queue.claim_next_locked(run_id) is not None
        reg.raw_events_path(run_id).open("a").write(line + "\n")
        mirror.refresh()
        written = reg.events_path(run_id).read_bytes()
        assert written.startswith(held), f"line {index} rewrote what a reader already has"
        held = written
        if unsaid is None or index < unsaid:
            assert not [event for event in _mirrored_events(run_id) if event.get("text") == NO_REPLY and not event.get("quiet")], f"line {index}"
    events = reg.read_events(run_id)
    assert [(event["kind"], event.get("text"), event.get("quiet", False)) for event in _mirrored_events(run_id)] \
        == [(event.kind, event.text, event.quiet) for event in events]
    return events


@pytest.mark.parametrize(("stream", "shown"), [
    # The task ended between turns: its notification line, then the turn it opens (the shape of a web conversation's wake).
    ("task_end", ["LANCE"]),
    # It ended while the turn before was still writing: the next turn opens with no line of its own but its ending's word.
    ("mid_turn", ["A short story about a lighthouse."]),
    # A Monitor's event wakes it with no notification line at all, then its end with one.
    ("monitor", ["LANCE"]),
    # A wake answered with words shows them.
    ("words", ["LANCE", "La commande est finie."]),
])
def test_a_turn_only_a_task_end_opened_says_nothing_with_its_no_reply(stream, shown):
    """Real recorded streams (Claude Code 2.1.332): what a woken turn answered `NO_REPLY` is no answer, in the mirror as it
    grows and in a whole read; every other reply is left as written and stays the run's answer."""
    from galaius.agents.catalog.relations import closing_parts

    events = _followed("wake", _wake_stream(stream))
    assert [event.text for event in events if event.kind == "text" and not event.quiet] == shown
    assert NO_REPLY not in closing_parts(events) and closing_parts(events)[-1] == shown[-1]
    assert all(event.summary(viewer="wake") != NO_REPLY for event in events if event.text == NO_REPLY)
    # Its record's last line: the run reads ended, never the woken turn's start (« session up in … », shown for its answer once its PC is off).
    assert reg.StreamDigest.of("", events, viewer="wake").last == "done"
    assert Runs._final_text(events) == shown[-1]


def test_an_empty_woken_turn_leaves_his_answers_as_they_are():
    """A resume meets a background task the previous process left: the CLI first runs an empty woken turn, then answers him.
    Nothing of either answer is hidden or replaced."""
    from galaius.agents.catalog.relations import closing_parts

    first = _wake_stream("task_end")[:7]  # up to the first turn's ending: « LANCE »
    events = _followed("resumed", [*first, *_wake_stream("resume")], sent={len(first): {**_HIS, "text": "Answer exactly FAIT."}}, handed={len(first)})
    assert [event.text for event in events if event.kind == "text" and not event.quiet] == ["LANCE", "FAIT"]
    assert closing_parts(events) == ("LANCE", "FAIT")


@pytest.mark.parametrize("answer", ["Rome", NO_REPLY])
def test_a_question_still_waiting_gets_no_woken_reply_under_it(answer):
    """A recorded web conversation: asked while a background task was pending, the message waits; the task ends and wakes a
    turn that never had it, then the next turn is handed it. The woken `NO_REPLY` is never said, whatever he is answered."""
    lines = [line.replace('"Rome"', json.dumps(answer)) for line in _wake_stream("queued_question")]
    events = _followed("asked", lines, sent={7: _HIS}, handed={12}, unsaid=13)
    replies = [event for event in events if event.kind == "text"]
    assert [event.text for event in replies if not event.quiet][-2:] == ["LANCE", answer]
    assert [event.quiet for event in replies if event.text == NO_REPLY] == [True, False][:1 + (answer == NO_REPLY)]


def _turn(reply: str, woken: bool) -> list[str]:
    """A turn's stream lines: its start, its reply, its ending (`woken`: a background task's end opened it)."""
    origin = {"origin": {"kind": "task-notification", "producer": "session-task"}} if woken else {}
    return [json.dumps(line) for line in (_INIT, _said(reply), {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "result": reply, **origin})]


_SILENT, _WOKEN = _turn(NO_REPLY, woken=False), _turn(NO_REPLY, woken=True)
_CUT = _turn("Working on it.", woken=False)[:2]


@pytest.mark.parametrize(("lines", "sent", "handed", "quiet"), [
    # A turn nothing says a task opened (a run's first, a typed prompt its stream never shows).
    pytest.param(_SILENT, {}, (), [False], id="nothing-says-who"),
    # Handed to the woken turn while it ran: it answers him.
    pytest.param(_WOKEN, {1: _HIS}, {1}, [False], id="handed-while-it-ran"),
    # Written before or after the reply and still waiting: the woken turn never had it.
    pytest.param(_WOKEN, {1: _HIS}, (), [True], id="waiting-written-before-the-reply"),
    pytest.param(_WOKEN, {2: _HIS}, (), [True], id="waiting-written-after-the-reply"),
    # Handed once the reply was written (the turn still closing): that reply answered the task.
    pytest.param(_WOKEN, {2: _HIS}, {2}, [True], id="handed-after-the-reply"),
    # His message opens a turn.
    pytest.param(_SILENT, {0: _HIS}, {0}, [False], id="opens-the-turn"),
    # His message starts a process that first runs a former one's notice: that turn is not his, the next one is.
    pytest.param([*_WOKEN, *_SILENT], {0: _HIS}, {0}, [True, False], id="opens-the-turn-after-a-woken-one"),
    # The same after a turn cut before its ending.
    pytest.param([*_CUT, *_WOKEN, *_SILENT], {2: _HIS}, {2}, [True, False], id="after-a-cut-turn"),
    # A report written during his turn and handed to the next one opens that next turn alone.
    pytest.param([*_SILENT, *_SILENT], {0: _HIS, 1: _REPORT}, {0, 3}, [False, True], id="report-written-during-his-turn"),
    # A message no queue holds reaches the turn it is written in.
    pytest.param(_WOKEN, {1: _UNQUEUED}, (), [False], id="unqueued"),
    # More than the marker: shown whole.
    pytest.param(_turn(f"{NO_REPLY} The build failed.", woken=True), {}, (), [False], id="more-than-the-marker"),
    # Cut before its ending, the next turn following: nothing says who opened it.
    pytest.param([*_WOKEN[:2], *_turn("Next.", woken=False)], {}, (), [False], id="cut-before-its-ending"),
])
def test_a_no_reply_he_may_be_owed_is_shown(lines, sent, handed, quiet):
    events = _followed("owed", lines, sent=sent, handed=handed, unsaid=0)
    assert [event.quiet for event in events if event.kind == "text" and event.text.startswith(NO_REPLY)] == quiet


@pytest.mark.parametrize("watcher", ["mirror", "whole_read"])
def test_a_thinking_run_shows_its_thinking_growing_throttled_then_settled_per_turn(monkeypatch, watcher):
    """Owner 2026-10-16 « show thinking tokens being accumulated ? (without saturating the network) »: the record
    carries the turn's live estimate (Claude's `thinking_tokens` lines, never a transcript entry), written at most
    every `THINKING_EVERY` s while only it grows, then each turn's own count summed once it ends, as a whole read
    derives it. The same from the computer's runner re-reading it whole, when another process holds the mirror."""
    register_run(run_id="think", name="think", provider="claude", task="t")
    clock = [0.0]
    monkeypatch.setattr(reg.time, "monotonic", lambda: clock[0])
    mirror = reg.StreamMirror("think")
    tick = lambda delta: f'{{"type":"system","subtype":"thinking_tokens","estimated_tokens":{delta},"estimated_tokens_delta":{delta},"session_id":"s"}}'
    result = lambda thought: '{"type":"result","subtype":"success","is_error":false,"result":"ok","usage":{"output_tokens_details":{"thinking_tokens":%d}},"session_id":"s"}' % thought
    answer = '{"type":"assistant","message":{"id":"m%d","content":[{"type":"text","text":"ok"}]},"session_id":"s"}'
    steps = [  # when, lines appended, then (thinking_live, thinking_tokens) on the record
        (10.0, [_CLAUDE_LINES[0], tick(50), tick(150)], (200, None)),
        (10.5, [tick(100)], (200, None)),  # 0.5 s after its last write: held back
        (12.0, [tick(50)], (350, None)),
        (12.1, [answer % 1, result(604)], (None, 604)),  # settled at once, the estimate replaced by the turn's own count
        (14.0, [tick(80)], (80, 604)),
        (14.1, [answer % 2, result(100)], (None, 704)),
    ]
    for clock[0], lines, (live, settled) in steps:
        with reg.raw_events_path("think").open("ab") as raw:
            raw.write(("\n".join(lines) + "\n").encode())
        mirror.refresh() if watcher == "mirror" else reg.read_events("think")
        run = reg.get_run("think")
        assert (run.thinking_live, run.thinking_tokens if watcher == "mirror" else settled) == (live, settled), lines  # a whole read leaves the totals to the run's end
    assert reg.StreamDigest.of("", reg.read_events("think"), viewer="").context.thinking_tokens == 704
    assert [event.get("thinking_tokens") for event in _mirrored_events("think") if event["kind"] == "done"] == [604, 100]
    assert not any("thinking_live" in event or ("thinking_tokens" in event and event["kind"] != "done") for event in _mirrored_events("think"))


# ── the observed-at stamp: when galaius first SAW an event, not when the vendor sent it ────────
# The vendor writes no timestamps, so idleness used to be derived from the run's start time — an
# agent working for two minutes was stamped HELD and drawn asleep, the harder it worked the deader
# the building looked. galaius cannot know when the agent acted, but it observes the stream, so
# it stamps the moment it first saw each line — the honest clock for a watched workplace.


def _mirrored_events(run_id: str) -> list[dict]:
    return [json.loads(l) for l in reg.events_path(run_id).read_text().splitlines() if l.strip()]


def test_an_event_is_stamped_when_galaius_first_sees_it(monkeypatch):
    monkeypatch.setattr(reg.time, "time", lambda: 1000.0)
    reg._mirror_normalised("r", [AgentEvent(kind="text", text="one")])
    assert _mirrored_events("r")[0]["at"] == 1000.0


def test_an_event_keeps_the_time_it_was_FIRST_seen(monkeypatch):
    """The mirror is rewritten wholesale from a re-parse on every pass. Stamping the clock of the
    moment would move every event's time forward each time, which is the opposite of a timestamp."""
    monkeypatch.setattr(reg.time, "time", lambda: 1000.0)
    reg._mirror_normalised("r", [AgentEvent(kind="text", text="one")])

    monkeypatch.setattr(reg.time, "time", lambda: 2500.0)
    reg._mirror_normalised("r", [
        AgentEvent(kind="text", text="one"),
        AgentEvent(kind="tool", tool="Read", tool_input="a.py"),
    ])

    out = _mirrored_events("r")
    assert out[0]["at"] == 1000.0, "an event already seen was re-stamped with a later clock"
    assert out[1]["at"] == 2500.0, "a newly observed event takes the clock of the moment"


def test_a_message_and_a_refused_resume_keep_their_own_time_when_the_next_turn_runs(monkeypatch):
    """A resume refused at 17:23 read « 17:24 » once the next press ran: the mirror stamped every
    event anchored before the new turn's lines with the moment it first saw them."""
    register_run(run_id="r", name="r", provider="claude", task="t")
    with reg.raw_events_path("r").open("ab") as raw:
        raw.write(("\n".join(_CLAUDE_LINES[:2]) + "\n").encode())
    monkeypatch.setattr(reg.time, "time", lambda: 1000.0)
    reg.read_events("r")
    reg.record_message(from_run="operator", to_run="r", text="continue")
    reg.fail_turn("r", "resume refused: Dossier introuvable : ~/w/x.")
    monkeypatch.setattr(reg.time, "time", lambda: 1150.0)
    reg.record_message(from_run="operator", to_run="r", text="continue")
    with reg.raw_events_path("r").open("ab") as raw:
        raw.write(("\n".join(_CLAUDE_LINES[2:]) + "\n").encode())
    for read in (lambda: reg.read_events("r"), reg.StreamMirror("r").refresh):
        read()
        stamps = [(event["kind"], event["at"]) for event in _mirrored_events("r") if event["kind"] in {"message", "error"}]
        assert stamps == [("message", 1000.0), ("error", 1000.0), ("message", 1150.0)], stamps


def test_re_mirroring_an_unchanged_stream_rewrites_nothing(monkeypatch):
    """Carrying the stamps forward is also what keeps a settled run free: if every pass re-stamped,
    the payload would differ every time and the panel would re-read a finished run forever."""
    monkeypatch.setattr(reg.time, "time", lambda: 1000.0)
    events = [AgentEvent(kind="text", text="one")]
    reg._mirror_normalised("r", events)
    before = reg.events_path("r").stat().st_mtime_ns

    monkeypatch.setattr(reg.time, "time", lambda: 9999.0)
    reg._mirror_normalised("r", events)
    assert reg.events_path("r").stat().st_mtime_ns == before


def test_a_run_holding_a_usage_reading_is_written_once_whoever_reads_it_again():
    """Each read stamped the clock of the moment on the reading's `observed_at`: the whole file was written again at every read of
    every process, and each copy of it kept elsewhere was sent again."""
    register_run(run_id="r", name="r", provider="claude", task="t")
    usage = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"five_hour": {"utilization": 0.4, "resetsAt": 1798283485}, "seven_day": {"utilization": 0.1}}}}
    reg.raw_events_path("r").write_text("\n".join([_CLAUDE_LINES[0], json.dumps(usage), _CLAUDE_LINES[1]]) + "\n")
    reg.read_events("r")
    written, at = reg.events_path("r").read_bytes(), reg.events_path("r").stat().st_ino
    assert b"observed_at" in written
    for read in (lambda: reg.read_events("r"), reg.StreamMirror("r").refresh):   # another process's reads: nothing of the first is in memory
        read()
        assert (reg.events_path("r").read_bytes(), reg.events_path("r").stat().st_ino) == (written, at)
    with reg.raw_events_path("r").open("a") as raw:
        raw.write("\n".join(_CLAUDE_LINES[2:]) + "\n")
    reg.read_events("r")
    assert reg.events_path("r").read_bytes().startswith(written)


# ── the message ledger: who said what to whom ────────────────────────────────────────────────
# A sequence view (lanes per agent, time down, arrows between them) needs the EXCHANGE recorded,
# not just each side's monologue. So a message is written to BOTH transcripts — the sender's, so
# its own history shows what it asked for, and the recipient's, so the reply has context above it.


def test_a_message_lands_in_both_transcripts():
    register_run(run_id="a", name="lead")
    register_run(run_id="b", name="reviewer")
    reg.record_message(from_run="a", to_run="b", text="please review the diff")

    sent = [e for e in reg.read_events("a") if e.kind == "message"]
    got = [e for e in reg.read_events("b") if e.kind == "message"]
    assert sent and got, "an exchange invisible to one side is not an exchange"
    assert sent[0].to_run == "b" and got[0].from_run == "a"
    assert "review the diff" in got[0].text


def test_messages_are_listed_for_a_sequence_view():
    register_run(run_id="a", name="lead")
    register_run(run_id="b", name="reviewer")
    reg.record_message(from_run="a", to_run="b", text="one")
    reg.record_message(from_run="b", to_run="a", text="two")
    pairs = [(m.from_run, m.to_run, m.text) for m in reg.messages()]
    assert pairs == [("a", "b", "one"), ("b", "a", "two")], "order is the whole point of a sequence"


def test_a_message_to_an_unknown_run_is_refused():
    register_run(run_id="a")
    assert reg.record_message(from_run="a", to_run="ghost", text="hi") is False


def test_a_message_survives_a_run_that_has_a_raw_vendor_stream():
    """The real-world case the tests above miss: once a run has its own vendor transcript, that
    stream is authoritative and the mirror is rewritten from it — so a message appended into the
    mirror would be silently clobbered. Messages live beside the stream, not inside it."""
    register_run(run_id="a", name="lead")
    register_run(run_id="b", name="reviewer")
    reg.raw_events_path("b").write_text(
        '{"type":"system","subtype":"init","cwd":"/tmp","tools":[],"session_id":"s"}\n'
    )
    reg.record_message(from_run="a", to_run="b", text="please review")
    reg.read_events("b")  # forces the mirror rewrite

    kinds = [e.kind for e in reg.read_events("b")]
    assert "message" in kinds, "the message was lost behind the vendor stream"
    assert "started" in kinds, "the vendor's own events must still be there"


# ── which PROJECT a run belongs to ───────────────────────────────────────────────────────────
# Grouping on the working directory's basename splits one repo across several groups the moment
# an agent runs in a subfolder — "src" and "tests" appear as separate projects. The repo root is
# the unit people actually mean by "project".


def test_the_project_is_the_repo_root_not_the_working_subfolder(tmp_path):
    repo = tmp_path / "my-repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "src" / "deep"
    sub.mkdir(parents=True)
    assert reg.project_for(str(sub)) == "my-repo"


def test_a_directory_outside_any_repo_falls_back_to_its_own_name(unversioned_tmp_path):
    plain = unversioned_tmp_path / "scratch"
    plain.mkdir()
    assert reg.project_for(str(plain)) == "scratch"


def test_a_registered_run_carries_its_project(tmp_path):
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    work = repo / "pkg"
    work.mkdir()
    register_run(run_id="r9", cwd=str(work))
    assert reg.list_runs()[0].project == "proj"


def test_an_empty_cwd_has_no_project_rather_than_a_wrong_one():
    assert reg.project_for("") == ""


# ── A project is the REPO, not the nearest folder with a manifest ───────────────────────────
# "Project detection is folder level" — reported, fixed, and STILL folder level: a package
# manifest counted as a project root, so a repo's own sub-package filed as a separate project and
# one repo's agents were split across two groups in the panel.


def test_a_sub_package_belongs_to_its_repo_not_to_itself(tmp_path):
    repo = tmp_path / "myrepo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "vscode-extension"
    sub.mkdir()
    (sub / "package.json").write_text("{}")
    assert reg.project_for(str(sub)) == "myrepo"


def test_a_nested_manifest_several_levels_down_still_resolves_to_the_repo(tmp_path):
    repo = tmp_path / "myrepo"
    (repo / ".git").mkdir(parents=True)
    deep = repo / "services" / "api"
    deep.mkdir(parents=True)
    (deep / "pyproject.toml").write_text("")
    assert reg.project_for(str(deep)) == "myrepo"


def test_a_package_with_no_repo_around_it_is_still_its_own_project(unversioned_tmp_path):
    """Not everything is version controlled — a bare package must not fall back to a home dir."""
    pkg = unversioned_tmp_path / "loose-tool"
    pkg.mkdir()
    (pkg / "pyproject.toml").write_text("")
    assert reg.project_for(str(pkg)) == "loose-tool"


def test_the_repo_root_itself_resolves_to_itself(tmp_path):
    repo = tmp_path / "myrepo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pyproject.toml").write_text("")
    assert reg.project_for(str(repo)) == "myrepo"


# ── Forgetting a run ────────────────────────────────────────────────────────────────────────
# Nothing could ever remove a run, so the panel grew forever: every agent ever spawned stayed
# listed with its transcript and raw stream on disk. A list backed by an unbounded collection is
# only usable for as long as you have not used it much.


def _finished(run_id="r1", name="reviewer"):
    run = reg.register(run_id=run_id, name=name, provider="claude", task="t", pid=None)
    reg.finish(run_id, exit_code=0, first=0)
    return run


def test_forgetting_a_run_removes_it_and_everything_it_wrote(tmp_path, monkeypatch):
    _finished()
    reg.raw_events_path("r1").write_text("{}\n")
    reg.messages_path("r1").write_text("{}\n")
    assert reg.forget("r1") is True
    assert not any(p.exists() for p in (reg.raw_events_path("r1"), reg.messages_path("r1")))
    assert [r.run_id for r in reg.list_runs()] == []


def test_a_RUNNING_agent_is_never_forgotten(tmp_path, monkeypatch):
    """Removing a live run's record would orphan the process: still working, now invisible."""
    reg.register(run_id="live", name="worker", provider="claude", task="t", pid=os.getpid())
    assert reg.forget("live") is False
    assert [r.run_id for r in reg.list_runs()] == ["live"]


def test_clearing_finished_leaves_the_running_ones_alone(tmp_path, monkeypatch):
    _finished("done1")
    _finished("done2")
    reg.register(run_id="live", name="worker", provider="claude", task="t", pid=os.getpid())
    assert sorted(reg.clear_finished()) == ["done1", "done2"]
    assert [r.run_id for r in reg.list_runs()] == ["live"]


def test_clearing_accepts_the_short_id_the_tool_prints(tmp_path, monkeypatch):
    _finished("abcd1234-0000-0000-0000-000000000000")
    assert reg.forget("abcd1234") is True


# ── What a run IS, not just what it said ────────────────────────────────────────────────────
# "What i want is to be able to view an active running agent, context, system prompt (a file link
# is enough), basically everything" — none of that was recorded. A run knew its name but not WHICH
# definition produced it, so there was nothing to link to, and token use was thrown away.


def test_a_run_remembers_the_definition_it_was_spawned_from(tmp_path, monkeypatch):
    run = reg.register(run_id="r1", name="code-reviewer", provider="claude", task="t",
                       pid=None, agent="code-reviewer")
    assert run.agent == "code-reviewer"
    assert reg.list_runs()[0].agent == "code-reviewer"


def test_a_run_with_no_definition_says_so_rather_than_guessing(tmp_path, monkeypatch):
    assert reg.register(run_id="r1", name="claude", provider="claude", task="t", pid=None).agent is None


def test_the_definition_file_is_where_the_system_prompt_lives(tmp_path, monkeypatch):
    """A file link is all he asked for, so the panel needs the path — resolved by the provider,
    since only it knows where its definitions live."""
    definitions = tmp_path / ".claude" / "agents"
    definitions.mkdir(parents=True)
    (definitions / "code-reviewer.md").write_text("---\nname: code-reviewer\n---\n")
    run = reg.register(run_id="r1", name="code-reviewer", provider="claude", task="t", pid=None,
                       agent="code-reviewer")
    assert run.definition_path == str(definitions / "code-reviewer.md")
    assert reg._read_record("r1").definition_path == str(definitions / "code-reviewer.md")


def test_no_definition_means_no_path_rather_than_a_broken_link(tmp_path, monkeypatch):
    assert reg.register(run_id="r1", name="claude", provider="claude", task="t", pid=None).definition_path is None


def test_token_use_accumulates_so_context_size_is_visible(tmp_path, monkeypatch):
    """"context" — you cannot see how much a running agent has consumed without this."""
    reg.register(run_id="r1", name="a", provider="claude", task="t", pid=None)
    for _ in range(2):
        reg.append_event("r1", AgentEvent(kind="text", text="x", usage=TokenCounts(input=10, output=20, cache_read=60, cache_write=30)))
    folded = reg.get_run("r1")
    healed = reg.list_runs()[0]
    assert healed.usage == TokenCounts(input=20, output=40, cache_read=120, cache_write=60)
    assert folded.usage == healed.usage, "the live fold and the self-heal must agree on every token figure"


def test_tokens_accumulate_for_a_run_with_a_raw_vendor_stream(tmp_path, monkeypatch):
    """Cost was summed from the parsed stream but tokens were not, so every real run showed its
    price and nothing about how much context it had actually used."""
    reg.register(run_id="r1", name="a", provider="claude", task="t", pid=None)
    raw = reg.raw_events_path("r1")
    raw.parent.mkdir(parents=True, exist_ok=True)
    block_line = json.dumps({
        "type": "assistant", "session_id": "s",
        "message": {"id": "msg_1", "role": "assistant", "content": [{"type": "text", "text": "hi"}],
                    "usage": {"input_tokens": 500, "cache_read_input_tokens": 300,
                              "output_tokens": 1}},
    })
    result_line = json.dumps({
        "type": "result", "session_id": "s", "total_cost_usd": 0.5,
        "usage": {"input_tokens": 500, "cache_read_input_tokens": 300, "output_tokens": 40},
        "modelUsage": {"m": {"inputTokens": 500, "cacheReadInputTokens": 300,
                             "cacheCreationInputTokens": 0, "outputTokens": 40}},
    })
    # One message's usage repeats on every content-block line; counted once.
    raw.write_text("\n".join([block_line, block_line, result_line]) + "\n")
    assert reg.finish("r1", exit_code=0, first=0)
    stored = reg.get_run("r1")  # complete at termination, before anything lists runs
    assert (stored.usage.prompt, stored.usage.cache_read, stored.usage.output) == (800, 300, 40)
    assert stored.cost_usd == 0.5


# ── A detached run that finished cleanly is not a crash ─────────────────────────────────────
# `agents spawn` returns immediately, so nobody is left waiting to record the exit code. Status
# was inferred from the pid alone, so every detached run read as "interrupted" the moment it finished
# — measured live: a tester that reported "68 passed" was shown with a crash warning.


@pytest.mark.parametrize(
    "raw_line, expected_status",
    [
        pytest.param(
            {"type": "result", "subtype": "success", "is_error": False,
             "session_id": "s", "stop_reason": "end_turn"},
            "done", id="stream_ended_cleanly",
        ),
        pytest.param(
            {"type": "result", "subtype": "error", "is_error": True, "session_id": "s"},
            "failed", id="stream_ended_in_error",
        ),
        pytest.param(
            {"type": "assistant", "session_id": "s",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "half way"}]}},
            "interrupted", id="stream_stopped_mid_stream",
        ),
    ],
)
def test_status_is_derived_from_how_the_raw_vendor_stream_ended(
    tmp_path, monkeypatch, raw_line, expected_status
):
    """`agents spawn` returns immediately, so nobody is left waiting to record the exit code.
    Status derived from the pid alone reads every detached run as crashed the moment it finishes
    — measured live: a tester that reported "68 passed" was shown with a crash warning. The real
    crash must still read as one: no terminal line anywhere in the stream."""
    reg.register(run_id="r1", name="tester", provider="claude", task="t", pid=999_999)
    raw = reg.raw_events_path("r1")
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(json.dumps(raw_line) + "\n")
    assert [r for r in reg.list_runs() if r.run_id == "r1"][0].status == expected_status


@pytest.mark.parametrize("stored, process_alive, ended, expected", [
    ("waiting", False, True, "done"),          # 2026-11-21: finished probe runs read `waiting` for good, counted live by the gates
    ("done", False, True, "done"),             # a settled record is never revived to `waiting` by a reader
    ("waiting", False, False, "interrupted"),  # cut off while it rested or asked: only a resume reads its next message
    ("waiting", True, True, "waiting"),        # resting between turns with its process: the one case `waiting` is true
    ("waiting", True, False, "waiting"),
], ids=["ended-dead", "terminal-dead", "no-ending-dead", "ended-alive", "no-ending-alive"])
def test_a_conversation_reads_waiting_only_while_its_process_lives(stored, process_alive, ended, expected):
    pid = os.getpid() if process_alive else 999_999
    reg.save_run(reg.AgentRun(run_id="c1", kind="conversation", provider="codex", name="conversation", cwd=str(Path.cwd()),
                              root_run_id="c1", provider_session_id="c1", connection="local_session", started_at=1, pid=pid))
    if ended:
        reg.append_event("c1", AgentEvent(kind="done", status="completed", at=10))
    reg._update_fields("c1", {"status": stored, "finished_at": 10 if ended else None})
    assert [run for run in reg.list_runs() if run.run_id == "c1"][0].status == expected
    assert reg.get_run("c1").status == expected, "the record is settled on disk, not only in the listing"


def test_the_daemons_sweep_settles_a_conversation_left_waiting_with_no_process():
    for run_id, pid in (("gone", 999_999), ("alive", os.getpid())):
        reg.save_run(reg.AgentRun(run_id=run_id, kind="conversation", provider="codex", name="conversation", cwd=str(Path.cwd()),
                                  root_run_id=run_id, provider_session_id=run_id, connection="local_session", started_at=1, pid=pid,
                                  status="waiting"))
    assert {run.run_id: run.status for run in reg.settle_gone()} == {"gone": "interrupted"}
    assert (reg.get_run("gone").status, reg.get_run("alive").status) == ("interrupted", "waiting")


# --- Someone else's sessions belong to a project too ------------------------------------------
#
# "i have agents in the 'sheets' folder elsewhere, and i can't change and see how they work."
# Foreign runs — the user's own editor windows — were built straight from the discovery payload
# with a cwd and NO project, while every registered run gets one at registration. So the panel's
# workspace switcher, which groups by project, could never offer the folder those sessions were
# actually working in: they were visible in the flat list and unreachable by workspace.


def test_a_foreign_session_is_filed_under_the_project_it_is_working_in(monkeypatch, tmp_path):
    sheets = tmp_path / "dev" / "xp" / "sheets"
    (sheets / ".git").mkdir(parents=True)

    monkeypatch.setattr(reg, "_discover_foreign", lambda: [
        {"sessionId": "s-1", "name": "sheets-ab", "cwd": str(sheets), "kind": "interactive"},
    ])
    found = [r for r in reg.list_runs(include_foreign=True) if r.run_id == "s-1"]
    assert found, "the foreign session vanished"
    assert found[0].project == "sheets", (
        f"filed under {found[0].project!r} — the workspace switcher groups by project, so an "
        "unfiled session cannot be reached by folder")


def test_a_foreign_session_with_no_cwd_claims_no_project(monkeypatch, tmp_path):
    """An unknown directory must not be guessed into a project: a wrong grouping silently merges
    unrelated work, which is worse than an ungrouped row.

    Asserted against a sibling that DOES have a cwd, in the same call. `project` defaults to "",
    so checking the empty case alone passed identically with the stamping reverted — it proved the
    default, not the behaviour.
    """
    somewhere = tmp_path / "dev" / "thing"
    (somewhere / ".git").mkdir(parents=True)
    monkeypatch.setattr(reg, "_discover_foreign", lambda: [
        {"sessionId": "s-2", "name": "nowhere", "cwd": "", "kind": "interactive"},
        {"sessionId": "s-3", "name": "somewhere", "cwd": str(somewhere), "kind": "interactive"},
    ])
    runs = {r.run_id: r for r in reg.list_runs(include_foreign=True)}
    assert runs["s-3"].project == "thing", "the stamping is not happening at all"
    assert runs["s-2"].project == "", "an unknown directory was guessed into a project"


def test_one_shape_for_a_discovered_session(monkeypatch, tmp_path):
    """The record was built twice — once in `list_runs`, once in the CLI's `agents discovered` —
    with the same nine fields, the same `sid[:8]` fallback and the same millisecond division. Add a
    field to AgentRun and the CLI's JSON silently lacks it, and the panel reading that JSON never
    notices. Both paths go through `AgentRun.from_foreign` now; this pins that they agree.
    """
    where = tmp_path / "dev" / "thing"
    (where / ".git").mkdir(parents=True)
    raw = {"sessionId": "s-9", "name": "win", "cwd": str(where), "kind": "interactive",
           "pid": 77, "startedAt": 1_700_000_000_000}

    built = reg.AgentRun.from_foreign(raw)
    assert built is not None
    assert (built.run_id, built.name, built.project, built.pid) == ("s-9", "win", "thing", 77)
    assert built.foreign is True and built.status == "foreign"
    assert built.started_at == 1_700_000_000.0, "milliseconds must become seconds exactly once"

    monkeypatch.setattr(reg, "_discover_foreign", lambda: [raw])
    listed = [r for r in reg.list_runs(include_foreign=True) if r.run_id == "s-9"]
    assert listed and listed[0].model_dump() == built.model_dump(), (
        "the listing builds a different record than from_foreign does")


def test_a_discovered_session_with_no_id_is_not_a_run(monkeypatch, tmp_path):
    assert reg.AgentRun.from_foreign({"name": "nameless"}) is None


# ───────────── Definition link (formerly test_agent_definition_link.py) ────────────────────────
#
# Alan asked to see, for a running agent, "context, system prompt (a file link is enough)". The
# registry has known where a definition's system prompt lives since the `agent` field was added,
# but the path was only resolvable from Python — while the VS Code panel reads records off disk.
# Recording it ON the run makes it reachable to every reader.


@pytest.fixture
def definition_link_home(tmp_path, monkeypatch):
    """A fake definitions directory, so PROVIDERS['claude'].definition_path can be steered per
    test. `.galaius` is created up front because `CatalogConnection.path()` writes there without
    creating the parent — conftest sets HOME here but does not populate the layout."""
    monkeypatch.setattr(reg, "agents_dir", lambda: tmp_path / "agents")
    (tmp_path / ".galaius").mkdir(exist_ok=True)


def test_a_run_that_IS_an_agent_records_where_its_system_prompt_lives(definition_link_home, monkeypatch, tmp_path):
    definition = tmp_path / "visual-critic.md"
    definition.write_text("# visual critic\n")
    monkeypatch.setattr(
        reg.PROVIDERS["claude"], "definition_path", lambda agent: definition if agent == "visual-critic" else None
    )

    run = reg.register(
        run_id="rDL1", pid=1, provider="claude", name="visual-critic", agent="visual-critic"
    )

    assert run.definition_path == str(definition)
    assert reg._read_record("rDL1").definition_path == str(definition), "and it survives the round trip"


def test_a_plain_run_records_no_definition(definition_link_home):
    run = reg.register(run_id="rDL2", pid=2, provider="claude", name="a task")
    assert run.definition_path is None


def test_an_agent_whose_definition_file_is_missing_records_nothing(definition_link_home, monkeypatch):
    monkeypatch.setattr(reg.PROVIDERS["claude"], "definition_path", lambda agent: None)
    run = reg.register(run_id="rDL3", pid=3, provider="claude", name="x", agent="ghost")
    assert run.definition_path is None, "a link to a file that does not exist is worse than none"


def test_a_record_written_before_the_field_existed_is_backfilled(definition_link_home, monkeypatch, tmp_path):
    """Otherwise the client has to keep its own copy of where a provider stores definitions —
    which is the vendor hard-coding this change exists to remove. Records already on disk are
    repaired on read instead, so the guess has nobody left to serve."""
    definition = tmp_path / "researcher.md"
    definition.write_text("# researcher\n")
    monkeypatch.setattr(reg.PROVIDERS["claude"], "definition_path", lambda agent: definition)

    run = reg.register(run_id="rDL4-old", pid=1, provider="claude", name="researcher", agent="researcher")
    stored = reg._record_path("rDL4-old")
    stored.write_text(run.model_dump_json(exclude={"definition_path"}))

    assert reg._read_record("rDL4-old").definition_path == str(definition)
    assert "definition_path" not in stored.read_text(), "reading history does not rewrite its provenance"


def test_server_mode_preserves_retired_history_without_catalog_lookup(definition_link_home, monkeypatch, tmp_path):
    reg.CatalogConnection.path().write_text('{}')
    def unexpected_lookup(agent):
        raise AssertionError('history must not resolve roles against a live catalog')
    monkeypatch.setattr(reg.PROVIDERS['claude'], 'definition_path', unexpected_lookup)
    run = reg.AgentRun(run_id='old-retired', provider='claude', name='retired', agent='retired')
    directory = reg.agents_dir()
    directory.mkdir()
    (directory / 'old-retired.json').write_text(run.model_dump_json(exclude={'definition_path'}))
    (directory / 'old-retired.json').chmod(0o600)
    assert reg._read_record('old-retired').definition_path is None
    assert reg.resolve_run_id('old-retired') == 'old-retired'


def test_backfill_does_not_touch_a_plain_run(definition_link_home, monkeypatch, tmp_path):
    monkeypatch.setattr(reg.PROVIDERS["claude"], "definition_path", lambda agent: tmp_path / "x.md")
    reg.register(run_id="rDL-plain", pid=1, provider="claude", name="a task")
    before = reg._record_path("rDL-plain").read_text()
    assert reg._read_record("rDL-plain").definition_path is None
    assert reg._record_path("rDL-plain").read_text() == before, "no pointless rewrite"


# ── A LATE quota refusal (after the post-spawn probe window) must still cool the model down ──
# `run_agent`'s `_quota_probe` only watches the first few seconds after spawn — a refusal minutes
# into a working run arrives only in the child's own event stream, read through `read_events`'s
# REPARSE path (`mirror_while_alive` polls it repeatedly). `append_event`'s built-in quota catch
# never fires there — nothing calls `append_event` for an ordinary process-kind run, live or
# resumed; it is reachable only from the interactive local_session `_ConversationProjector`. Three
# real runs died on the same refusal in one machine-restart-adjacent morning and `quota-usage.json`
# never got a fresh entry — the next dispatch picked the same cooled model and died again.


def _claude_error_stream(text: str) -> str:
    """The real shape a Claude `-p --output-format stream-json` refusal ends on: an assistant
    turn, then a `result` line with `is_error: true` — exactly what `ClaudeCodeProvider.parse`
    turns into `AgentEvent(kind="error", text=...)`, matching the captured evidence
    (`~/.galaius/out/agents/4d1afafb*.jsonl` et al.)."""
    return (
        json.dumps({"type": "assistant", "session_id": "SID", "message": {
            "content": [{"type": "text", "text": "working on it"}], "usage": {}}}) + "\n"
        + json.dumps({"type": "result", "is_error": True, "session_id": "SID", "result": text}) + "\n"
    )


def _claude_answer_stream() -> str:
    """A Claude `-p` run that ended on its model's answer: the tokens it read and wrote, then success."""
    usage = {"input_tokens": 5, "output_tokens": 7}
    return (
        json.dumps({"type": "assistant", "session_id": "SID", "message": {
            "model": "claude-fable-5-1", "content": [{"type": "text", "text": "done"}], "usage": usage}}) + "\n"
        + json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "SID",
                      "result": "done", "usage": usage}) + "\n"
    )


def test_a_late_refusal_ending_a_fresh_run_records_a_cooldown():
    from galaius.agents.limits import quota

    reg.register(run_id="late1", pid=222, provider="claude", name="w",
                agent="web-researcher", model="claude-fable-5-1")
    reg.raw_events_path("late1").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("late1").write_text(_claude_error_stream(
        "You've reached your Fable limit. Switch to another model, or manage usage credits."
    ))
    assert quota.blocked_until("claude", "claude-fable-5-1") is None, "sanity: nothing recorded yet"

    token = reg.get_run("late1").lifecycle_token
    assert reg.finish("late1", exit_code=1, first=0, expected_pid=222, expected_lifecycle_token=token) is True

    assert quota.blocked_until("claude", "claude-fable-5-1") is not None, \
        "the late refusal in this run's own event stream never cooled its model down"


def test_a_late_model_refusal_is_remembered_against_the_login_that_heard_it():
    """2026-10-15: a `--provider codex` launch picked `gpt-6-astra`, the ChatGPT account answered
    « The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT account. » past the
    launch's own probe window, nothing was recorded, and every next launch spent another child on
    the same model the account cannot run. A LATE refusal of the model to this login is remembered
    here exactly as a late quota refusal is — against the login (`record_unsupported`), never as a
    quota block."""
    from galaius.agents.limits import quota

    reg.register(run_id="late-unsupported", pid=555, provider="codex", name="w",
                agent="app-engineer", model="gpt-6-astra", login="chatgpt-account")
    reg.raw_events_path("late-unsupported").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("late-unsupported").write_text(json.dumps({
        "type": "error",
        "message": '{"type":"error","status":400,"error":{"type":"invalid_request_error","message":'
                   '"The \'gpt-6-astra\' model is not supported when using Codex with a ChatGPT account."}}',
    }) + "\n")

    token = reg.get_run("late-unsupported").lifecycle_token
    assert reg.finish("late-unsupported", exit_code=1, first=0, expected_pid=555, expected_lifecycle_token=token) is True

    assert quota.unsupported_until("codex", "gpt-6-astra", login="chatgpt-account") is not None, \
        "the login the vendor refused the model to never remembered it; the next launch offers it again"
    assert quota.unsupported_until("codex", "gpt-6-astra", login="another login") is None
    assert quota.blocked_until("codex", "gpt-6-astra") is None, "a model refused to a login is no quota block"


def test_a_late_refusal_ending_a_RESUMED_run_records_a_cooldown():
    """A resumed turn re-registers a fresh pid/lifecycle via `begin_turn` (what
    `launch_continuation` does before spawning) and appends to the SAME raw stream — the shape
    `agents send` produces. The refusal arrives on this second turn, after the first turn's own
    successful reply, exactly like the captured evidence's resumed run
    (`e3655140*` — a queued `agents send` delivery that died on the same Fable refusal)."""
    from galaius.agents.limits import quota

    reg.register(run_id="late2", pid=111, provider="claude", name="w",
                agent="app-engineer", model="claude-fable-5-1")
    reg.raw_events_path("late2").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("late2").write_text(json.dumps({
        "type": "result", "is_error": False, "session_id": "SID", "result": "first turn ok",
    }) + "\n")
    reg.finish("late2", exit_code=0, first=0, expected_pid=111,
              expected_lifecycle_token=reg.get_run("late2").lifecycle_token)
    assert quota.blocked_until("claude", "claude-fable-5-1") is None, "a clean turn must not cool anything"

    resumed = reg.begin_turn("late2", pid=333, model="claude-fable-5-1")
    assert resumed is not None and resumed.lifecycle_token
    with reg.raw_events_path("late2").open("a") as f:
        f.write(_claude_error_stream(
            "You've reached your Fable limit. Switch to another model, or manage usage credits."
        ))

    assert reg.finish(
        "late2", exit_code=1, first=0, expected_pid=333, expected_lifecycle_token=resumed.lifecycle_token,
    ) is True

    assert quota.blocked_until("claude", "claude-fable-5-1") is not None, \
        "a resumed run's late refusal never cooled its model down"


def test_a_late_refusal_on_an_ORPHANED_run_records_a_cooldown_exactly_once():
    """`agents spawn` deliberately detaches — "the child leads its own session ... so it outlives
    this process" (`run.py::run_agent` docstring) — so its `_reap()` asyncio task dies WITH the
    spawning CLI process, and `finish()` never runs at all: exit_code stays `None` forever. The
    ONLY place such an orphaned run's ending is ever noticed is the LAZY self-heal in `_derive`
    (triggered by any later `list_runs()` — a panel refresh, `agents list`). Two of the three real
    runs that died on the same refusal had exactly this shape (`exit_code: None` in their `.json`).
    Read repeatedly (as a panel polls), it must record the cooldown ONCE, never re-extend it
    forever."""
    from galaius.agents.limits import quota

    reg.register(run_id="orphan1", pid=999999, provider="claude", name="w",
                agent="visual-critic", model="claude-fable-5-1")
    reg.raw_events_path("orphan1").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("orphan1").write_text(_claude_error_stream(
        "You've reached your Fable limit. Switch to another model, or manage usage credits."
    ))
    # No `reg.finish(...)` call at all — the orphaned shape: exit_code stays None, nothing ever
    # reaped this run's real process end.
    assert quota.blocked_until("claude", "claude-fable-5-1") is None

    first_pass = reg.list_runs()
    found = next(r for r in first_pass if r.run_id == "orphan1")
    assert found.status == "failed" and found.exit_code is None
    first_deadline = quota.blocked_until("claude", "claude-fable-5-1")
    assert first_deadline is not None, "the self-healed orphaned run never cooled its model down"

    # A second, later read (the panel polling again) must not keep pushing the cooldown forward.
    reg.list_runs()
    reg.list_runs()
    assert quota.blocked_until("claude", "claude-fable-5-1") == first_deadline


@pytest.mark.parametrize("ended", ["error", "done"])
def test_a_run_settled_long_after_it_ended_speaks_for_that_moment_not_now(ended):
    """2026-10-10: re-deriving day-old runs that ended on « You've hit your session limit » timed each
    refusal at the re-derive, and claude-opus-5-5, serving all along, was benched an hour. A refusal
    counts from when its run ended; an answer clears only what was heard before it."""
    day_ago = time.time() - 86400
    if ended == "done":
        quota.record_refusal("claude", "claude-fable-5-1")  # heard now: an older answer must not clear it
    reg.register(run_id="stale1", pid=999999, provider="claude", name="w", agent="tester", model="claude-fable-5-1")
    reg.raw_events_path("stale1").write_text(
        _claude_error_stream("You've hit your session limit · resets 5:20pm (Europe/Paris)") if ended == "error"
        else _claude_answer_stream())
    os.utime(reg.raw_events_path("stale1"), (day_ago, day_ago))
    reg._update_fields("stale1", {"status": "interrupted", "finished_at": day_ago})

    assert next(run for run in reg.list_runs() if run.run_id == "stale1").status == ("failed" if ended == "error" else "done")
    assert (quota.blocked_until("claude", "claude-fable-5-1") is None) is (ended == "error")


def test_an_unreaped_run_answering_after_a_refusal_clears_it():
    quota.record_refusal("claude", "claude-fable-5-1")
    reg.register(run_id="served1", pid=999999, provider="claude", name="w", agent="tester", model="claude-fable-5-1")
    reg.raw_events_path("served1").write_text(_claude_answer_stream())
    reg.list_runs()
    assert quota.blocked_until("claude", "claude-fable-5-1") is None


def test_a_clean_finish_records_no_cooldown():
    from galaius.agents.limits import quota

    reg.register(run_id="late3", pid=444, provider="claude", name="w",
                agent="tester", model="claude-fable-5-1")
    reg.raw_events_path("late3").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("late3").write_text(json.dumps({
        "type": "result", "is_error": False, "session_id": "SID", "result": "all done",
    }) + "\n")
    reg.finish("late3", exit_code=0, first=0, expected_pid=444,
              expected_lifecycle_token=reg.get_run("late3").lifecycle_token)
    assert quota.blocked_until("claude", "claude-fable-5-1") is None


def test_polling_live_runs_rereads_only_records_written_since(monkeypatch):
    """The MCP server polls every second over the whole store; a settled record is read once."""
    import os
    from tests.support import register_run

    register_run("settled", name="s", provider="claude", task="t", pid=None)
    register_run("live", name="l", provider="claude", task="t", pid=os.getpid())
    assert [r.run_id for r in reg.running_runs()] == ["live"]

    reads: list[str] = []
    real = reg._read_record
    monkeypatch.setattr(reg, "_read_record", lambda run_id: reads.append(run_id) or real(run_id))
    assert [r.run_id for r in reg.running_runs()] == ["live"]
    assert reads == []

    reg.finish("live", exit_code=0, first=0)
    reads.clear()
    assert reg.running_runs() == []
    assert reads == ["live"]


def test_a_run_whose_process_is_gone_is_looked_at_once_until_its_record_moves(monkeypatch):
    """An interrupted run's process never comes back under its pid: 3,600 such records asked the system about theirs at every
    look (40 ms each time, every few seconds). Its record written again is looked at again."""
    import os

    gone = {"provider": "claude", "name": "r", "cwd": str(Path.cwd()), "started_at": 1.0, "status": "interrupted"}
    reg.save_run(reg.AgentRun(run_id="gone", pid=os.getpid(), pid_started=1.0, **gone))
    reg.save_run(reg.AgentRun(run_id="undated", pid=999_999, status="running", **{k: v for k, v in gone.items() if k != "status"}))
    looked: list[str] = []
    real = reg._status_for
    monkeypatch.setattr(reg, "_status_for", lambda run: looked.append(run.run_id) or real(run))
    assert reg.running_runs() == [] and set(looked) == {"gone", "undated"}
    looked.clear()
    assert reg.running_runs() == [] and looked == ["undated"], "a pid with no start on record could name a later process"
    reg.save_run(reg.get_run("gone").model_copy(update={"pid_started": reg.process_started(os.getpid())}))
    assert [run.run_id for run in reg.running_runs()] == ["gone"], "resumed: its record moved"


def test_the_forest_follows_a_run_that_joins_leaves_or_moves_in_a_tree():
    """The trees kept between two readings are the ones a fresh reading finds."""
    def put(run_id: str, at: float, **fields) -> None:
        reg.save_run(reg.AgentRun(**{"run_id": run_id, "provider": "claude", "name": "r", "cwd": str(Path.cwd()), "started_at": at,
                                     "exit_code": 0, "status": "done", **fields}))

    def listed() -> dict[str, list[tuple[str, str]]]:
        return {root: [(run.run_id, run.name) for run in runs] for root, runs in reg.forest(frozenset({"a", "b"})).items()}

    put("a", 1.0)
    put("b", 2.0)
    put("child", 3.0, parent_run_id="a")
    assert listed() == {"a": [("child", "r"), ("a", "r")], "b": [("b", "r")]}
    put("late", 4.0, parent_run_id="child")
    assert listed()["a"] == [("late", "r"), ("child", "r"), ("a", "r")]
    put("child", 3.0, parent_run_id="a", name="renamed")
    assert listed()["a"][1] == ("child", "renamed")
    put("child", 3.0, parent_run_id="b", name="renamed")
    assert listed() == {"a": [("a", "r")], "b": [("late", "r"), ("child", "renamed"), ("b", "r")]}
    reg._record_path("late").unlink()
    assert listed()["b"] == [("child", "renamed"), ("b", "r")]


def test_a_pid_given_to_another_process_is_neither_the_run_nor_stopped_with_it():
    """A run's pid names its process only with the start time recorded beside it: once the system
    gives that pid to another program (Windows reuses pids within minutes), the run reads crashed
    and stopping it leaves that program alone. The run's own process is still stopped, whole tree."""
    from galaius.host.processes import process_group_options

    def sleeper() -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], **process_group_options())

    stranger, own = sleeper(), sleeper()
    try:
        register_run("reused", pid=stranger.pid)
        record = reg.get_run("reused")
        record.pid_started += 1  # the recorded process started earlier than the one holding the pid now
        reg.save_run(record)
        register_run("own", pid=own.pid)

        assert {run.run_id: run.status for run in reg.list_runs()} == {"reused": "interrupted", "own": "running"}
        assert reg.stop("reused", by=None) and reg.stop("own", by=None)
        assert own.wait(timeout=10) is not None
        assert stranger.poll() is None
    finally:
        for process in (stranger, own):
            process.kill()
            process.wait(timeout=10)


# ── a listing reads a run's transcript only when it changed ────────────────────────────────────


def _said_line(text: str) -> str:
    return json.dumps({"type": "assistant", "session_id": "s",
                       "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}) + "\n"


_ENDED = ('{"type":"result","subtype":"success","is_error":false,"total_cost_usd":0.25,'
          '"usage":{"input_tokens":40,"output_tokens":7},"session_id":"s"}\n')
_FAILED = '{"type":"result","subtype":"error_during_execution","is_error":true,"result":"it broke","session_id":"s"}\n'


@pytest.mark.parametrize(("ended", "change", "rereads"), [
    (True, "nothing", False),
    (False, "process_died", False),
    (False, "stream_grew", True),
    (True, "message_arrived", True),
])
def test_a_listing_rereads_a_transcript_only_when_it_changed(monkeypatch, ended, change, rereads):
    """Re-parsing every transcript on each `agents list` cost ~1 min of CPU at a few thousand runs.
    A listing reads a record's stream digest instead, and must answer exactly what a re-parse of
    the whole stream answers."""
    alive = {"value": True}
    monkeypatch.setattr(reg, "_alive", lambda pid: alive["value"])
    monkeypatch.setattr(reg, "process_started", lambda pid: 111)
    register_run(pid=999999)
    reg._update_fields("r1", {"pid_started": 111})  # its process, told from a later one given its pid
    register_run("r0", pid=None)
    reg.raw_events_path("r1").write_text(_said_line("working") + (_ENDED if ended else ""))
    reg.list_runs()

    if change == "process_died":
        alive["value"] = False
    elif change == "stream_grew":
        with reg.raw_events_path("r1").open("a") as stream:
            stream.write(_said_line("still working") + _ENDED)
    elif change == "message_arrived":
        assert reg.record_message(from_run="r0", to_run="r1", text="one more thing")
    reads: list[str] = []

    class Counted(reg.StreamReader):
        def __iter__(self):
            reads.append(self.run_id)
            return super().__iter__()

    monkeypatch.setattr(reg, "StreamReader", Counted)
    listed = next(run for run in reg.list_runs() if run.run_id == "r1")
    assert ("r1" in reads) is rereads

    record = json.loads(reg._record_path("r1").read_text())
    record.pop("stream_digest")
    reg._record_path("r1").write_text(json.dumps(record))
    fresh = next(run for run in reg.list_runs() if run.run_id == "r1")
    assert listed.model_dump(exclude={"stream_digest"}) == fresh.model_dump(exclude={"stream_digest"})
    # A message after the ending means the run is addressed again: its stream no longer ends there.
    assert listed.status == {"nothing": "done", "process_died": "interrupted",
                             "stream_grew": "done", "message_arrived": "running"}[change]


@pytest.mark.parametrize(("ending", "ended_hours_ago", "alone", "rereads"), [
    pytest.param(_ENDED, 1, False, False, id="done"),
    pytest.param(_ENDED, 1, True, True, id="done-asked-alone"),
    pytest.param(_FAILED, 30, False, False, id="failed-too-long-ago-to-come-back"),
    pytest.param(_FAILED, 1, False, True, id="failed-and-may-still-come-back"),
    pytest.param("", 30, False, False, id="cut-too-long-ago-to-come-back"),
    pytest.param("", 1, False, True, id="cut-and-may-still-come-back"),
])
def test_a_release_that_reads_streams_differently_reads_no_ended_run_again_in_a_listing(monkeypatch, ending, ended_hours_ago, alone, rereads):
    """2026-12-25: 0.80.0 changed the code that reads streams; the next `agents spawn` read 10 GB of ended runs again, over two minutes, and
    wrote 2,135 records. One listing reads and writes none that nothing brings back; what it says of them stays the same."""
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    register_run(pid=999999)
    reg._update_fields("r1", {"pid_started": 111})
    raw, ended_at = reg.raw_events_path("r1"), time.time() - ended_hours_ago * 3600
    raw.write_text(_said_line("working") + ending)
    os.utime(raw, (ended_at, ended_at))
    before = next(run for run in reg.list_runs() if run.run_id == "r1")
    assert before.finished_at == pytest.approx(ended_at, abs=1)
    monkeypatch.setattr(reg, "_reader_code", lambda: "another release")
    written = reg._record_path("r1").read_bytes()
    reads: list[str] = []

    class Counted(reg.StreamReader):
        def __iter__(self):
            reads.append(self.run_id)
            return super().__iter__()

    monkeypatch.setattr(reg, "StreamReader", Counted)
    _listed_afresh(monkeypatch)
    after = reg.reconcile(reg.get_run("r1")) if alone else next(run for run in reg.current_runs(lambda run: True) if run.run_id == "r1")
    assert (bool(reads), reg._record_path("r1").read_bytes() != written) == (rereads, rereads)
    assert after.model_dump(exclude={"stream_digest"}) == before.model_dump(exclude={"stream_digest"})

    with raw.open("a") as stream:   # its stream moved: read whatever its state
        stream.write(_said_line("more") + _ENDED)
    reads.clear()
    assert next(run for run in reg.list_runs() if run.run_id == "r1").status == "done" and reads == ["r1"]


def test_a_listing_checks_the_registry_folder_once_not_per_record(monkeypatch, directory_backend):
    """Re-checking the private folder chain before every record read was ~3 s of a warm listing
    at three thousand records; a folder pinned by descriptor is checked once per listing, each leaf
    still opened without following a link. A folder reached by path (Windows) is re-checked per
    file: holding one check would leave a folder swapped mid-listing unseen."""
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    checks: list[int] = []
    real = reg._ensure_registry_directory

    def counted() -> Path:
        checks.append(1)
        return real()

    def warm_listing_checks(count: int) -> int:
        for index in range(count):
            register_run(f"r{index}", pid=None)
        reg.list_runs()  # settles and digests every record
        checks.clear()
        monkeypatch.setattr(reg, "_ensure_registry_directory", counted)
        assert len(reg.list_runs()) == count
        monkeypatch.setattr(reg, "_ensure_registry_directory", real)
        return len(checks)

    few, many = warm_listing_checks(3), warm_listing_checks(9)
    assert few == many if directory_backend is DescriptorDirectory else few < many


@pytest.mark.parametrize("separator", [" ", " ", "\x85"])
def test_a_line_separator_inside_an_event_keeps_the_event_whole(separator):
    """JSON leaves these separators unescaped inside strings; only a newline ends a stream line."""
    register_run(run_id="r1")
    said = [f"first{separator}half", "second"]
    reg.raw_events_path("r1").write_text("".join(json.dumps({
        "type": "assistant", "session_id": "s",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
    }, ensure_ascii=False) + "\n" for text in said), encoding="utf-8")

    texts = [(event.text, event.raw_index) for event in reg.read_events("r1") if event.kind == "text"]

    assert texts == [(said[0], 0), (said[1], 1)]
    assert reg.raw_line_count("r1") == 2


def test_an_attempt_is_read_from_its_anchor_as_the_whole_run_reads_it_past_there(monkeypatch):
    """Settling one queued message read the WHOLE run (every line parsed, the mirror rewritten): the dispatcher's peak
    grew with the transcript, 289 → 1,037 MB over 15 messages. `events_from` reads only the lines past the attempt's
    anchor, chunk-scanned to them: every event `read_events` keeps past any anchor, messages included, the usage
    ledger's figures aside (that part's own); `raw_line_count` counts the same lines, a last one still being written
    too; nothing is written."""
    monkeypatch.setattr(reg, "_SCAN_CHUNK", 7)  # anchors fall across chunk edges
    fixtures = TESTS / "fixtures" / "agents"
    turns = [(fixtures / name).read_text().splitlines() for name in ("claude_context.jsonl", "claude_stream.jsonl", "claude_compact.jsonl")]
    register_run(run_id="lead")
    register_run(run_id="r1", provider="claude")
    for number, lines in enumerate([*turns, _CLAUDE_LINES]):
        with reg.raw_events_path("r1").open("a", encoding="utf-8") as raw:
            raw.write("\n".join(lines) + "\n")
        reg.record_message(from_run="lead", to_run="r1", text=f"next\u2028step {number}")
    with reg.raw_events_path("r1").open("a", encoding="utf-8") as raw:
        raw.write('{ not json\n{"type":"assistant","message":{"id":"half"')  # a corrupt line, then one being written
    lines = reg.raw_line_count("r1")
    assert lines == len(reg.raw_events_path("r1").read_text(encoding="utf-8").split("\n"))
    ledger = {"usage", "cost_usd", "context_window", "at"}
    every = [event.model_dump(exclude=ledger) for event in reg.events_from("r1", 0)]
    assert not reg.events_path("r1").exists()
    whole = reg.read_events("r1")
    assert [event.model_dump(exclude=ledger) for event in whole] == every
    for anchor in range(lines + 2):
        past = [event.model_dump(exclude=ledger) for event in whole if event.raw_index is not None and event.raw_index >= anchor]
        assert [event.model_dump(exclude=ledger) for event in reg.events_from("r1", anchor)] == past, anchor
    # A message with no anchor written before one anchored at the stream's end keeps the file's order, as `_interleave` keeps it.
    with reg.messages_path("r1").open("a", encoding="utf-8") as messages:
        for at in (None, lines):
            messages.write(AgentEvent(kind="message", from_run="lead", to_run="r1", text=f"at {at}", raw_index=at).model_dump_json() + "\n")
    provider = reg.PROVIDERS["claude"]
    parsed = [event.model_copy(update={"raw_index": index}) for index, line in enumerate(reg.raw_events_path("r1").read_text(encoding="utf-8").split("\n"))
              if (event := _parsed(provider, line)) is not None]
    interleaved = reg._interleave(parsed, reg.read_messages("r1"), lines)
    assert [event.model_dump(exclude=ledger) for event in reg.StreamReader("r1")] == [event.model_dump(exclude=ledger) for event in interleaved]


def _parsed(provider, line: str):
    try:
        return provider.parse(line, reg.UsageLedger())
    except (KeyError, TypeError, ValueError):
        return None


def test_a_turn_that_ends_records_the_session_its_own_lines_name(monkeypatch):
    """Code-reviewer W1 r1: `finish` reads only its turn and writes nothing through a stream reader any more; on a
    computer where no run-mirror holder runs, a run whose provider names its session only in its stream ended with none
    on its record, and its next message could not resume it. `finish` records what its own turn's lines say."""
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    register_run(run_id="r1", provider="claude", pid=4242)
    reg.raw_events_path("r1").write_text("\n".join(_CLAUDE_LINES) + "\n", encoding="utf-8")
    assert reg.get_run("r1").provider_session_id is None
    assert reg.finish("r1", exit_code=0, first=0, expected_pid=4242, expected_lifecycle_token=reg.get_run("r1").lifecycle_token)
    assert (reg.get_run("r1").provider_session_id, reg.get_run("r1").status) == ("s", "done")


# A run a provider usage limit stopped resumes by itself at the reset the provider named (owner
# 2026-10-09: five builder runs stayed « failed » after their « resets 5:20pm » had passed). The reset named is three
# hours ahead of the run: a fixed « 5:20pm » made these tests fail for the minutes after 17:20 in Paris (2026-11-01 CI).
_RESET = datetime.now(ZoneInfo("Europe/Paris")) + timedelta(hours=3)
_SESSION_LIMIT = f"You've hit your session limit · resets {_RESET.hour % 12 or 12}:{_RESET.minute:02d}{'pm' if _RESET.hour >= 12 else 'am'} (Europe/Paris)"
#: A line its model wrote: the run did something before its limit refused it.
_SPOKE = json.dumps({"type": "assistant", "session_id": "SID", "message": {"model": "claude-opus-5-5", "content": [{"type": "text", "text": "on it"}]}}) + "\n"


@pytest.fixture
def resuming(monkeypatch) -> None:
    """A runner here resumes cut runs (`registry.cut_resume_since`) since long before these tests' runs ended. Claude is the only CLI
    installed: a cut run's wait for its reopening is the one rung, not a move to another provider (`walk`, which reads what
    this computer has installed)."""
    from galaius.agents.limits import fallback
    from galaius.agents.providers import PROVIDERS

    from galaius.agents import run as run_module
    from tests.support.agents import use_policy

    monkeypatch.setattr(walk, "PROVIDERS", {"claude": PROVIDERS["claude"]})
    # The role's table: two Claude rows, the run's own model first (`walk.of_run` reads it through `run.rank_candidates`).
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider="claude", model=name, rank=index) for index, name in enumerate(("claude-opus-5-5", "claude-sonnet-5-5"))))
    use_policy(monkeypatch, run_module, agents={"app-engineer": "table"})
    reg.cut_resume_since(now=0.0)


def _ended_on(run_id: str, said: str, *, pid: int, parent: str | None = None, worked: bool = True) -> reg.AgentRun:
    """Run `run_id` ended on `said`, having `worked` first (a line of its model), else refused before it did anything."""
    reg.register(run_id=run_id, pid=pid, provider="claude", name="w", agent="app-engineer",
                 model="claude-opus-5-5", parent_run_id=parent)
    reg.raw_events_path(run_id).write_text((_SPOKE if worked else "") + _claude_error_stream(said))
    assert reg.finish(run_id, exit_code=1, first=0, expected_pid=pid, expected_lifecycle_token=reg.get_run(run_id).lifecycle_token)
    return reg.get_run(run_id)


@pytest.mark.parametrize("said, paused", [
    (_SESSION_LIMIT, True),
    ("Error: the build failed", False),
])
def test_only_a_usage_limit_naming_its_reset_pauses_a_run(resuming, said, paused):
    from galaius.agents.limits import quota

    run = _ended_on("lim1", said, pid=401)
    written = reg.schedule_resumes()
    if not paused:
        assert written == [] and reg.get_run("lim1").resume_at is None
        return
    reopens = quota.Refusal.read(said, now=run.finished_at).reopens_at
    assert [(r.run_id, r.resumes) for r, _ in written] == [("lim1", "itself")]
    assert reg.get_run("lim1").resume_at == reopens + quota.RESET_SLACK
    assert 0 < reopens - run.finished_at <= 24 * 3600


@pytest.mark.parametrize("said", [
    "You've reached your Fable limit. Switch to another model, or manage usage credits.",
    "Prompt is too long · automatic compaction failed: You've reached your Fable limit. Switch to another model to continue.",
])
def test_a_run_cut_by_its_models_own_pool_resumes_at_once_on_the_next_model(resuming, said):
    """2026-11-20 « You've reached your Fable limit »: the account answers, so waiting for a reset (or for none: the line
    names none) strands a conversation another model can carry. One automatic resume, due when it ended."""
    run = _ended_on("lim-pool", said, pid=402)

    written = reg.schedule_resumes()

    assert [(r.run_id, r.resumes) for r, _ in written] == [("lim-pool", "itself")]
    assert reg.get_run("lim-pool").resume_at == run.finished_at


@pytest.mark.parametrize("answered_by, after, early", [
    ("claude-opus-5-5", 240.0, True),  # 2026-10-13: refused 13:06 « resets 1:40pm », same login answering 13:10
    ("claude-sonnet-5", 240.0, True),  # another model of that login: the server's « limit lifted » counts it too
    ("claude-opus-5-5", -60.0, False),  # an answer heard before the refusal
])
def test_a_paused_run_resumes_once_its_login_answers_again_before_the_named_reset(resuming, answered_by, after, early):
    from galaius.agents.limits import quota

    run = _ended_on("lim-lift", _SESSION_LIMIT, pid=404)
    reset = quota.Refusal.read(_SESSION_LIMIT, now=run.finished_at).reopens_at + quota.RESET_SLACK
    quota.served("claude", answered_by, at=run.finished_at + after)

    reg.schedule_resumes(now=run.finished_at + after + 1)

    # Another model of the login answering makes the table's next row a unit that can run: due at once, never a wait for the lift's instant.
    expected = reset if not early else run.finished_at if answered_by != "claude-opus-5-5" else run.finished_at + after
    assert reg.get_run("lim-lift").resume_at == expected


def test_his_press_keeps_the_lift_for_other_paused_runs_and_a_refused_early_resume_keeps_the_named_reset(resuming):
    from galaius.agents.limits import quota

    first, other = _ended_on("lim-a", _SESSION_LIMIT, pid=405), _ended_on("lim-b", _SESSION_LIMIT, pid=406)
    reset = quota.Refusal.read(_SESSION_LIMIT, now=other.finished_at).reopens_at + quota.RESET_SLACK
    first.prepare_continue()  # his « Continuer » on A: the vendor is asked again
    assert quota.blocked_until("claude", "claude-opus-5-5") is None
    answered = first.finished_at + 30
    quota.served("claude", "claude-opus-5-5", at=answered)  # A answers
    reg.schedule_resumes(now=answered + 1)
    assert reg.get_run("lim-b").resume_at == answered, "B waits for the named reset though its login answered"
    assert reg.claim_resume("lim-b", now=answered + 2) is not None
    reg._update_fields("lim-b", {"finished_at": answered + 60})  # its early resume refused again within RESUME_GRACE
    reg.schedule_resumes(now=answered + 61)
    assert reg.get_run("lim-b").resume_at == reset, "a refused early resume lost the resume at the named reset"
    quota.served("claude", "claude-sonnet-5", at=answered + 90)  # another model's pool keeps answering
    reg.schedule_resumes(now=answered + 91)
    assert reg.get_run("lim-b").resume_at == reset, "resumed and refused again at every answer of another model"


def test_a_paused_run_is_claimed_once_from_its_reset_on_and_its_sub_run_resumes_too_before_it(resuming):
    _ended_on("lim-root", _SESSION_LIMIT, pid=402)
    _ended_on("lim-sub", _SESSION_LIMIT, pid=403, parent="lim-root")
    assert [r.run_id for r, _ in reg.schedule_resumes()] == ["lim-sub", "lim-root"]
    at = reg.get_run("lim-root").resume_at

    assert reg.claim_resume("lim-root", now=at - 1) is None, "claimed before its reset"
    claimed = reg.claim_resume("lim-root", now=at + 86400)  # the PC off at the reset: taken the next day
    assert claimed is not None and claimed.resume_at is None and claimed.resumes is None and claimed.resumed_at == at + 86400
    assert claimed.resumed_cut == "usage_limit"
    assert reg.claim_resume("lim-root", now=at + 86401) is None, "a second runner resumed it again"
    assert reg.get_run("lim-sub").resume_at == at


_MODEL_LIMIT = "You've reached your Opus limit. Switch to another model, or manage usage credits."


@pytest.mark.parametrize("said, worked, ended_ago, first, then", [
    # The plan's limit refused its first turn before it did anything: its brief is relaunched on the next ranked model
    # now (`spawn_line.Spawn.relaunching`), once; a relaunch that could not start leaves it to its reset, if it names one.
    (_SESSION_LIMIT, False, 60, "relaunch", "itself"),
    (_MODEL_LIMIT, False, 60, "relaunch", None),
    ("You've reached your Fable limit. Switch to another model.", False, 60, "relaunch", None),   # as recorded (result line, 429): a late refusal past the spawn probe's window
    # It worked first: it is the pause's, resumed at the reset (never relaunched: its work would start over).
    (_SESSION_LIMIT, True, 60, "itself", "itself"),
    # Refused long ago: nobody is there to use a relaunch now.
    (_SESSION_LIMIT, False, 2 * 3600, "itself", "itself"),
], ids=["session-limit-first-turn", "model-limit-first-turn", "fable-pool-first-turn", "worked-first", "refused-hours-ago"])
def test_a_run_its_limit_refused_before_it_did_anything_is_relaunched_once(resuming, said, worked, ended_ago, first, then):
    _ended_on("relaunch-me", said, pid=441, worked=worked)
    moment = time.time()
    reg._merge_record_locked("relaunch-me", {"finished_at": moment - ended_ago})
    assert [cut.resumes for _, cut in reg.schedule_resumes(now=moment)] == [first]
    if first != "relaunch":
        return
    claimed = reg.claim_resume("relaunch-me", now=moment + 1)
    assert claimed is not None and claimed.relaunched_at == moment + 1 and claimed.resumed_at is None
    # Claimed, its relaunch still starting: neither a report nor a failure to its launcher yet.
    assert reg.relaunch_pending(claimed, now=moment + 2) and reg.self_resuming(claimed, now=moment + 2)
    assert not reg.relaunch_pending(claimed, now=moment + 1 + reg.RELAUNCH_WINDOW + 1), "held for good by a runner killed after its claim"
    assert [cut.resumes for _, cut in reg.schedule_resumes(now=moment + 2)] == ([then] if then else []), "relaunched twice"
    reg._merge_record_locked("relaunch-me", {"successor": str(uuid.uuid4())})  # its relaunch took its brief
    assert reg.schedule_resumes(now=moment + 3) == [], "resumed beside its relaunch"


# A run its expired login stopped resumes by itself once that login is signed in again (owner 2026-10-12:
# run dcb9f38e ended on this line when the PC's Claude Code login expired).
_LOGIN_EXPIRED = "Failed to authenticate: OAuth session expired and could not be refreshed"


@pytest.mark.parametrize("said, paused", [
    (_LOGIN_EXPIRED, True),
    ("Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator.", True),  # another account signed in
    ("Login expired · Please run /login", True),
    (_SESSION_LIMIT, False),  # the usage limit's own resume, at its reset
    ("Error: the build failed", False),
])
def test_only_a_lost_login_pauses_a_run_and_its_sub_run_until_signed_in_again(resuming, said, paused):
    _ended_on("login1", said, pid=411)
    _ended_on("login1-sub", said, pid=412, parent="login1")
    assert [run.run_id for run, cut in reg.schedule_resumes() if cut.resumes == "sign_in"] == (["login1-sub", "login1"] if paused else [])


#: A pid no process of this machine holds: a test that stops a run never signals one that lives (2026-10-23: 421 and 422
#: were kernel workers here, and `stop` ends a run's whole process tree).
_FAKE_PID = 2 ** 22 - 2
#: Each cut that brings a run back by itself, with how (`CutOwed.resumes`) and what makes it due.
_COMES_BACK = {"usage limit": (_SESSION_LIMIT, "itself"), "lost login": (_LOGIN_EXPIRED, "sign_in")}


@pytest.mark.parametrize(("said", "resumes"), _COMES_BACK.values(), ids=_COMES_BACK.keys())
def test_a_run_a_person_stopped_never_comes_back_by_itself_nor_at_the_next_sign_in(resuming, monkeypatch, said, resumes):
    """Owner 2026-10-23: « i would have liked to be able to STOP all agents in the conversation ! » — what he stopped
    stays stopped. A run paused by a cut that does come back (a usage limit at its reset, a lost login once signed in
    again), stopped by him while it waited, has no `resumes` left, is scheduled no more, and a later sign-in claims it
    for nothing: `cut_cause` is never a stop someone recorded."""
    # No process of this machine is ever signalled by a test: these runs ended, and `stop` reads an ending of its own.
    monkeypatch.setattr(reg, "_alive", lambda _pid: False)
    tree = ("stopped-root", "stopped-sub")
    run = _ended_on(tree[0], said, pid=_FAKE_PID)
    _ended_on(tree[1], said, pid=_FAKE_PID + 1, parent=tree[0])
    assert [(item.run_id, cut.resumes) for item, cut in reg.schedule_resumes()] == [(tree[1], resumes), (tree[0], resumes)]

    for run_id in tree:
        assert reg.stop(run_id, by=StopActor(kind="person", name="Alan", account_id=uuid.uuid4())) is True

    due = run.finished_at + 4 * 86400
    assert reg.schedule_resumes(now=due) == []
    for run_id in tree:
        stored = reg.get_run(run_id)
        assert (stored.resumes, stored.resume_at, stored.stopped_by is None) == (None, None, False)
        assert reg.claim_resume(run_id, signed_in=True, now=due) is None
        assert reg.self_resuming(stored, now=due) is False


def test_a_run_its_lost_login_stopped_is_claimed_once_and_a_second_loss_at_once_is_left_to_continuer(resuming, monkeypatch):
    run = _ended_on("login2", _LOGIN_EXPIRED, pid=413)
    assert reg.claim_resume("login2", now=run.finished_at + 60) is None, "resumed while its login is still lost"
    assert reg.claim_resume("login2", signed_in=True, now=run.finished_at + 3 * 86400) is None, "signed in after a long weekend: his « Continuer » resumes it"
    claimed = reg.claim_resume("login2", signed_in=True, now=run.finished_at + 5 * 3600)  # signed in again hours later
    assert claimed is not None and claimed.resumed_at == run.finished_at + 5 * 3600
    assert reg.claim_resume("login2", signed_in=True, now=run.finished_at + 5 * 3600 + 1) is None, "a second runner resumed it again"
    resumed = reg.begin_turn("login2", pid=414, model="claude-opus-5-5")
    with reg.raw_events_path("login2").open("a") as stream:
        stream.write(_claude_error_stream(_LOGIN_EXPIRED))
    monkeypatch.setattr(reg.time, "time", lambda: claimed.resumed_at + 10)
    assert reg.finish("login2", exit_code=1, first=0, expected_pid=414, expected_lifecycle_token=resumed.lifecycle_token)
    assert reg.schedule_resumes(now=claimed.resumed_at + 20) == [], "a login still lost after its resume looped"


def test_a_cut_comes_back_by_itself_only_once_a_runner_here_resumes_cuts_and_only_cuts_since_then():
    """No runner wrote when it resumes cuts (a computer running agents from its terminal alone): no cut is held as coming
    back, its launcher hears it. A runner taking this up never wakes the cuts that ended before it (a week of abandoned
    runs and their launchers at once); a cut after it comes back."""
    before = _ended_on("cut-before", _LOGIN_EXPIRED, pid=421)
    assert not reg.self_resuming(before)
    since = reg.cut_resume_since(now=before.finished_at + 1)
    assert reg.cut_resume_since(now=since + 50) == since, "moved once written"
    after = _ended_on("cut-after", _LOGIN_EXPIRED, pid=422)
    reg._merge_record_locked("cut-after", {"finished_at": since + 5})
    assert not reg.self_resuming(before) and reg.self_resuming(reg.get_run("cut-after")) and after.run_id == "cut-after"


@pytest.mark.parametrize("hours, resumes", [(1, True), (23, True), (25, False), (24 * 21, False)], ids=["1h", "23h", "25h", "three-weeks"])
@pytest.mark.parametrize("how", [pytest.param("killed", marks=pytest.mark.skipif(os.name != "posix", reason="Windows has no SIGKILL: no exit there reads as one")), "process_gone"])
def test_a_process_cut_comes_back_by_itself_only_within_a_day_of_its_end(resuming, how, hours, resumes):
    """2026-11-24: 37 runs cut up to a month before woke at once and re-ran their stale briefs. A record whose process went
    away more than `CUT_RESUME_WINDOW` ago stays as it is for a person; one cut an hour ago still comes back."""
    reg.register(run_id="old-cut", pid=431, provider="claude", name="w", agent="app-engineer", model="claude-opus-5-5")
    if how == "killed":
        assert reg.finish("old-cut", exit_code=-9, first=0, expected_pid=431, expected_lifecycle_token=reg.get_run("old-cut").lifecycle_token)
    else:
        reg._merge_record_locked("old-cut", {"status": "interrupted", "finished_at": time.time()})
    ended = reg.get_run("old-cut").finished_at
    written = reg.schedule_resumes(now=ended + hours * 3600)
    assert [(r.run_id, cut.resumes) for r, cut in written] == ([("old-cut", "itself")] if resumes else [])
    assert (reg.get_run("old-cut").resumes == "itself") == resumes


@pytest.mark.parametrize("exit_code, cause", [(-9, "killed"), (137, "killed"), (129, "killed"), (134, None), (139, None), (2, None)],
                         ids=["sigkill", "sigkill-shell", "sighup-shell", "its-own-abort", "its-own-segfault", "its-own-error"])
def test_only_a_signal_sent_from_outside_reads_as_a_kill_its_pc_resumes(resuming, exit_code, cause):
    """code-reviewer b57485ab: a crash of the program itself (SIGABRT, SIGSEGV) is its own error, never resumed by itself.
    Windows ends no process by a signal: there every exit code is the program's own."""
    register_run(run_id="sig")
    reg.finish("sig", exit_code=exit_code, first=0)
    assert reg.cut_cause(reg.get_run("sig")) == (cause if os.name == "posix" else None)


def test_a_cut_that_keeps_coming_back_is_resumed_twice_then_left_to_a_person_until_a_turn_ends_done(resuming):
    """code-reviewer b57485ab: an OOM at the same peak 10 min into each resumed turn is past `RESUME_GRACE` every time: it
    is resumed `AUTO_RESUMES_PER_CUT` times, then left to him — never a paid turn per cycle; a turn that ends done clears it."""
    register_run(run_id="oom")
    at = time.time()
    for cycle in range(reg.AUTO_RESUMES_PER_CUT + 1):
        reg._merge_record_locked("oom", {"status": "interrupted", "exit_code": None, "pid": None, "finished_at": at + cycle * 600,
                                         "interruption": {"cause": "out_of_memory", "at": at + cycle * 600, "source": "journal"}})
        claimed = reg.claim_resume("oom", now=at + cycle * 600 + 1)
        assert (claimed is not None) is (cycle < reg.AUTO_RESUMES_PER_CUT), f"cycle {cycle}"
    reg._merge_record_locked("oom", {"status": "running", "pid": os.getpid(), "pid_started": None})
    reg.finish("oom", exit_code=0, first=0)
    assert reg.get_run("oom").resumed_cuts == 0


def test_a_resumed_turn_refused_again_right_away_is_left_to_reprendre(resuming, monkeypatch):
    from galaius.agents.limits import quota

    """The resumed turn hears the same « resets 5:20pm » just after 17:20: read then, it names TOMORROW's
    17:20 (code-reviewer r1) — the window did not reopen, so it is never paused for a day, nor looped."""
    _ended_on("lim-again", _SESSION_LIMIT, pid=404)
    at = reg.schedule_resumes()[0][0].resume_at
    claimed = reg.claim_resume("lim-again", now=at)
    resumed = reg.begin_turn("lim-again", pid=405, model="claude-opus-5-5")
    with reg.raw_events_path("lim-again").open("a") as stream:
        stream.write(_claude_error_stream(_SESSION_LIMIT))
    monkeypatch.setattr(reg.time, "time", lambda: claimed.resumed_at + 10)
    assert reg.finish("lim-again", exit_code=1, first=0, expected_pid=405, expected_lifecycle_token=resumed.lifecycle_token)
    # The table's other row refused as well (one refusal is kept per model): nothing of it can run, so the read « tomorrow's 17:20 » is
    # never scheduled.
    quota.record_refusal("claude", "claude-sonnet-5-5", said=_SESSION_LIMIT)
    assert reg.schedule_resumes() == [] and reg.get_run("lim-again").resume_at is None


def test_a_run_keeps_the_size_its_last_compaction_left_once_its_context_grows_back():
    """`relations.outgrown` reads the size a compaction left, never the context grown back since: both the live record
    and its re-derivation from the stream keep it (2026-10-17: every compacted run read near full again later)."""
    register_run()
    for event in (AgentEvent(kind="text", text="a", context_tokens=195_000, context_window=200_000),
                  AgentEvent(kind="compacted", context_tokens=170_000, compacted_from=195_000),
                  AgentEvent(kind="compacted", context_tokens=15_000, compacted_from=190_000),
                  AgentEvent(kind="text", text="b", context_tokens=180_000)):
        reg.append_event("r1", event)
    assert (reg.get_run("r1").compacted_to, reg.get_run("r1").context_tokens) == (15_000, 180_000)
    assert reg.StreamDigest.of("events", reg.read_events("r1"), "r1").compacted_to == 15_000


#: What Claude Code 2.1.288 ends a turn on when it never reached the vendor, verbatim: 3 of 17 runs recorded on one
#: computer over 22-23 Oct 2026 died on this line, none of them retried.
_DNS_BLIP = "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)"


def test_a_run_a_network_failure_cut_comes_back_by_itself_until_its_backoff_runs_out(resuming):
    """A turn ending on `_DNS_BLIP` used to end its run. The vendor
    never saw that turn, so it is a CUT, not the run's answer: the run comes back by itself, each try
    `NETWORK_RESUME_BACKOFF` further from its end, and only a failure outlasting the whole backoff is left to a person
    — the shared loop guard (`RESUME_GRACE`) must not read the backoff as a resume that did not come back."""
    run = _ended_on("net1", _DNS_BLIP, pid=501)
    assert reg.cut_cause(run) == "network_lost"
    ended_at = run.finished_at
    for pause in reg.NETWORK_RESUME_BACKOFF:
        written = reg.schedule_resumes(now=ended_at + 1)
        assert [(value.run_id, value.resumes, value.resume_at) for value, _ in written] == [("net1", "itself", ended_at + pause)]
        assert reg.claim_resume("net1", now=ended_at + pause - 1) is None, "never before its pause has passed"
        assert reg.claim_resume("net1", now=ended_at + pause) is not None
        ended_at += pause + 2  # the blip is still on: its resumed turn fails on the same words
        reg._update_fields("net1", {"finished_at": ended_at})
    assert reg.schedule_resumes(now=ended_at + 1) == [], "a failure longer than the whole backoff is left to a person"
    assert reg.get_run("net1").resume_at is None and reg.claim_resume("net1", now=ended_at + 10**4) is None
    assert reg.get_run("net1").resumed_cuts == len(reg.NETWORK_RESUME_BACKOFF)


#: What Claude Code ends a turn on when the vendor's API is overloaded, verbatim from the runs of 2026-11-23 (result line `is_error`, `api_error_status` 529,
#: `terminal_reason` api_error, after the CLI's own 7 retries): three runs died on it, one 20 minutes into its work.
_OVERLOADED = "API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment. If it persists, check https://status.claude.com."


@pytest.mark.parametrize("hours, resumes", [(0.01, True), (23, True), (25, False), (24 * 21, False)], ids=["minutes", "23h", "25h", "three-weeks"])
def test_a_run_ended_on_an_overload_is_woken_only_within_a_day_of_its_end(resuming, hours, resumes):
    """A back-off cut is due at once for a runner looking late (`overload_resume_at` is its end plus seconds): an install arriving weeks
    after it woke the run all the same. Past `CUT_RESUME_WINDOW` it stays as it is, for a person."""
    run = _ended_on("ovl-old", _OVERLOADED, pid=512)
    written = reg.schedule_resumes(now=run.finished_at + hours * 3600)
    assert [value.run_id for value, _ in written] == (["ovl-old"] if resumes else [])


def test_a_run_an_overload_cut_comes_back_by_itself_every_time_never_left_to_a_person_after_a_count(resuming):
    """A vendor 529 / 5xx never answered the turn: the run is CUT, not failed, and comes back by itself on the table's next unit at once
    (the overloaded model is a shut entry from its first refusal). The cause of run 54a62ee1, down after a 529 until a person resumed
    it: `overload_resume_at` timed each resume by five fixed backoffs and returned None past the fifth, so the sixth cut stayed down;
    here the eighth cut in a row is resumed as the first (owner 2026-11-23 « We should NEVER stop the user request and instead use a fallback »)."""
    run = _ended_on("ovl1", _OVERLOADED, pid=511)
    assert reg.cut_cause(run) == "overloaded"
    ended_at = run.finished_at
    for _ in range(8):
        written = reg.schedule_resumes(now=ended_at + 1)
        assert [(value.run_id, value.resumes, value.resume_at) for value, _ in written] == [("ovl1", "itself", ended_at)], "due at once: the next row takes it"
        assert reg.claim_resume("ovl1", now=ended_at) is not None
        ended_at += 2   # its resumed turn is cut too
        reg._update_fields("ovl1", {"finished_at": ended_at})


@pytest.mark.parametrize("resumed_cut", [None, "network_lost", "overloaded"])
def test_a_model_overloaded_is_passed_over_on_that_login_from_its_first_refusal_whoever_sent_the_turn(resuming, resumed_cut):
    """The first 529 benches the model on this login (`quota.shut`), so the resume that follows, a person's message or the automatic one,
    runs on the table's next unit: his other login or the next ranked model, as after a limit refusal."""
    from galaius.agents.limits import quota
    from galaius.agents.transport.events import RunCut

    reg.register(run_id="ovl2", pid=512, provider="claude", name="w", agent="app-engineer", model="claude-opus-5-5")
    reg._update_fields("ovl2", {"resumed_cut": resumed_cut})
    reg._remember_vendor_refusal(reg.get_run("ovl2"), _OVERLOADED, cut=RunCut.overloaded)
    assert quota.shut("claude", "claude-opus-5-5") is not None and quota.shut("claude", "claude-opus-5-5").reason == "overload"
    assert quota.login_pause("claude") is None, "an overloaded vendor is no login's usage window: nothing else is held"


@pytest.mark.parametrize(("lower_row_open", "waits"), [(True, False), (False, True)], ids=["a-lower-row-answers", "every-row-benched"])
def test_a_run_cut_by_an_overload_resumes_at_once_where_a_row_answers_else_when_the_first_bench_ends(resuming, lower_row_open, waits):
    """The table's first reopening is when a run waits, never longer: every row benched by the vendor's overload, the resume comes
    when the earliest bench ends; one row answering, it is due at its cut."""
    from galaius.agents.limits import quota

    run = _ended_on("ovl4", _OVERLOADED, pid=514)
    quota.record_refusal("claude", "claude-opus-5-5", now=run.finished_at, bench=quota.OVERLOAD_BENCH)
    if not lower_row_open:
        quota.record_refusal("claude", "claude-sonnet-5-5", now=run.finished_at, bench=quota.OVERLOAD_BENCH * 4)
    due = reg.overload_resume_at(reg.get_run("ovl4"), now=run.finished_at + 1)
    assert due == (run.finished_at + quota.OVERLOAD_BENCH if waits else run.finished_at)


def test_an_overload_cut_that_recorded_nothing_against_another_row_is_never_due_at_once_twice(resuming):
    """A run with no model (his own conversation) cut by a 529: the bench is recorded under its one unit, so its resume waits it out; the unit
    it is on, open again, is never an at-once resume (code review: an unrecorded refusal looped against a 529)."""
    from galaius.agents.limits import quota
    from galaius.agents.transport.events import RunCut

    reg.register(run_id="ovl-bare", pid=515, provider="claude", name="w", agent=None, model=None)
    reg._remember_vendor_refusal(reg.get_run("ovl-bare"), _OVERLOADED, cut=RunCut.overloaded)
    assert quota.shut("claude", "") is not None
    ended = reg.get_run("ovl-bare").model_copy(update={"status": "failed", "finished_at": time.time()})
    assert reg.overload_resume_at(ended) >= ended.finished_at + quota.OVERLOAD_BENCH - 1
    quota.forget()   # nothing recorded at all: still never at once into the unit it was cut on
    assert reg.overload_resume_at(ended) == ended.finished_at + quota.OVERLOAD_BENCH


def test_one_run_is_read_along_its_own_launch_links_as_the_forest_lists_it():
    """A web read of one run rebuilt the whole forest each second its conversation stayed open (~0.3 s for
    1,500 runs, 2026-11-02); `tree_run` walks its launch links instead and must agree with `forest`."""
    def put(run_id: str, **links: str) -> None:
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(Path.cwd()), started_at=1.0, exit_code=0, status="done", **links))

    put("root")
    put("child", parent_run_id="root")
    put("provider-child", parent_run_id="gone", root_run_id="child")  # its parent never recorded
    put("grandchild", parent_run_id="provider-child")
    put("stranger")
    put("loop-a", parent_run_id="loop-b")
    put("loop-b", parent_run_id="loop-a")
    roots = frozenset({"root"})
    listed = {run.run_id: run.status for run in reg.forest(roots)["root"]}
    walked = {run_id: run.status for run_id in ("root", "child", "provider-child", "grandchild", "stranger", "loop-a", "unknown")
              if (run := reg.tree_run(run_id, roots)) is not None}
    assert walked == listed and set(listed) == {"root", "child", "provider-child", "grandchild"}


def test_a_settled_derive_is_redone_once_its_stream_or_record_moves(monkeypatch):
    """`forest` keeps an ended run's derived status while neither its record nor its stream moved: 964 of 1,548
    runs were re-derived on every listing (2026-11-02). A moved stream or record is derived again."""
    reg.save_run(reg.AgentRun(run_id="ended", provider="claude", name="r", cwd=str(Path.cwd()), started_at=1.0, status="interrupted", pid=999_999, pid_started=1.0))
    monkeypatch.setattr(reg, "_status_for", lambda run: "interrupted")
    derives = []
    real = reg._derive
    monkeypatch.setattr(reg, "_derive", lambda run, **_how: derives.append(run.run_id) or real(run))
    for _ in range(2):  # a derive may write its healed record back: the next listing derives that record once
        reg.forest(frozenset({"ended"}))
    derives.clear()
    for _ in range(2):
        reg.forest(frozenset({"ended"}))
    assert derives == []
    raw = reg.raw_events_path("ended")
    raw.write_text('{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"one"}]},"session_id":"s"}\n')
    reg.forest(frozenset({"ended"}))
    assert derives == ["ended"]
    reg.save_run(reg.get_run("ended").model_copy(update={"name": "renamed"}))
    reg.forest(frozenset({"ended"}))
    assert derives == ["ended"] * 2


@pytest.mark.parametrize(("raw_after_mirror_ns", "current"), [(-1, True), (0, False), (1, False)], ids=["older", "same-tick", "newer"])
def test_a_mirror_is_current_only_when_written_after_its_stream(raw_after_mirror_ns, current):
    """A line appended in the clock tick the mirror was written in leaves both at one time: the tail of a waiting run
    would skip it for good (code-reviewer r1). Only a mirror strictly newer than its stream is current."""
    register_run(run_id="m")
    reg.raw_events_path("m").write_text('{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"one"}]},"session_id":"s"}\n')
    reg.read_events("m")
    at = reg.events_path("m").stat().st_mtime_ns + raw_after_mirror_ns
    os.utime(reg.raw_events_path("m"), ns=(at, at))
    assert reg.mirror_is_current("m") is current


@pytest.mark.parametrize("cause", ["usage_limit", "login_lost"])
@pytest.mark.parametrize(("hours", "owed"), [(1, True), (23, True), (25, False), (24 * 6, False)], ids=["1h", "23h", "25h", "six-days"])
def test_a_resume_due_at_once_is_owed_only_within_a_day_of_the_cut(resuming, monkeypatch, cause, hours, owed):
    """A pool refusal with another login open (`limit_resume_at` due at its end) and a lost login (`sign_in`) had no age test: a
    PC off for a week woke every such run at its next boot, as the process cuts did before `CUT_RESUME_WINDOW`. A longer weekend
    resumes by his « Continuer »."""
    register_run(run_id="due")
    ended = time.time() - hours * 3600
    with reg.record_lock("due"):
        reg._merge_record_locked("due", {"status": "failed", "finished_at": ended})
    run = reg.get_run("due")
    monkeypatch.setattr(reg, "cut_cause", lambda candidate: cause)
    monkeypatch.setattr(reg, "limit_resume_at", lambda candidate, **rest: candidate.finished_at)   # the pool / another login: due at its end
    cut = reg.cut_resume(run, now=ended + hours * 3600)
    assert (cut is not None) is owed


def test_a_usage_limit_whose_reset_is_a_day_away_resumes_at_it_and_a_reset_nobody_took_for_a_day_does_not(resuming, monkeypatch):
    register_run(run_id="ahead")
    ended = time.time() - 30 * 3600
    with reg.record_lock("ahead"):
        reg._merge_record_locked("ahead", {"status": "failed", "finished_at": ended})
    monkeypatch.setattr(reg, "cut_cause", lambda candidate: "usage_limit")
    monkeypatch.setattr(reg, "limit_resume_at", lambda candidate, **rest: candidate.finished_at + 26 * 3600)   # a reset named a day away
    run = reg.get_run("ahead")
    assert reg.cut_resume(run, now=ended + 26 * 3600).resumes == "itself"
    assert reg.cut_resume(run, now=ended + 26 * 3600 + reg.CUT_RESUME_WINDOW + 1) is None


def test_a_cut_an_older_runtime_cannot_read_is_written_as_the_nearest_it_reads_and_read_back_as_its_own(tmp_path):
    """Rolling back must not make a run vanish from its list: the record's `resumed_cut` and `stream_digest.cut` read in the
    build before `overloaded` (their literals), the exact word beside, restored here."""
    from typing import Literal, get_args

    from pydantic import TypeAdapter

    from galaius.agents.transport.events import RunCut

    older = TypeAdapter(Literal[tuple(word for word in get_args(reg.CutCause) if word != "overloaded")])
    register_run(run_id="ov")
    digest = reg.StreamDigest(source="s", ending="error", cut=RunCut.overloaded, usage=reg.CountedTokens()).model_dump(mode="json")
    with reg.record_lock("ov"):
        reg._merge_record_locked("ov", {"resumed_cut": "overloaded", "resumed_cuts": 1, "stream_digest": digest})
    on_disk = json.loads(reg._record_path("ov").read_text())
    assert older.validate_python(on_disk["resumed_cut"]) == "network_lost" and on_disk["resumed_cut_exact"] == "overloaded"
    assert on_disk["stream_digest"]["cut"] == "network_lost" and on_disk["stream_digest"]["cut_exact"] == "overloaded"
    run = reg.get_run("ov")
    assert run.resumed_cut == "overloaded" and run.stream_digest.cut is RunCut.overloaded
    with reg.record_lock("ov"):   # another cut replaces it: no stale exact word survives
        reg._merge_record_locked("ov", {"resumed_cut": "killed"})
    assert "resumed_cut_exact" not in json.loads(reg._record_path("ov").read_text()) and reg.get_run("ov").resumed_cut == "killed"

