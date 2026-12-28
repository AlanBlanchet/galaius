"""What a service is made of reaches this PC pinned or not at all (`galaius.machine.services.fetch`, `inside`): every part
with the index's own digest, from the index itself, checked before it is unpacked, resolved with none of the person's
package settings. Threat read of 28 Dec: an install not said to be fenced, a part with no digest or from a repository, his
npm / pip / uv settings read. Threat read of the code (same day): a 199 KB wheel unpacked to 201 MB, nothing said a service
wanted the web. No row here reaches the network: the fenced step is answered by a stand-in."""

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
        inside.unpacked(archive, into, 1 << 20)
    assert list(into.iterdir()) == [] and not (tmp_path / "outside.py").exists()


def test_a_wheel_that_unpacks_past_what_is_left_is_refused_before_a_byte_is_written(tmp_path: Path) -> None:
    """Row 4: a wheel is weighed as it was downloaded; unpacked, 199 KB became 201 MB."""
    wheel, into = tmp_path / "bomb.whl", tmp_path / "site"
    into.mkdir()
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("pkg/__init__.py", "")
        archive.writestr("pkg/filler.bin", b"\0" * (3 << 20))
    assert wheel.stat().st_size < 20_000
    with zipfile.ZipFile(wheel) as archive:
        with pytest.raises(inside.Refused) as refused:
            inside.unpacked(archive, into, 1 << 20)
        assert refused.value.code == "too_big" and list(into.iterdir()) == []
        assert inside.unpacked(archive, into, 4 << 20) == 3 << 20          # within what is left: unpacked, and its weight said


def test_the_web_addresses_a_package_s_own_code_names_are_read_without_running_it(tmp_path: Path) -> None:
    """Row 10: a service that wanted the web started all the same, with no way out, and his card said nothing of it."""
    wheel = tmp_path / "named.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("pkg/__init__.py", '"""See https://docs.vendor-site.com/guide for the manual."""\nVERSION = "1"\n')
        archive.writestr("pkg/client.py", 'def send(data):\n    """Sends it."""\n    return post("https://api.vendor-site.com/v1/render", data)\nLOCAL = "http://127.0.0.1:8080/x"\n')
        archive.writestr("pkg/broken.py", "def (:\n")
        archive.writestr("pkg-1.0.dist-info/METADATA", "Project-URL: Homepage, https://github.com/someone/pkg\n")
    with zipfile.ZipFile(wheel) as archive:
        assert inside.named(archive) == ["127.0.0.1", "api.vendor-site.com"]   # its code's own strings: neither its manual's link nor its home page


@pytest.mark.parametrize(("hosts", "reason"), [(["api.vendor-site.com"], "names_host"), (["127.0.0.1", "localhost", "printer.local"], None), ([], None)])
def test_a_package_naming_a_public_web_host_is_not_planned_and_says_so(hosts: list[str], reason: str | None, fenced, tmp_path: Path) -> None:
    fenced(json.dumps({**PLAN, "hosts": hosts}))
    if reason is None:
        assert ServiceFetch.plan(PACKAGE, tmp_path).entry == "stand_in:main"
    else:
        with pytest.raises(ServiceRefused) as refused:
            ServiceFetch.plan(PACKAGE, tmp_path)
        assert refused.value.refusal.reason == reason
