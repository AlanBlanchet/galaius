"""The cheap pass judging an entry for a need before use (`galaius.agents.catalog.assessment`): code gates refuse alone, a
judge's cover counts only when its quote is in the text, two judges combine by rule, verdicts are kept per text, a refused
community entry cannot start and one of our own skills is never refused."""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import pytest
from galaius_core import CommunityAuthor, CommunityPage, CommunityPrompt, CommunitySources

from galaius.agents.catalog import assessment, community
from galaius.agents.catalog.assessment import Assessor, Candidate, Judge, Judges, Store, combined, found
from galaius.agents.catalog.community import CommunityAgent

BODY = """# Spacing review
- Measure every gap with the browser's computed style and compare it to the 4 px grid.
- Report each margin that is not a multiple of 4 px with its selector.
## Example
```
.card { margin: 6px }  ->  .card { margin: 8px }
```
"""
COVER = "Measure every gap with the browser's computed style"


class Scripted(Judge):
    """A judge answering from a script: the fit question, the need split, each quality item."""

    def ask(self, prompt: str, key: str) -> dict:
        Scripted.calls += 1
        if "Split this need" in prompt:
            return {"subtasks": ["measure gaps", "compare to the grid", "report offenders"]}
        if "Sub-tasks:" in prompt:
            return {"covers": [{"subtask": at, "covered": True, "quote": self.quotes[at - 1]} for at in (1, 2, 3)]}
        if "CONTRADICT" in prompt:
            return {"contradictions": [{"line_a": 900, "line_b": 901}]}   # lines the text does not have: no contradiction
        if "DEPRECATED" in prompt:
            return {"deprecated": []}
        if "WORKED EXAMPLE" in prompt:
            return {"pass": True, "quote": ".card { margin: 6px }"}
        return {"pass": self.verdict}

    calls: ClassVar[int] = 0
    quotes: ClassVar[tuple[str, ...]] = ()
    verdict: bool = True


def judges(*scripted: Scripted) -> Judges:
    return Judges([(judge, lambda: "key") for judge in scripted])


def judge(family: str, verdict: bool = True) -> Scripted:
    return Scripted(family=family, model="m", base="https://x.example.org", folder=Path("/nowhere"), verdict=verdict)


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(Store, "root", tmp_path / "kept")
    Scripted.calls = 0
    Scripted.quotes = (COVER, "compare it to the 4 px grid", "Report each margin that is not a multiple")


def test_a_quote_counts_only_when_found_word_for_word_and_long_enough():
    assert found("L2: - measure every gap with the browser's   computed style", BODY)
    assert not found("Measure every gap with a ruler held to the screen", BODY)   # made up
    assert not found("grid", BODY) and not found(None, BODY)


def test_combined_by_rule_never_an_average():
    assert [combined(votes) for votes in ([True, True], [False, False], [True, False], [])] == ["pass", "fail", "split", "unjudged"]


def test_code_gates_refuse_without_any_judge_call():
    big = Candidate(key="big", title="t", body="word " * 40_000)
    unscreened = Candidate(key="raw", title="t", body=BODY, screened=False)
    found_ = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [big, unscreened])
    assert [reason.criterion for reason in found_[0].reasons] == ["C5 size"] and "50,000 tokens > 8,000" in found_[0].reasons[0].said
    assert [reason.criterion for reason in found_[1].reasons] == ["C0 safety"]
    assert all(one.refused for one in found_) and Scripted.calls == 0


def test_two_agreeing_judges_admit_a_text_that_covers_the_need_and_its_verdict_is_kept():
    pair = judges(judge("gemini"), judge("mistral"))
    first = Assessor(pair).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert (first.fit, first.subtasks, first.quality, first.refused, first.split) == (3, 3, 6, False, False)
    assert "fit 3/3 · quality 6/6" in first.line() and "judges gemini, mistral" in first.line()
    asked = Scripted.calls
    again = Assessor(pair).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert Scripted.calls == asked and again.fit == 3   # kept per text and need: never asked twice


def test_made_up_covers_refuse_on_fit_with_the_uncovered_subtasks_named():
    Scripted.quotes = ("Measure gaps with a ruler", "invented line about the grid", "Report each margin that is not a multiple")
    judged = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert judged.refused and judged.fit == 1
    assert "C1 fit 1/3 sub-tasks covered" in judged.refusal() and "« measure gaps »" in judged.refusal()


def test_a_split_passes_the_gate_and_ranks_after_unanimous_ones():
    pair = judges(judge("gemini"), judge("mistral", verdict=False))
    split = Assessor(pair).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert not split.refused and split.split and split.tier == 1


def test_a_stale_source_and_a_text_without_example_lose_their_items():
    old = datetime.now(UTC) - timedelta(days=800)
    bare = "- Use the grid.\n- Check gaps.\n"
    items = Assessor(judges(judge("gemini"))).items(Candidate(key="a", title="t", body=bare, updated=old))
    assert items["fresh"] == "fail" and items["example"] == "fail"


def test_our_own_skill_is_never_refused_but_reported():
    Scripted.quotes = ("nothing like this", "nor this one here", "nor this other one")
    own = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="skill:x", title="t", body=BODY, own=True)])[0]
    assert own.reasons and not own.refused and "reported for librarian" in own.line()


def test_no_judge_reachable_leaves_the_code_gates_and_says_so():
    judged = Assessor(Judges(())).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert not judged.refused and judged.fit is None and "fit not judged" in judged.line()


def entry(title: str, body: str = BODY) -> CommunityPrompt:
    return CommunityPrompt(id=uuid4(), kind="skill", reviewed=True, title=title, summary="s", body=body, tags=(),
                           author=CommunityAuthor(display_name="maker", kind="source"), published_at=datetime.now(UTC), copies_total=0,
                           uses_total=0, source_digest=hashlib.sha256(body.encode()).hexdigest(), stars=10)


class Workspace:
    def __init__(self, entries) -> None:
        self.entries = {str(one.id): one for one in entries}

    def community(self, query):
        return CommunityPage(entries=tuple(self.entries.values()), next=None, sort="popular")

    def community_sources(self):
        return CommunitySources(sources=())

    def community_entry(self, identity):
        return self.entries[str(identity)]


@pytest.fixture
def served(monkeypatch):
    def serve(entries, *scripted):
        monkeypatch.setattr(community.ServerWorkspace, "configured", classmethod(lambda cls: Workspace(entries)))
        monkeypatch.setattr(CommunityAgent, "installed", staticmethod(lambda words: []))
        monkeypatch.setattr(assessment.Judges, "reachable", classmethod(lambda cls, wanted=2: judges(*scripted)))
    return serve


def test_a_refused_entry_is_listed_last_with_its_reasons_and_cannot_start(served):
    fits, unfit = entry("Fits"), entry("Unfit", "- Package the app with a signed installer for every platform.\n")
    served((unfit, fits), judge("gemini"), judge("mistral"))
    text = CommunityAgent.search("spacing review")
    assert text.index("Fits") < text.index("Unfit") and "REFUSED: cannot be started" in text and "C1 fit: 0/3" in text
    with pytest.raises(ValueError, match="below threshold for this task: C1 fit 0/3"):
        CommunityAgent.read(str(unfit.id), "spacing review")
    assert CommunityAgent.read(str(fits.id), "spacing review").title == "Fits"
