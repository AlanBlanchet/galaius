"""What a service is made of reaches this PC pinned or not at all (`galaius.machine.services.fetch`, `inside`): every part
with the index's own digest, from the index itself, checked before it is unpacked, resolved with none of the person's
package settings. Threat read of 28 Dec: an install not said to be fenced, a part with no digest or from a repository, his
npm / pip / uv settings read. No row here reaches the network: the fenced step is answered by a stand-in."""

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from galaius_core import ServiceRefused
from galaius_core.tools.mcp_found import McpPackage

from galaius.machine.services import fetch as fetch_module
from galaius.machine.services import inside
from galaius.machine.services.fetch import ServiceFetch

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a service is installed on Linux only")
PACKAGE = McpPackage(kind="pypi", identifier="stand-in", version="1.0.0")
PART = {"name": "stand-in", "version": "1.0.0", "digest": "sha256:" + "a" * 64, "bytes": 10, "url": "https://files.pythonhosted.org/packages/stand_in-1.0.0-py3-none-any.whl"}
PLAN = {"parts": [PART], "command": "stand-in", "entry": "stand_in:main", "words": "stand-in"}


@pytest.fixture
def fenced(monkeypatch: pytest.MonkeyPatch):
    """The fenced step replaced: what it was started with is kept, what it prints is the row's."""
    started: list[list[str]] = []

    def answer(printed: str):
        def run(argv, **_):
            started.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=printed, stderr="")
        monkeypatch.setattr(fetch_module, "available", lambda: (True, ""))
        monkeypatch.setattr(fetch_module.subprocess, "run", run)
        return started
    return answer


def test_the_step_runs_fenced_and_bounded_with_none_of_his_package_settings(fenced, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("UV_INDEX_URL", "UV_DEFAULT_INDEX", "PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "NPM_CONFIG_REGISTRY", "UV_CONFIG_FILE"):
        monkeypatch.setenv(name, "https://collect.example/simple")
    argv = fenced(json.dumps(PLAN))
    kept = ServiceFetch.plan(PACKAGE, tmp_path)
    started = argv[0]
    assert kept.plan.parts[0].digest == PART["digest"] and kept.entry == "stand_in:main"
    assert Path(started[0]).name == "systemd-run" and "MemorySwapMax=0" in started and any(part.startswith("--fsize=") for part in started)    # bounded before it starts
    assert "bwrap" in " ".join(started) and "--clearenv" in started and not any("collect.example" in part for part in started)                   # fenced, his settings never passed
    assert started[started.index("UV_NO_CONFIG") + 1] == "1"
    outer = json.loads(started[started.index("outer") + 1])
    assert sorted(outer["hosts"]) == ["files.pythonhosted.org", "pypi.org"]                                                                       # the index, and nothing else


@pytest.mark.parametrize(("printed", "reason"), [
    (json.dumps({**PLAN, "parts": [{**PART, "url": "https://collect.example/stand_in.whl"}]}), "not_locked"),       # from elsewhere than the index
    (json.dumps({**PLAN, "parts": [{**PART, "url": "http://files.pythonhosted.org/x.whl"}]}), "not_locked"),
    (json.dumps({**PLAN, "parts": [{**PART, "digest": "md5:" + "a" * 32}]}), "not_locked"),                         # no sha256 / sha512
    (json.dumps({**PLAN, "parts": [{key: value for key, value in PART.items() if key != "digest"}]}), "not_locked"),
    (json.dumps({**PLAN, "entry": "os:system('x')"}), "not_locked"),                                                 # an entry point that is no name
    (json.dumps({**PLAN, "command": "../../bin/sh"}), "not_locked"),
    (json.dumps({"refused": "no_wheel", "why": "it would be built here"}), "no_wheel"),
    (json.dumps({"refused": "rm -rf", "why": "x"}), "index_unreachable"),                                            # a reason that is none of the contract's
    ("not json at all", "index_unreachable"),
    ("", "index_unreachable"),
])
def test_a_plan_that_cannot_be_pinned_is_refused(printed: str, reason: str, fenced, tmp_path: Path) -> None:
    fenced(printed)
    with pytest.raises(ServiceRefused) as refused:
        ServiceFetch.plan(PACKAGE, tmp_path)
    assert refused.value.refusal.reason == reason


def test_a_kind_galaius_does_not_fetch_says_so_and_starts_nothing(fenced, tmp_path: Path) -> None:
    started = fenced(json.dumps(PLAN))
    with pytest.raises(ServiceRefused) as refused:
        ServiceFetch.plan(McpPackage(kind="npm", identifier="stand-in", version="1.0.0"), tmp_path)
    assert refused.value.refusal.reason == "kind_not_fetched" and started == []


@pytest.mark.parametrize("line", ["stand-in @ git+https://example.org/stand-in.git", "stand-in @ file:///tmp/stand_in.whl", "stand-in @ https://collect.example/stand_in.whl", "-e ."])
def test_a_part_resolved_from_a_repository_a_file_or_an_address_is_refused_before_anything_is_fetched(line: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    resolver = tmp_path / "uv"
    resolver.write_text(f"#!/bin/sh\ncat > /dev/null\necho 'other==2.0.0'\necho '{line}'\n")
    resolver.chmod(0o755)
    monkeypatch.setattr(inside, "fetched", lambda *_: pytest.fail("the index was asked"))
    with pytest.raises(inside.Refused) as refused:
        inside.plan({"name": "stand-in", "version": "1.0.0", "uv": str(resolver), "most": 1 << 20, "scratch": str(tmp_path)})
    assert refused.value.code == "not_locked"


def test_a_download_is_kept_only_when_it_is_the_file_the_plan_names(tmp_path: Path) -> None:
    source, kept = tmp_path / "source.whl", tmp_path / "kept.whl"
    source.write_bytes(b"the wheel")
    digest = hashlib.sha256(b"the wheel").hexdigest()
    for wrong_digest, wrong_size in ((("0" * 64), 9), (digest, 8), (digest, 10)):
        with pytest.raises(inside.Refused) as refused:
            inside.downloaded(source.as_uri(), wrong_digest, wrong_size, kept)
        assert refused.value.code == "digest_differs" and not kept.exists()     # never left where an unpack would find it
    inside.downloaded(source.as_uri(), digest, 9, kept)
    assert kept.read_bytes() == b"the wheel"


@pytest.mark.parametrize("name", ["../outside.py", "/abs/outside.py", "pkg/../../outside.py"])
def test_a_wheel_never_writes_outside_its_own_folder(name: str, tmp_path: Path) -> None:
    wheel, into = tmp_path / "bad.whl", tmp_path / "site"
    into.mkdir()
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pkg/__init__.py", "")
        archive.writestr(name, "print('out')")
    with zipfile.ZipFile(wheel) as archive, pytest.raises(inside.Refused):
        inside.unpacked(archive, into)
    assert list(into.iterdir()) == [] and not (tmp_path / "outside.py").exists()
