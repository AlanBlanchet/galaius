"""The deep pilot (`galaius.agents.catalog.pilot`) and the track record (`galaius.agents.catalog.track`): arms planned once
and shared, graded by known answer and blind pairwise in both orders, the noise floor, the verdict rule, the Wilson bounds."""

import json
from typing import ClassVar

import pytest

from galaius.agents.catalog.assessment import Assessor, Candidate, Judge, Judges, Store
from galaius.agents.catalog.pilot import Pilot, PilotResult, result_key
from galaius.agents.catalog.track import Judged, Track, wilson

DEFECTS = ("the chip covers the state word on phones", "the e-mail is cut between 600 and 1024 px")
GOOD = "1. On phones the new chip covers the state word Ready at 360 px.\n2. Between 600 and 1024 px the e-mail is cut much shorter.\nDO NOT SHIP"
POOR = "1. The colours are a little dull on the card.\nSHIP"


class Scripted(Judge):
    """Names a defect when a line of the review holds its word (quoting that line); prefers the review naming more of them;
    `side` overrides the pairwise answer."""

    words: ClassVar[dict[str, str]] = {DEFECTS[0]: "chip covers", DEFECTS[1]: "e-mail"}
    side: ClassVar[str | None] = None

    def ask(self, prompt: str, key: str) -> dict:
        if "A known defect" in prompt:
            defect = prompt.splitlines()[1]
            review = prompt.split("<<review-")[2].split(">>", 1)[1]   # [1] is the sentence naming the marker
            line = next((line for line in review.splitlines() if self.words[defect] in line), None)
            return {"named": line is not None, "quote": line or ""}
        one, two = prompt.split("<<review-1-")[1], prompt.split("<<review-2-")[1]
        if Scripted.side is not None:
            return {"winner": Scripted.side}
        score = lambda text: sum(word in text.split("<<")[0] for word in self.words.values())   # noqa: E731
        return {"winner": "1" if score(one) > score(two) else "2" if score(two) > score(one) else "tie"}


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "root", tmp_path / "kept")
    Scripted.side = None
    folder = tmp_path / "kept" / "pilot" / "ui"
    folder.mkdir(parents=True)
    handed = tmp_path / "change.md"
    handed.write_text("diff")
    folder.joinpath("tasks.json").write_text(json.dumps([{"id": f"t{at}", "task": "Review it", "files": [str(handed)], "key": list(DEFECTS)} for at in (1, 2, 3)]))
    judges = Judges([(Scripted(family=family, model="m", base="https://x.example.org"), lambda: "k") for family in ("gemini", "mistral")])
    return Pilot("ui", "visual-critic", judges)


def run(pilot, entries, reports, at_once=4, max_arms=10):
    """Steps the pilot with arms answering from `reports` (arm name → report), every started arm ended at once."""
    started: dict[str, str] = {}

    def spawn(arm, task, name):
        started[f"run-{len(started)}"] = arm
        return f"run-{len(started) - 1}"

    ended = lambda run: (reports[started[run]], False)   # noqa: E731
    pilot.step(entries, at_once=at_once, max_arms=max_arms, spawn=spawn, ended=ended)          # starts the arms
    return pilot.step(entries, at_once=at_once, max_arms=max_arms, spawn=spawn, ended=ended), started   # reads them, grades


def test_arms_a_are_shared_with_a_noise_run_and_the_spend_cap_holds(pilot):
    entries = [("e1", "d1"), ("e2", "d2")]
    assert len(pilot.plan(entries, pilot.tasks())) == 4 + 3 * 2
    (_, notes), started = run(pilot, entries, {"role:visual-critic": POOR, "e1": GOOD, "e2": GOOD}, max_arms=5)
    assert len(started) == 5 and sum("not started" in note for note in notes) == 5


def test_an_entry_better_on_recall_and_judged_better_passes(pilot):
    (verdicts, _), _ = run(pilot, [("e1", "d1")], {"role:visual-critic": POOR, "e1": GOOD}, at_once=10)
    assert verdicts[0].verdict == "pass" and not verdicts[0].noisy
    assert all((grade.recall_b, grade.recall_a, grade.pairwise) == (2, 0, "b") for grade in verdicts[0].grades)
    assert "pilot PASS (ui, vs visual-critic)" == verdicts[0].said()


