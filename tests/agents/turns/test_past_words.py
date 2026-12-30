"""`galaius agents titles`: words given afterwards to calls already made, and taken back whole."""

import json
import uuid

import pytest
from galaius_core.locale import Locale

from galaius.account.app_language import AppLanguage
from galaius.agents import registry as reg
from galaius.agents.turns import past_words
from galaius.agents.turns.past_words import PastWords
from galaius.cli.commands.agents.titles import agents_titles
from tests.support import register_run

LEAD, PLAIN, TITLED, ENGLISH, OTHER = (str(uuid.UUID(int=n << 96 | 0xC)) for n in range(0x3A2B3C41, 0x3A2B3C46))
TASK = "Fix the title of each call.\nRead the brief first."


@pytest.fixture
def runs(monkeypatch, tmp_path):
    """A lead and four calls of it: untitled, titled in French, titled in English before the check, and one of another project."""
    held = AppLanguage(path=tmp_path / "app-language")
    held.keep("fr")
    monkeypatch.setattr(AppLanguage, "default", classmethod(lambda cls: held))
    register_run(LEAD, task="Refais les titres", cwd="/work/shop")
    for run, title, folder in ((PLAIN, "", "shop"), (TITLED, "Titre de chaque appel", "shop"), (ENGLISH, "Fix login", "shop"), (OTHER, "", "bakery")):
        register_run(run, task=TASK, parent_run_id=LEAD, cwd=f"/work/{folder}", title=title)
    return tmp_path


def stored(run: str) -> dict:
    return json.loads((reg.agents_dir() / f"{run}.json").read_text())


def test_it_lists_the_calls_that_lack_words_and_changes_nothing(runs, capsys):
    before = {run: stored(run) for run in (LEAD, PLAIN, TITLED, ENGLISH, OTHER)}
    listed = lambda **asked: set(PastWords(language=Locale.FR, **asked).runs)
    assert (listed(), listed(project="Shop"), listed(wanted="other_language"), listed(since=9e12)) == ({PLAIN, OTHER}, {PLAIN}, {ENGLISH}, set())
    agents_titles(project="shop", to=runs / "list.json")
    said = capsys.readouterr().out
    assert said.startswith("1 runs, listed in") and "shop: 1 (words now: en 1)" in said
    assert [(call["run_id"], call["task"]) for call in json.loads((runs / "list.json").read_text())] == [(PLAIN, TASK)]
    assert {run: stored(run) for run in before} == before


def test_a_run_is_called_by_a_run_or_from_an_editor_never_by_the_person(runs):
    from_editor, opened = (str(uuid.UUID(int=n << 96 | 0xD)) for n in (1, 2))
    register_run(from_editor, task=TASK, cwd="/work/shop", session_id=str(uuid.UUID(int=7)))
    register_run(opened, task="Refais la page", cwd="/work/shop", session_id=f"web-{uuid.UUID(int=8)}")
    assert set(PastWords(language=Locale.FR, project="shop").runs) == {PLAIN, from_editor}


def test_a_title_given_afterwards_leaves_the_task_and_is_taken_back(runs, capsys):
    before = {run: reg.get_run(run) for run in (PLAIN, ENGLISH)}
    for given, asked in (({PLAIN: "Titres lisibles pour les appels"}, {}), ({ENGLISH: "Réparer la connexion"}, {"other_language": True})):
        (runs / "given.json").write_text(json.dumps(given))
        agents_titles(write=runs / "given.json", **asked)
        (run, title), kept = *given.items(), capsys.readouterr().out.rpartition("--undo ")[2].strip(" )\n")
        now = reg.get_run(run)
        assert (now.title, [(each.title, each.message) for each in now.titles], now.task) == (title, [(title, "")], TASK)
        assert now.titles[0].at == (before[run].titles[0].at if before[run].titles else before[run].started_at)
        agents_titles(undo=past_words.Path(kept))
        assert capsys.readouterr().out == "1 put back\n"
        assert reg.get_run(run).model_dump() == before[run].model_dump()


@pytest.mark.parametrize(("run", "words", "why"), [
    (PLAIN, "Fix login", "reads as English"), (PLAIN, "", "one line of 6 words at most"), (PLAIN, "Lire notes/brief.md", "carries a path"),
    (TITLED, "Un autre titre", "not a run this lists"), ("no-such-run", "Un autre titre", "not a run this lists")])
def test_one_title_refused_and_none_is_written(runs, capsys, run, words, why):
    before = stored(OTHER)
    (runs / "given.json").write_text(json.dumps({OTHER: "Goûter la tarte", run: words}))
    with pytest.raises(SystemExit):
        agents_titles(write=runs / "given.json")
    said = capsys.readouterr()
    assert why in said.err and not said.out and stored(OTHER) == before


def test_a_record_that_moved_since_is_left_as_it_is(runs, monkeypatch):
    past = PastWords(language=Locale.FR)
    assert set(past.runs) == {PLAIN, OTHER}
    reg.call_titled(PLAIN, "Donné entre-temps", "m2")   # its caller titles its next work while the words are written
    kept, written = past.write({PLAIN: "Titres lisibles", OTHER: "Goûter la tarte"}, runs / "kept.json")
    assert (written, reg.get_run(PLAIN).title) == ((OTHER,), "Donné entre-temps")
    reg.call_titled(OTHER, "Autre chose ensuite", "m3")
    assert past_words.take_back(kept) == ((), (PLAIN, OTHER)) and reg.get_run(OTHER).title == "Autre chose ensuite"


def test_a_summary_is_given_to_a_run_that_ended_with_none(runs):
    asked = lambda: PastWords(wanted="summaries", language=Locale.FR)
    assert PLAIN not in asked().runs   # at work: its own is still to come
    reg.finish(PLAIN, exit_code=0, first=0)
    ended, past = reg.get_run(PLAIN), asked()
    assert set(past.runs) == {PLAIN} and past.refused({PLAIN: "Done, see `call_title.py`"}) and past.refused({PLAIN: ""})
    kept, _written = past.write({PLAIN: "Les titres des appels étaient en anglais. Ils se lisent en français."}, runs / "kept.json")
    now = reg.get_run(PLAIN)
    assert (now.result.summary, now.result.at, now.task) == ("Les titres des appels étaient en anglais. Ils se lisent en français.", ended.finished_at, TASK) and not asked().runs
    past_words.take_back(kept)
    assert reg.get_run(PLAIN).result is None and set(asked().runs) == {PLAIN}
