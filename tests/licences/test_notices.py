"""Everything galaius hands out says whose it is and under which licence (`galaius/licences`): a package with no licence text, one
nobody judged, one under a licence asking for the whole program's source, or a changed copy of a weak copyleft one fails here."""

import base64
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform != "win32":
    import pwd

from galaius.licences.notices import Crates, Interpreter, Notices, PythonPackages
from tests.support.paths import REPO

#: Each native program we build: its workspace, its crate.
PROGRAMS = {"galaius-front": "rust", "galaius-window": "rust/ui", "galaius-desktop": "rust/ui", "galaius-page": "rust/ui"}


def test_every_python_package_galaius_needs_on_this_system_has_its_notice() -> None:
    notices = PythonPackages.notices("galaius", None, (Interpreter.notice(),))
    assert notices.problems() == []
    held = {notice.name: notice for notice in notices.notices}
    assert {"certifi", "tqdm", "pydantic", "Python"} <= held.keys() and "pytest" not in held, "what it needs, not this checkout's tools"
    text, version = notices.text(), held["certifi"].version
    assert f"certifi {version}\n    Licence: MPL-2.0\n    Source: https://pypi.org/project/certifi/{version}/\n    Unmodified" in text


@pytest.mark.timeout(600)   # cargo waits while another build on this computer holds its lock
@pytest.mark.parametrize("program", PROGRAMS)
def test_every_crate_in_a_native_program_has_its_notice(program: str) -> None:
    folder, required = REPO / PROGRAMS[program], os.environ.get("GALAIUS_TEST_CRATES") == "required"   # the `native` job: nothing skipped there
    if sys.platform == "win32":
        pytest.skip("read once for every system, on Linux and macOS")
    environment = os.environ | {"HOME": pwd.getpwuid(os.getuid()).pw_dir}   # a test's own home has no compiler and no crates
    if not required and (shutil.which("cargo") is None or subprocess.run(["cargo", "metadata", "--locked", "--offline", "--format-version", "1"], cwd=folder, env=environment,
                                                                         capture_output=True, check=False).returncode):
        pytest.skip("the crates are not on this computer (cargo fetch --locked)")
    notices = Crates.notices(folder, program, None, "1.0.0", environment)
    assert notices.problems() == [] and len(notices.notices) > 5
    held = {notice.name: notice for notice in notices.notices}
    if program == "galaius-page":   # reads with someone else's crate, kept changed in this repository
        assert held["pulldown-cmark"].texts and held["pulldown-cmark"].source.startswith("https://github.com/")


def test_the_interpreters_licences_are_those_of_the_one_the_program_is_built_on() -> None:
    spec = importlib.util.spec_from_file_location("bundle", REPO / "scripts" / "bundle.py")
    bundle = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bundle)
    notice = Interpreter.notice()
    assert notice.version == bundle.INTERPRETER.version and notice.source.endswith(f"/{bundle.INTERPRETER.build}"), (
        f"python -m galaius.licences interpreter --version {bundle.INTERPRETER.version} --build {bundle.INTERPRETER.build}")


def installed(site: Path, name: str, licence: str, text: str | None) -> Path:
    """A package as an installer leaves it, its RECORD naming each file's sha256."""
    files = {f"{name}/__init__.py": "x = 1\n", f"{name}-1.0.dist-info/METADATA": f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\nLicense-Expression: {licence}\n"}
    if text is not None:
        files[f"{name}-1.0.dist-info/licenses/LICENSE"] = text
    record = ""
    for path, body in files.items():
        (site / path).parent.mkdir(parents=True, exist_ok=True)
        (site / path).write_bytes(body.encode())
        record += f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(body.encode()).digest()).decode().rstrip('=')},{len(body)}\n"
    (site / f"{name}-1.0.dist-info/RECORD").write_text(record)
    return site / name / "__init__.py"


@pytest.mark.parametrize(("licence", "text", "changed", "refused"), [
    ("MIT", "its text", False, None), ("MIT", None, False, None), ("MPL-2.0", "its text", False, None),
    ("ISC", None, False, "no text"), ("GPL-3.0-only", "its text", False, "whole program"), ("Custom", "its text", False, "no licence judged"),
    ("MPL-2.0", "its text", True, "ours is changed")],
    ids=["own-text", "published-text", "weak", "no-text", "strong", "unknown", "weak-changed"])
def test_a_program_is_not_built_with_a_package_it_may_not_hand_out(tmp_path: Path, licence: str, text: str | None, changed: bool, refused: str | None) -> None:
    code = installed(tmp_path / "site", "sample", licence, text)
    if changed:
        code.write_text("x = 2\n")
    notices: Notices = PythonPackages.notices("galaius", tmp_path / "site")
    out = tmp_path / "out" / "NOTICES.txt"
    if refused:
        with pytest.raises(SystemExit, match=f"sample 1.0.*{refused}"):
            notices.written(out)
        assert not out.exists()
        return
    said = notices.written(out).read_text(encoding="utf-8")
    assert "sample 1.0\n    Licence: " in said and (text or "Permission is hereby granted") in said and "<year>" not in said