def test_an_entry_worse_than_our_role_fails_with_its_reasons_and_is_refused(pilot):
    (verdicts, _), _ = run(pilot, [("e1", "d1")], {"role:visual-critic": GOOD, "e1": POOR}, at_once=10)
    assert verdicts[0].verdict == "fail" and "t1: recall 0/2 < 2/2 of visual-critic" in verdicts[0].reasons
    body = "Some text"
    Store().write(result_key("ui", Candidate(key="e9", title="t", body=body).digest), verdicts[0].model_copy(update={"digest": "x"}).model_dump(mode="json"))
    judged = Assessor(Judges(())).assess("need", [Candidate(key="e9", title="t", body=body)])[0]
    assert judged.refused and judged.reasons[0].criterion == "C3 pilot"


def test_judges_picking_a_side_between_two_runs_of_our_role_make_pairwise_noise(pilot):
    Scripted.side = "1"   # always the first shown: consistent in neither order, so a tie; the noise floor needs a real side
    (verdicts, _), _ = run(pilot, [("e1", "d1")], {"role:visual-critic": POOR, "e1": GOOD}, at_once=10)
    assert not verdicts[0].noisy and verdicts[0].verdict == "fail" and "judged better than visual-critic on no task" in verdicts[0].reasons


def test_a_passed_pilot_ranks_above_unproven_entries(pilot):
    body = "Some text"
    digest = Candidate(key="e1", title="t", body=body).digest
    result = PilotResult(domain="ui", entry="e1", digest=digest, role="visual-critic", verdict="pass", noisy=False, grades=(), arms={}, judges="j")
    Store().write(result_key("ui", digest), result.model_dump(mode="json"))
    judged = Assessor(Judges(())).assess("need", [Candidate(key="e1", title="t", body=body)])[0]
    assert judged.tier == -1 and "pilot PASS (ui, vs visual-critic)" in judged.line()


def test_wilson_bounds_and_the_track_states():
    low, high = wilson(9, 10)
    assert 0.6 < low < 0.7 and 0.97 < high <= 1
    base = [Judged(maker=f"m{at}", role="app-engineer", entry=None, critic="c", passed=at < 2) for at in range(10)]   # 20 % base
    good = [Judged(maker=f"g{at}", role="app-engineer", entry="E", critic="c", passed=True) for at in range(6)]
    bad = [Judged(maker=f"b{at}", role="app-engineer", entry="B", critic="c", passed=False) for at in range(6)]
    few = [Judged(maker="f", role="app-engineer", entry="F", critic="c", passed=False)]
    assert Track.of("E", base + good, 14).state == "proven"
    assert Track.of("B", [*base, *[row.model_copy(update={"passed": True}) for row in base]] + bad, 14).state == "demoted"
    assert Track.of("F", base + few, 14).state == "unproven" and "unproven" in Track.of("F", base + few, 14).said()
    assert Track.of("N", base, 14).said().startswith("track: no run of it judged")


def test_a_demoted_entry_is_refused_with_its_numbers():
    bad = Track(state="demoted", runs=6, passed=0, role="app-engineer", base_runs=20, base_passed=10, days=14)
    judged = Assessor(Judges(())).assess("need", [Candidate(key="e1", title="t", body="x")], tracks={"e1": bad})[0]
    assert judged.refused and judged.reasons[-1].criterion == "C6 track" and "0/6 first-round PASS" in judged.refusal()


def test_a_judge_naming_defects_in_an_unrelated_review_is_left_out_of_the_task(pilot):
    class Yes(Scripted):
        def ask(self, prompt, key):
            if "A known defect" in prompt:
                review = prompt.split("<<review-")[2].split(">>", 1)[1]
                return {"named": True, "quote": review.strip().splitlines()[0]}
            return super().ask(prompt, key)

    pilot.judges = Judges([(Yes(family="mistral", model="m2", base="https://x.example.org"), lambda: "k"),
                           (Scripted(family="gemini", model="m1", base="https://x.example.org"), lambda: "k")])
    task = pilot.tasks()[0]
    assert pilot.calibrated(task).families == ("gemini",)
