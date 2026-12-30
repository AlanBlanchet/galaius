"""`result_write`: an agent's last act hands its person a summary he can read and its files, all of it or nothing."""

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from galaius_core import Locale, OwnerQuestion

from galaius.account.app_language import AppLanguage
from galaius.agents import messaging, registry as reg
from galaius.agents.gateway.tool_gateway import AgentToolList
from galaius.machine.connection.store import MachineFile
from galaius.server import core
from tests.support import register_run

RUN = "maker-1"
SAID = "Tu voulais la vidéo du thème Raccord. Elle est faite, avec son livre. Il manque la musique, que tu n'as pas choisie."
FILES = [{"path": "raccord.mp4", "name": "La vidéo"}, {"path": "book.pdf", "name": "Le livre"}]


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    register_run(RUN, name="maker", parent_run_id="lead-1")
    monkeypatch.setattr(messaging, "asking_run", lambda: RUN)
    monkeypatch.setattr(AppLanguage, "held", lambda _self: Locale.FR)
    monkeypatch.setattr(MachineFile, "read", staticmethod(lambda _path: SimpleNamespace(machine_id="7f0f6c54-54f4-4a0c-8a3e-0f7f4b6f2f10")))
    (own := tmp_path / "own").mkdir()
    (own / "raccord.mp4").write_bytes(b"film")
    (own / "book.pdf").write_bytes(b"book")
    monkeypatch.chdir(own)
    return own


async def _write(**given) -> str:
    """As an agent calls it, through the tool's schema."""
    return str(await core.mcp._tool_manager.call_tool("result_write", given))


def _record() -> dict:
    return json.loads(reg._record_path(RUN).read_text())


def _ends() -> None:
    reg._update_fields(RUN, {"status": "done", "finished_at": time.time()})


@pytest.mark.asyncio
async def test_what_it_hands_over_shows_once_its_turn_ends_and_its_files_are_its_own(folder: Path) -> None:
    assert "Kept: your summary and 2 file(s)" in await _write(summary=SAID, files=FILES)
    assert "result" not in _record() and _record()["result_next"]["summary"] == SAID, "never while it works"
    _ends()
    result = reg.get_run(RUN).result
    assert "result_next" not in _record() and (result.summary, [(file.name, file.file, file.size) for file in result.files]) == (SAID, [("La vidéo", "raccord.mp4", 4), ("Le livre", "book.pdf", 4)])
    assert [reg.RunFiles.entry(RUN, file.key).story.maker for file in result.files] == [RUN, RUN]


@pytest.mark.asyncio
async def test_at_work_again_it_keeps_its_former_result_until_its_new_end(folder: Path) -> None:
    await _write(summary=SAID)
    _ends()
    reg.begin_turn(RUN, pid=1)
    assert "Kept" in await _write(summary="Tu voulais la musique. Elle est dans la vidéo.")
    assert reg.get_run(RUN).result.summary == SAID
    _ends()
    assert reg.get_run(RUN).result.summary.startswith("Tu voulais la musique")
    reg.begin_turn(RUN, pid=1)
    _ends()
    assert reg.get_run(RUN).result.summary.startswith("Tu voulais la musique"), "a turn handing over nothing leaves it"


@pytest.mark.asyncio
@pytest.mark.parametrize(("given", "why"), [
    pytest.param({"summary": "The video you wanted is done and it is in your files."}, "his app is in French", id="English in a French app"),
    pytest.param({"summary": "La vidéo est faite : https://exemple.fr/raccord"}, "an address", id="an address"),
    pytest.param({"summary": " ".join(["mot"] * 61)}, "61 words", id="61 words"),
    pytest.param({"summary": SAID, "files": [{"path": "raccord.mp4"}]}, "raccord.mp4: no name for him", id="a file with no name"),
    pytest.param({"summary": SAID, "files": [*FILES, {"path": "none.png", "name": "Le dessin"}]}, "none.png", id="a file that is not there"),
    pytest.param({"summary": " "}, "summary", id="nothing said"),
])
async def test_what_he_could_not_read_is_refused_and_nothing_is_kept(folder: Path, given: dict, why: str) -> None:
    said = await _write(**{"files": FILES, **given})
    assert "ERROR: not kept" in said and why in said and "result_next" not in _record() and not list(reg.agents_dir().glob("*.file.*"))


@pytest.mark.asyncio
async def test_an_agent_with_no_file_hands_over_its_summary(folder: Path) -> None:
    assert "Kept: your summary;" in await _write(summary=SAID)
    _ends()
    assert reg.get_run(RUN).result.files == ()


def test_every_role_with_a_tool_list_is_granted_it() -> None:
    assert "mcp__galaius__result_write" in AgentToolList().granted("any", ["Read"], "mcp__galaius__")


def test_a_run_and_a_question_recorded_before_read_as_they_did(folder: Path) -> None:
    assert reg.get_run(RUN).result is None and not {"result", "result_next"} & set(_record())
    held = {"question": "Garder ?", "criticality": "public", "reason": "x", "options": [{"label": "Oui", "consequence": "a"}, {"label": "Non", "consequence": "b"}]}
    assert OwnerQuestion.model_validate(held).kind is None
