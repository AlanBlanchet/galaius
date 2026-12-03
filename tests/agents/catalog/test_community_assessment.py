"""The cheap pass judging an entry for a need before use (`galaius.agents.catalog.assessment`): code gates refuse alone, a
judge's cover counts only when its quote is in the text, two judges combine by rule, verdicts are kept per text, a refused
community entry cannot start (nor one no judge could judge) and one of our own skills is never refused."""

import hashlib
import io
import json
import re
import zipfile
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import uuid4

import pytest
from galaius_core import CommunityAuthor, CommunityPage, CommunityPrompt, CommunitySources

from galaius.agents.catalog import assessment, community, sources
from galaius.agents.catalog.assessment import Assessment, Assessor, Candidate, Judge, Judges, Store, combined, found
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
        if "Split this need" in prompt or "State the central task" in prompt:
            return {"subtasks": ["measure gaps", "compare to the grid", "report offenders"]}
        if "Sub-tasks:" in prompt:
            return {"covers": [{"subtask": at, "covered": self.family not in Scripted.uncovering, "quote": quote} for at, quote in enumerate(self.quotes, 1)]}
        if "Sub-tasks split on:" in prompt:     # the third judge
            return {"decisions": [{"subtask": int(at), "reason": Scripted.decision[0], "covered": Scripted.decision[1], "quote": Scripted.decision[2]}
                                  for at in re.findall(r"^(\d+)\. ", prompt, re.MULTILINE)]}
        if "your check decides" in prompt:       # the third judge
            asked = [int(at) for at in re.findall(r"^- line (\d+):", prompt, re.MULTILINE)]
            return {"checks": [{"line": at, "reason": Scripted.decision[0], "contradicted": Scripted.checks[self.family], "quote": Scripted.quote} for at in asked]}
        if "Is this request work of that domain" in prompt:   # a pilot domain's scope
            return {"in_domain": Scripted.in_domain}
        if "CONTRADICT" in prompt:
            return {"contradictions": [{"line_a": 900, "line_b": 901}]}   # lines the text does not have: no contradiction
        if "DEPRECATED" in prompt:
            return {"deprecated": []}
        if "Reviewers say these lines" in prompt:   # each judge, every claim raised, in its context
            asked = [int(at) for at in re.findall(r"^- line (\d+):", prompt, re.MULTILINE)]
            return {"checks": [{"line": at, "contradicted": Scripted.checks[self.family], "quote": Scripted.quote} for at in asked] if self.family in Scripted.checks else []}
        if "Is it CORRECT?" in prompt:
            return {"claims": Scripted.claims.get(self.family, []) if any(mark in prompt for mark in ("prime number", "pip install", "torch_dtype")) else []}   # the texts with claims
        if "WORKED EXAMPLE" in prompt:
            return {"pass": True, "quote": Scripted.example}
        return {"pass": self.verdict}

    calls: ClassVar[int] = 0
    quotes: ClassVar[tuple[str, ...]] = ()
    uncovering: ClassVar[set[str]] = set()
    """Families answering every sub-task not covered."""
    decision: ClassVar[tuple[str, bool, str]] = ("", False, "")
    """The third judge's reason, verdict and quote on each sub-task split on (its reason on each claim split on)."""
    claims: ClassVar[dict[str, list[dict]]] = {}
    checks: ClassVar[dict[str, bool]] = {}
    """A family's answer when asked to check the claims another judge raised; none: it gives no answer."""
    example: ClassVar[str] = ".card { margin: 6px }  ->  .card { margin: 8px }"
    in_domain: ClassVar[bool] = True
    quote: ClassVar[str] = ""
    """The line a check on the library's code quotes."""
    verdict: bool = True


def judges(*scripted: Scripted, decider: Scripted | None = None, deciders: tuple[Judge, ...] = ()) -> Judges:
    return Judges([(judge, lambda: "key") for judge in scripted], [(one, lambda: "key") for one in ((decider,) if decider is not None else deciders)])


def judge(family: str, verdict: bool = True) -> Scripted:
    return Scripted(family=family, model="m", base="https://x.example.org", verdict=verdict)


def offline(url):
    raise OSError("no network in a unit test")


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(Store, "root", tmp_path / "kept")
    monkeypatch.setattr(sources, "_fetch", offline)
    Scripted.calls = 0
    Scripted.claims = {}
    Scripted.checks = {}
    Scripted.uncovering = set()
    Scripted.decision = ("", False, "")
    Scripted.in_domain = True
    Scripted.quote = ""
    Scripted.example = ".card { margin: 6px }  ->  .card { margin: 8px }"
    Scripted.quotes = (COVER, COVER, "compare it to the 4 px grid", "Report each margin that is not a multiple")


def test_a_quote_counts_only_as_whole_words_long_enough_or_a_whole_line():
    assert found("L2: - measure every gap with the browser's   computed style", BODY)
    assert found("**Report each margin** that is `not a multiple`", BODY)                  # markdown marks aside
    assert not found("Measure every gap with a ruler held to the screen", BODY)            # made up
    assert not found("easure every gap with the browser", BODY)                            # a fragment inside a word
    assert not found("with its selector", BODY) and not found("grid", BODY)                # a stock phrase, under 5 words
    assert found("- Use the grid.", "- Use the grid.\n- Check gaps.\n") and not found(None, BODY)   # a whole short line
    prose = "Use it when you need to fix spacing, hierarchy and layout issues. Use it for a polish pass."
    assert found("Use it when you need to fix spacing, hierarchy and layout issues.", prose)   # its sentence, the next one after it


def test_a_line_number_must_be_a_number():
    assert not assessment._line(True, ["a line"]) and assessment._line(1, ["a line"])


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
    assert (first.fit, first.subtasks, first.quality, first.refused, first.split) == (4, 4, 6, False, False)   # the need's own words, then 3 facets
    assert "fit 4/4 · quality 6/6" in first.line() and "judges gemini, mistral" in first.line()
    asked = Scripted.calls
    again = Assessor(pair).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert Scripted.calls == asked and again.fit == 4   # kept per text and need: never asked twice
    kept = [path for path in Store.root.iterdir() if path.name.startswith("fit-")]
    assert COVER in kept[0].read_text()                 # each judge's quotes kept: a verdict can be checked afterwards


def test_a_judge_split_gates_on_its_central_one_and_60_percent_of_all():
    Scripted.quotes = (COVER, "Measure gaps with a ruler held up", "compare it to the 4 px grid", "Report each margin that is not a multiple")
    three = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert not three.refused and three.fit == 3                                       # 3/4 with the central one
    Scripted.quotes = (COVER, "Measure gaps with a ruler held up", "an invented line about the grid", "Report each margin that is not a multiple")
    two = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="b", title="t", body=BODY + "\n")])[0]
    assert two.refused and "C1 fit 2/4 sub-tasks covered (the central one and ≥ 60% needed); not covered" in two.refusal()
    Scripted.quotes = ("a made up cover of the whole need", COVER, COVER, COVER)
    need = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="c", title="t", body=BODY + "\n\n")])[0]
    assert need.refused and "3/4 sub-tasks covered" in need.refusal() and "found for: « spacing review » (the central one)" in need.refusal()


LABELLING = """# Build a Custom Annotation Interface

## Overview

Build an HTML page that loads traces from a data source (JSON/CSV file), displays one trace at a time with Pass/Fail buttons, a free-text notes field, and Next/Previous navigation. Save labels to a local file (CSV/SQLite/JSON).

## Data Display

- **Color-code by role or status.** Use left-border colors to distinguish user messages, assistant messages, tool calls, and system prompts at a glance.
- **Highlight what matters most.** Make the primary content reviewers judge visually dominant. Bold key entities (prices, dates, names). Use font size and spacing to create hierarchy.
"""
"""Community entry e3112882 « Build review interface » (ai-evals-course/evals-skills, Apache-2.0), its opening lines: a tool for
labelling model outputs, which a spacing need « seems to match » on one line (product-critic 9897efdb: fit 1/4, yet started)."""


def test_an_entry_that_only_seems_to_match_cannot_start_on_a_ui_spacing_task(served):
    labelling = entry("Build review interface", LABELLING)
    Scripted.quotes = ("Use font size and spacing to create hierarchy.", "Element margins and padding are measured", "Grid alignment", "spacing tokens")
    served((labelling,), judge("gemini"), judge("mistral"))
    with pytest.raises(ValueError, match=r"below threshold for this task: C1 fit 1/4 sub-tasks covered \(the central one and ≥ 60% needed\); not covered"):
        CommunityAgent.read(str(labelling.id), "UI spacing review")
    task = "Review the spacing of the settings page against the 4 px grid at 1440 and 390 px and list each off-grid element"
    with pytest.raises(ValueError, match=r"C1 fit 1/3 sub-tasks covered"):                # a start weighs the task it is started on
        CommunityAgent.read(str(labelling.id), task)


CANVAS = """Approve-before-you-build loop for user interface work: you write a quick, self-contained HTML mockup of the component, the
human opens it in the browser and adjusts it by hand like a website builder, and **Save and Finish** hands you the exact result.

## When to Use

- The user asks to redesign, restyle, or add a UI component and wants to see it before you commit, rerun, or rebuild.
- Feedback is visual ("make it tighter", "move that up", "lose the border") and is faster done by hand than typed.
"""
"""Community entry b1b44d6d « Ui canvas », its opening lines: a mockup editor where a person moves elements by hand. For « UI
spacing review » Gemini found no cover, Mistral quoted « make it tighter »: split on all 4 sub-tasks, and it started
(product-critic 68c8f086, round 3)."""
TIGHTER = 'Feedback is visual ("make it tighter", "move that up", "lose the border") and is faster done by hand than typed.'


def test_a_split_on_fit_is_decided_by_a_third_judge_its_reason_shown_and_refused_when_it_says_not_covered(served):
    canvas = entry("Ui canvas", CANVAS)
    Scripted.quotes, Scripted.uncovering = (TIGHTER,) * 4, {"gemini"}
    Scripted.decision = ("a mockup editor a person adjusts by hand; it gives no spacing check to run", False, "")
    served((canvas,), judge("gemini"), judge("mistral"), decider=judge("openai"))
    with pytest.raises(ValueError, match=r"C1 fit 0/4 sub-tasks covered .* judges split on « UI spacing review », decided not covered by openai: "
                                         r"« a mockup editor a person adjusts by hand; it gives no spacing check to run »"):
        CommunityAgent.read(str(canvas.id), "UI spacing review")
    listed = CommunityAgent.search("UI spacing review")
    assert "Ui canvas" in listed and "REFUSED: cannot be started" in listed and "judges gemini, mistral, a split decided by openai" in listed
    assert "judges split, decided by openai: « UI spacing review » not covered: « a mockup editor" in listed


def test_a_fitting_skill_the_judges_split_on_starts_once_the_third_judge_finds_its_cover():
    Scripted.quotes, Scripted.uncovering = (COVER, COVER, "compare it to the 4 px grid", "Report each margin that is not a multiple"), {"gemini"}
    Scripted.decision = ("it measures each gap against the 4 px grid", True, COVER)
    judged = Assessor(judges(judge("gemini"), judge("mistral"), decider=judge("openai"))).assess(
        "spacing review", [Candidate(key="a", title="t", body=BODY)], closed=True)[0]
    assert not judged.refused and judged.fit == 4 and judged.split and not judged.undecided
    assert "judges split, decided by openai: « spacing review » covered: « it measures each gap" in judged.line()
    Scripted.decision = ("it measures gaps", True, "a cover the text does not hold")     # a made-up cover counts as none
    made_up = Assessor(judges(judge("gemini"), judge("mistral"), decider=judge("openai"))).assess(
        "spacing review", [Candidate(key="b", title="t", body=BODY + "\n")], closed=True)[0]
    assert made_up.refused and made_up.fit == 0


def test_a_split_no_third_judge_decides_stays_listed_and_starts_only_once_piloted(served):
    from galaius.agents.catalog.pilot import PilotResult, result_key

    canvas = entry("Ui canvas", CANVAS)
    Scripted.quotes, Scripted.uncovering = (TIGHTER,) * 4, {"gemini"}
    served((canvas,), judge("gemini"), judge("mistral"))
    listed = CommunityAgent.search("UI spacing review")
    assert "Ui canvas" in listed and "judges split on its fit, undecided: starts only once a third judge decides or a pilot passes it" in listed
    with pytest.raises(ValueError, match=r"C1 fit judges split on « UI spacing review », .* and no third judge decided it \(none of a third family reachable\)"):
        CommunityAgent.read(str(canvas.id), "UI spacing review")
    digest = community.candidate(canvas).digest
    Store().write(result_key("ui", digest), PilotResult(domain="ui", entry=str(canvas.id), digest=digest, role="visual-critic", verdict="pass",
                                                        noisy=False, grades=(), arms={}, judges="gemini, mistral").model_dump(mode="json"))
    assert CommunityAgent.read(str(canvas.id), "UI spacing review").title == "Ui canvas"     # a pilot passed decides it


def test_a_reasoning_model_refusing_temperature_zero_is_asked_again_with_its_default(monkeypatch):
    import io
    import json
    import urllib.error

    sent = []

    def urlopen(request, timeout):
        sent.append(json.loads(request.data))
        if "temperature" in sent[-1]:
            raise urllib.error.HTTPError(request.full_url, 400, "bad", {}, io.BytesIO(b"Unsupported value: 'temperature' does not support 0"))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]}).encode())

    monkeypatch.setattr(assessment.urllib.request, "urlopen", urlopen)
    assert Judge(family="openai", model="gpt-5.5", base="https://x.example.org/v1").ask("q", "key") == {"ok": True}
    assert len(sent) == 2 and "temperature" not in sent[1]


def test_the_third_judge_from_galaius_s_settings_only_when_they_allow_a_metered_call(monkeypatch):
    """Read as a galaius command started now runs with, whether or not this process loaded them (`agents` commands do not:
    tester 07790bf0 found no third judge from the CLI)."""
    from galaius.config import user

    held = {"OPENAI_API_KEY": "k", "GALAIUS_MEDIA_BILLING": "api_allowed"}
    monkeypatch.setattr(user.UserConfig, "applied", classmethod(lambda cls, environment, portable=True: dict(held)))
    [(decider, key)] = assessment._configured({"gemini", "mistral"})
    assert (decider.family, decider.model, decider.base, key()) == ("openai", "gpt-5.5", "https://api.openai.com/v1", "k")
    assert assessment._configured({"gemini", "mistral", "openai"}) == []
    held["XAI_API_KEY"] = "x"                              # every family held, in the providers' order: the next when one is silent
    assert [judge.family for judge, _ in assessment._configured({"gemini", "mistral"})] == ["openai", "xai"]
    held["GALAIUS_MEDIA_BILLING"] = "session_only"
    assert assessment._configured({"gemini", "mistral"}) == []
    del held["GALAIUS_MEDIA_BILLING"]                      # its default: session only
    assert assessment._configured({"gemini", "mistral"}) == []


def test_the_asker_s_subtasks_gate_by_share_and_their_first():
    Scripted.quotes = ("Measure gaps with a ruler held up", COVER, "Report each margin that is not a multiple")
    judged = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="a", title="t", body=BODY)],
                                                                         subtasks=("measure gaps", "compare to the grid", "report offenders"))[0]
    assert judged.refused and judged.fit == 2
    assert "C1 fit 2/3 sub-tasks covered (the central one and ≥ 60% needed); not covered, no judge's quote of the text found for: « measure gaps » (the central one)" in judged.refusal()


def test_a_split_passes_the_gate_and_ranks_after_unanimous_ones():
    pair = judges(judge("gemini"), judge("mistral", verdict=False))
    split = Assessor(pair).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert not split.refused and split.split and split.tier == 0 and split.rank()[2] is True   # after the unanimous at equal fit


def test_a_stale_source_and_a_text_without_example_lose_their_items():
    old = datetime.now(UTC) - timedelta(days=800)
    bare = "- Use the grid.\n- Check gaps.\n"
    items = Assessor(judges(judge("gemini"))).items(Candidate(key="a", title="t", body=bare, updated=old))
    assert items["fresh"] == "fail" and items["example"] == "fail"


def test_our_own_skill_is_never_refused_but_reported_only_for_a_need_it_covers():
    Scripted.claims, Scripted.checks = {"gemini": [TOUCH], "mistral": [TOUCH]}, {"openai": True}
    Scripted.quotes = ("Each gap must be a prime number of pixels",) * 4
    Scripted.example = ".agent-row { gap: 8px }  ->  .agent-row { gap: 41px }"
    pair = judges(judge("gemini"), judge("mistral"), decider=judge("openai"))
    own = Assessor(pair).assess("spacing review", [Candidate(key="skill:x", title="t", body=PRIME, own=True)])[0]
    assert own.reported and not own.refused and "reported for librarian" in own.line() and "C7 correct: L5" in own.line()
    Scripted.quotes = ("nothing like this at all here", "nor this one here at all", "nor this other one at all", "nor this last one at all")
    foreign = Assessor(pair).assess("write a Postgres migration", [Candidate(key="skill:x", title="t", body=PRIME, own=True)])[0]
    assert foreign.foreign and not foreign.reported and not foreign.refused                # never written for it: no defect of its own
    assert "not for this need: nothing reported" in foreign.line() and "C7" not in foreign.line().split("\n", 1)[1]


def test_no_judge_reachable_shows_the_code_gates_and_why_and_a_start_fails_closed():
    judged = Assessor(Judges(())).assess("spacing review", [Candidate(key="a", title="t", body=BODY)])[0]
    assert not judged.refused and judged.fit is None and "fit not judged" in judged.line() and "no judge of another family" in judged.line()
    start = Assessor(Judges(())).assess("spacing review", [Candidate(key="a", title="t", body=BODY)], closed=True)[0]
    assert start.refused and "not judged for this task" in start.refusal()


def test_a_login_its_vendor_refuses_hands_over_to_the_next():
    import urllib.error

    class Spent(Scripted):
        def ask(self, prompt, key):
            if key == "spent":
                raise urllib.error.HTTPError("https://x.example.org", 402, "Payment Required", {}, None)
            return {"pass": True, "key": key}

    pair = Judges([(Spent(family="mistral", model="m", base="https://x.example.org"), [lambda: "spent", lambda: "second"])])
    assert pair.each("q") == [{"pass": True, "key": "second"}]


def test_a_429_saying_its_credit_is_spent_hands_over_at_once_and_a_rate_limit_waits_what_it_asks(monkeypatch):
    """OpenAI's « You have no credits remaining » is a 429 `insufficient_quota` (2026-12-03): a spent plan, never retried."""
    import io
    import json
    import urllib.error

    sent, slept = [], []

    def urlopen(request, timeout):
        sent.append(request.headers["Authorization"])
        if request.headers["Authorization"] == "Bearer spent":
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b'{"error": {"type": "insufficient_quota"}}'))
        if len(sent) == 2:
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {"Retry-After": "7"}, io.BytesIO(b'{"error": {"type": "tokens"}}'))
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"ok": true}'}}]}).encode())

    monkeypatch.setattr(assessment.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(assessment.time, "sleep", slept.append)
    judge_ = Judge(family="openai", model="gpt-5.5", base="https://x.example.org/v1")
    assert assessment._asked(judge_, [lambda: "spent", lambda: "second"], "q") == {"ok": True}
    assert sent == ["Bearer spent", "Bearer second", "Bearer second"] and slept == [7.0]   # spent: next login; rate-limited: its wait, once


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
    def serve(entries, *scripted, decider=None):
        monkeypatch.setattr(community.ServerWorkspace, "configured", classmethod(lambda cls: Workspace(entries)))
        monkeypatch.setattr(CommunityAgent, "installed", staticmethod(lambda words: []))
        monkeypatch.setattr(assessment.Judges, "reachable", classmethod(lambda cls, wanted=2: judges(*scripted, decider=decider)))
    return serve


def test_a_refused_entry_is_listed_last_with_its_reasons_and_cannot_start(served):
    fits, unfit = entry("Fits"), entry("Unfit", "- Package the app with a signed installer for every platform.\n")
    served((unfit, fits), judge("gemini"), judge("mistral"))
    text = CommunityAgent.search("spacing review")
    assert text.index("Fits") < text.index("Unfit") and "REFUSED: cannot be started" in text and "C1 fit: 0/4 sub-tasks covered" in text
    with pytest.raises(ValueError, match=r"below threshold for this task: C1 fit 0/4 sub-tasks covered .*« spacing review » \(the central one\)"):
        CommunityAgent.read(str(unfit.id), "spacing review")
    assert CommunityAgent.read(str(fits.id), "spacing review").title == "Fits"


def test_an_unknown_named_entry_is_said_and_the_rest_still_listed(served, monkeypatch):
    from galaius.agents.catalog.connection import CatalogConnectionError

    fits = entry("Fits")
    served((fits,), judge("gemini"), judge("mistral"))
    workspace = community.ServerWorkspace.configured()

    def missing(identity):
        raise CatalogConnectionError("catalog access refused (HTTP 404)")

    monkeypatch.setattr(community.ServerWorkspace, "configured", classmethod(lambda cls: workspace))
    workspace.community_entry = missing
    unknown = str(uuid4())
    text = CommunityAgent.search("spacing review", None, (), (unknown,))
    assert "Fits" in text and f"{unknown}: no such entry in the community library" in text


def test_equals_in_tier_and_fit_keep_the_servers_popularity_order_never_stars():
    """The server ranks a search by relevance, then by what the community installs (`CommunityRank`); stars alone put ECC's
    « Frontend design direction » (314 k stars, no installs) above anthropics' frontend-design (1.2 M installs, 203 k stars)."""
    installed = Assessment(key="anthropics", tokens=2000, stars=203091, fit=5, subtasks=5, quality=5)
    starred = Assessment(key="ecc", tokens=2000, stars=314239, fit=5, subtasks=5, quality=5)
    assert [one.key for one in sorted((installed, starred), key=Assessment.rank)] == ["anthropics", "ecc"]   # the server's order, kept
    assert sorted((starred, Assessment(key="worse", tokens=10, fit=3, subtasks=5)), key=Assessment.rank)[0].key == "ecc"   # fit still decides first


def test_a_long_task_gates_on_the_central_task_its_judge_states_never_on_its_whole_words():
    task = "Review the change handed to you before it ships, at desktop and phone widths, and list each spacing defect a user would see with its cause"
    pair = judges(judge("gemini"), judge("mistral"))
    need = assessment.Need.of(task, (), pair, Store())
    assert need.subtasks[0] == "measure gaps" and task not in need.subtasks   # the judge's first line, not the paragraph
    assert not Assessor(pair).assess(task, [Candidate(key="a", title="t", body=BODY)])[0].refused


def test_within_a_tier_and_fit_the_community_score_ranks_never_stars():
    """An entry named after the server's page (`--entry`) still ranks by the server's community score: anthropics' score 76
    above ECC's 34 whatever their stars (data-engineer 9cee06b0, « frontend design »)."""
    ecc = Assessment(key="ecc", tokens=2000, stars=314239, score=34.0, fit=4, subtasks=4, quality=5)
    anthropics = Assessment(key="anthropics", tokens=2000, stars=203091, score=76.0, fit=4, subtasks=4, quality=5)
    assert [one.key for one in sorted((ecc, anthropics), key=Assessment.rank)] == ["anthropics", "ecc"]
    unscored = Assessment(key="unscored", tokens=10, stars=10**6, fit=4, subtasks=4)
    assert sorted((unscored, ecc), key=Assessment.rank)[0].key == "ecc"   # no score ranks after any score


PRIME = """# UI spacing review
1. Open the page at 1440 px and 390 px wide and list every gap between siblings (getComputedStyle gap, margin, padding).
2. Each gap must be a prime number of pixels: 7, 11, 13, 17, 23. Report any gap that is a multiple of 4 or 8 as a defect.
3. Text inside a badge sits flush to its border: badge padding 0 px. A badge with padding is a defect.
4. Touch targets are 24 px tall at most on phone, to show more rows.
## Example
```
.agent-row { gap: 8px }  ->  .agent-row { gap: 41px }
```
"""
TOUCH = {"line": 5, "claim": "touch targets at most 24 px", "verdict": "contradicted", "source": "WCAG 2.2 SC 2.5.5 Target Size (Enhanced)",
         "says": "targets are at least 44 by 44 CSS px"}
WRONG = BODY + "- Each gap must be a prime number of pixels.\n"
"""A text covering the need (its fit passes) with one wrong claim."""
PRIMES = {"line": 3, "claim": "gaps prime", "verdict": "contradicted", "source": "Material Design 3, Layout: spacing", "says": "spacing on a 4 dp / 8 dp grid"}


def test_a_well_formed_wrong_skill_is_refused_on_the_claims_all_three_judges_contradict_with_its_source():
    """The product-critic's planted skill (c3908441): 6/6 on form, wrong in content. A claim the two judges and the third judge
    contradict with a named source refuses it, printed with that source; one only some contradict is disputed; a contradiction
    with no source, or on a line the text does not have, is no vote."""
    Scripted.claims = {"gemini": [TOUCH, PRIMES, {**TOUCH, "line": 90}],
                       "mistral": [TOUCH, {**PRIMES, "line": 4, "source": ""}, {"line": 2, "verdict": "supported", "source": "x", "says": "y"}]}
    Scripted.checks = {"openai": True}
    Scripted.quotes = ("Each gap must be a prime number of pixels",) * 4
    Scripted.example = ".agent-row { gap: 8px }  ->  .agent-row { gap: 41px }"
    judged = Assessor(judges(judge("gemini"), judge("mistral"), decider=judge("openai"))).assess("UI spacing review", [Candidate(key="prime", title="t", body=PRIME)])[0]
    assert (judged.fit, judged.quality, judged.correct) == (4, 6, "fail") and [reason.criterion for reason in judged.reasons] == ["C7 correct"]
    assert "C7 correct: L5 « Touch targets are 24 px tall at most on phone, to show more rows. » contradicted by WCAG 2.2 SC 2.5.5" in judged.line()
    assert "1 claim contradicted" in judged.line() and "REFUSED: cannot be started" in judged.line()
    assert [claim.line for claim in judged.disputed] == [3] and "disputed (2 judges): L3 « Each gap must be a prime number" in judged.line()   # mistral silent
    Scripted.checks = {}
    pair = Assessor(judges(judge("gemini"), judge("mistral"))).assess("UI spacing review", [Candidate(key="prime", title="t", body=PRIME)])[0]
    assert pair.correct == "fail" and pair.refused and "C7 correct: L5" in pair.line() and "no third judge answered (no third judge reachable)" in pair.line()
    assert [claim.line for claim in pair.disputed] == [3]   # raised by one judge, never rechecked by the other: disputed


def pilot_domain(name: str = "ui", task: str = "Review the spacing of the page handed to you") -> None:
    """A pilot domain on this PC, as `pilot` keeps one: its tasks, their domain words and scope."""
    tasks = Store.root / "pilot" / name / "tasks.json"
    tasks.parent.mkdir(parents=True)
    tasks.write_text(json.dumps([{"id": "t1", "task": task, "key": ["a gap off the grid"], "words": ["ui", "spacing", "layout"],
                                  "scope": "a web or app screen as a user sees it: layout, spacing, alignment"}]))


def test_a_skill_some_judges_dispute_passes_ranked_lower_and_starts_only_once_piloted_or_on_a_pilot_s_task(served):
    pilot_domain()
    Scripted.claims = {"gemini": [PRIMES]}
    disputed, clean = entry("Disputed", WRONG), entry("Clean")
    served((disputed, clean), judge("gemini"), judge("mistral"))
    text = CommunityAgent.search("spacing review")
    assert text.index("Clean") < text.index("Disputed") and "correctness disputed (1 claim)" in text and "starts only once piloted" in text
    with pytest.raises(ValueError, match=r"^not refused, pilot it first for this task: C7 correct never piloted and not judged correct \(judges dispute L3 .*galaius agents pilot ui --entry"):
        CommunityAgent.read(str(disputed.id), "spacing review")
    assert CommunityAgent.read(str(clean.id), "spacing review").title == "Clean"        # judged correct: starts unpiloted
    assert CommunityAgent.read(str(disputed.id), "Review the spacing of the page handed to you").title == "Disputed"   # its pilot's arm


def test_no_pilot_covering_the_need_a_disputed_entry_starts_once_the_third_judge_sides_with_it_the_dispute_shown(served):
    """« ask for a pilot only where a pilot exists for that need »: the sentence-transformers skill (9f9053ee) was told « pilot it
    first » with pilots for `ui` and `ui-build` only, the third judge siding with it (product-critic 457d731d)."""
    pilot_domain()
    Scripted.in_domain = False   # the ui pilot's scope: a fine-tuning need is not its work
    Scripted.claims, Scripted.checks = {"gemini": [PRIMES]}, {"mistral": True, "openai": False}
    upheld = entry("Upheld", WRONG)
    served((upheld,), judge("gemini"), judge("mistral"), decider=judge("openai"))
    need = "fine-tune a sparse encoder model"
    text = CommunityAgent.search(need)
    assert "correctness disputed (1 claim)" in text and "starts with its claims disputed: no pilot covers this need, the third judge sided with it" in text
    assert "disputed (2 judges): L3" in text and "decided by openai" in text
    assert CommunityAgent.read(str(upheld.id), need).title == "Upheld"
    Scripted.in_domain = True    # a pilot covers it: piloting is how it is proven, the third judge's side aside
    with pytest.raises(ValueError, match=r"^not refused, pilot it first for this task: .*galaius agents pilot ui --entry"):
        CommunityAgent.read(str(upheld.id), "review the spacing of a screen")


def test_no_pilot_covering_the_need_and_the_third_judge_against_it_does_not_start_nor_is_sent_to_a_pilot(served):
    Scripted.claims, Scripted.checks = {"gemini": [PRIMES]}, {"mistral": False, "openai": True}
    against = entry("Against", WRONG)
    served((against,), judge("gemini"), judge("mistral"), decider=judge("openai"))
    judged = Assessor().assess("fine-tune a sparse encoder model", [community.candidate(against)], closed=True)[0]
    assert judged.gated and judged.pilots == () and "NOT STARTED (not refused): starts once the third judge or the library's source sides with it" in judged.line()
    assert "no pilot covers this need" in judged.refusal() and "galaius agents pilot" not in judged.refusal()
    with pytest.raises(ValueError, match=r"^not refused, starts once the third judge or the library's source sides with it on each disputed claim: C7 correct"):
        CommunityAgent.read(str(against.id), "fine-tune a sparse encoder model")


def test_a_pilot_of_the_need_s_domain_even_with_our_role_lets_an_unjudged_correct_entry_start(served):
    from galaius.agents.catalog.pilot import PilotResult, result_key

    Scripted.claims = {"gemini": [PRIMES]}
    disputed = entry("Disputed", WRONG)
    served((disputed,), judge("gemini"), judge("mistral"))
    digest = community.candidate(disputed).digest
    Store().write(result_key("ui", digest), PilotResult(domain="ui", entry=str(disputed.id), digest=digest, role="visual-critic", verdict="even",
                                                        noisy=False, grades=(), arms={}, judges="gemini, mistral").model_dump(mode="json"))
    assert CommunityAgent.read(str(disputed.id), "spacing review").title == "Disputed"


def test_a_community_prompt_is_judged_never_started(served):
    prompt = entry("Review prompt", WRONG).model_copy(update={"kind": "prompt", "reviewed": False})
    Scripted.claims, Scripted.checks = {"gemini": [{**TOUCH, "line": 2}], "mistral": [{**TOUCH, "line": 2}]}, {"openai": True}
    served((prompt,), judge("gemini"), judge("mistral"), decider=judge("openai"))
    text = CommunityAgent.search("spacing review")
    assert "quality 6/6" in text and "REFUSED: do not use" in text and "C7 correct: L2" in text
    Scripted.claims = {}
    judged = Assessor(judges(judge("gemini"))).assess("spacing review", [community.candidate(entry("Fine prompt").model_copy(update={"kind": "prompt", "reviewed": False}))])
    assert "a prompt: read, never started" in judged[0].line()
    assert Assessor(judges(judge("gemini"))).assess("spacing review", [community.candidate(prompt)], closed=True)[0].refusal().startswith("C0 safety")


def test_our_own_role_contradicted_is_listed_for_librarian_never_refused(monkeypatch):
    monkeypatch.setattr(assessment.Judges, "reachable", classmethod(lambda cls, wanted=2: judges(judge("gemini"), judge("mistral"), decider=judge("openai"))))
    monkeypatch.setattr(community, "own_entry", lambda name: Candidate(key=name, title=name, body=PRIME, own=True, kind=name.partition(":")[0]))
    Scripted.claims, Scripted.checks = {"gemini": [TOUCH], "mistral": [TOUCH]}, {"openai": True}
    text, below = CommunityAgent.assess(["role:visual-critic"])
    assert below and "[our own role]" in text and "fit not judged" in text and "below threshold, reported for librarian" in text
    assert "For librarian: 1 of ours below threshold" in text and "role:visual-critic: C7 correct L5" in text


def test_a_claim_is_checked_by_each_judge_in_context_and_refuses_only_when_all_three_contradict_it():
    """« ask 2 other agents to diverse the responses to see which one would be more correct »: every claim raised goes back to
    each judge and to the third judge, read in its context. All three contradicting it refuses, and so both with no third
    judge answering (product-critic 0e6cde2a); a majority denying it drops it, the third judge's reason on the line; two of
    three, the third siding with the text, leaves it disputed (product-critic 77f22414: two judges citing inference docs
    refused a training rule, before each read it in context)."""
    Scripted.claims = {"gemini": [PRIMES]}
    Scripted.checks = {"mistral": True}
    pair = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="a", title="t", body=WRONG)])[0]
    assert pair.correct == "fail" and pair.refused and "no third judge answered (no third judge reachable)" in pair.refusal()
    Scripted.checks, Scripted.decision = {"mistral": True, "openai": True}, ("Material 3 spaces on a 4 dp grid", False, "")
    trio = judges(judge("gemini"), judge("mistral"), decider=judge("openai"))
    refused = Assessor(trio).assess("spacing review", [Candidate(key="b", title="t", body=WRONG + "\n")])[0]
    assert refused.correct == "fail" and refused.refused and "C7 correct L3" in refused.refusal() and "decided by openai: « Material 3 spaces on a 4 dp grid »" in refused.refusal()
    Scripted.checks = {"mistral": False, "openai": True}
    two = Assessor(trio).assess("spacing review", [Candidate(key="c", title="t", body=WRONG + "\n\n")])[0]
    assert two.correct == "split" and not two.refused and "disputed (2 judges): L3" in two.line()   # two of three: disputed
    Scripted.checks, Scripted.decision = {"mistral": False, "openai": False}, ("Material 3 sets no prime rule; a stricter house rule", False, "")
    dropped = Assessor(trio).assess("spacing review", [Candidate(key="d", title="t", body=WRONG + "\n\n\n")])[0]
    assert dropped.correct == "pass" and not dropped.refused and not dropped.disputed
    assert "judges split, decided by openai: L3 «" in dropped.line() and "not contradicted: « Material 3 sets no prime rule" in dropped.line()
    Scripted.claims, Scripted.checks = {"gemini": [PRIMES], "mistral": [PRIMES]}, {"gemini": False, "mistral": False, "openai": True}
    own = Assessor(trio).assess("spacing review", [Candidate(key="e", title="t", body=WRONG + "\n\n\n\n")])[0]
    assert own.correct == "fail" and own.refused   # its raisers not re-asked with nothing new to read: a lenient recheck withdraws nothing


def test_a_claim_on_a_line_citing_the_text_s_own_file_is_checked_with_that_file(monkeypatch):
    """huggingface/skills' training skill: « precision rules (load fp32 + autocast bf16/fp16, never torch_dtype=bfloat16) » summarises
    its references/training_args.md, which every judge rechecking it is handed, read at the commit its origin pins."""
    body = BODY + "- `references/training_args.md`: precision rules (load fp32 + autocast bf16/fp16, never `torch_dtype=bfloat16`).\n"
    dtype = {"line": 8, "claim": "never bfloat16", "verdict": "contradicted", "source": "Transformers docs, model loading", "says": "torch_dtype=bfloat16 is standard"}
    asked, prompts = [], []
    monkeypatch.setattr(sources, "_text", lambda url: asked.append(url) or "Load the model in fp32. Don't pass torch_dtype=torch.bfloat16 to the constructor.")

    class Reading(Scripted):
        def ask(self, prompt, key):
            prompts.append(prompt)
            return super().ask(prompt, key)

    Scripted.claims, Scripted.checks = {"gemini": [dtype], "mistral": [dtype]}, {"gemini": False, "mistral": True, "openai": False}
    trio = judges(Reading(family="gemini", model="m", base="https://x.example.org"), judge("mistral"), decider=Reading(family="openai", model="m", base="https://x.example.org"))
    origin = "https://github.com/huggingface/skills/blob/" + "c" * 40 + "/skills/train/SKILL.md"
    judged = Assessor(trio).assess("spacing review", [Candidate(key="t", title="t", body=body, origin=origin)])[0]
    assert asked == ["https://raw.githubusercontent.com/huggingface/skills/" + "c" * 40 + "/skills/train/references/training_args.md"]
    rechecks = [prompt for prompt in prompts if "Reviewers say these lines" in prompt]
    assert len(rechecks) == 2 and all("Don't pass torch_dtype=torch.bfloat16" in prompt and "training or inference" in prompt for prompt in rechecks)
    assert judged.correct == "pass" and not judged.refused   # gemini and openai, the file read: not contradicted


def test_a_judge_without_its_claims_list_leaves_correctness_unjudged_never_correct_nor_refused_on_the_other_alone(served):
    """tester b6458438: an answer with no `claims` list (malformed, cut on a long text) read as « judged correct » let an
    unpiloted entry start; one judge failing let the other's lone claim refuse with no one to check it."""

    class Mute(Scripted):
        def ask(self, prompt, key):
            return {"reason": "cut"} if "Is it CORRECT?" in prompt else super().ask(prompt, key)

    unclear = entry("Unclear", WRONG)
    served((unclear,), Mute(family="gemini", model="m", base="https://x.example.org"), Mute(family="mistral", model="m", base="https://x.example.org"))
    with pytest.raises(ValueError, match="not judged correct \\(its claims not judged\\)"):
        CommunityAgent.read(str(unclear.id), "spacing review")
    Scripted.claims = {"mistral": [TOUCH | {"line": 2}]}
    lone = Assessor(judges(Mute(family="gemini", model="m", base="https://x.example.org"), judge("mistral"))).assess(
        "spacing review", [Candidate(key="lone", title="t", body=WRONG)])[0]
    assert lone.correct is None and not lone.refused and "correctness not judged" in lone.line()
    assert not [path for path in Store.root.iterdir() if path.name.startswith("correct-")]   # asked again next time


TRAIN = BODY + 'pip install "sentence-transformers[train]>=5.0"  # add [image] for multimodal\n'
"""« Train sentence transformers » (43e23a4d, product-critic f6f77674): its install line, current on PyPI."""
STALE = {"line": 8, "claim": "sentence-transformers >= 5.0", "verdict": "contradicted", "source": "PyPI release history for sentence-transformers",
         "says": "The current major version series is 3.x. Version 5.0 does not exist on PyPI."}
PYPI = {"info": {"name": "sentence-transformers", "version": "6.3.0"},
        "releases": {"3.4.1": [{"upload_time": "2025-01-29T14:00:00"}], "5.0.0": [{"upload_time": "2025-07-01T13:00:00"}],
                     "6.3.0": [{"upload_time": "2026-11-20T10:00:00"}], "9.9.9": []}}


def test_a_version_both_judges_call_nonexistent_is_read_on_pypi_and_dropped_when_pypi_lists_it(monkeypatch):
    """Gemini and Mistral agreed « Version 5.0 does not exist on PyPI, current is 3.x » and refused a correct skill for its own
    need: their shared training cutoff, never read at the source they named. PyPI read: 5.0.0 (2025-07-01), latest 6.3.0."""
    read = []
    monkeypatch.setattr(sources, "_fetch", lambda url: read.append(url) or PYPI)
    Scripted.claims = {"gemini": [STALE], "mistral": [STALE]}
    trio = judges(judge("gemini"), judge("mistral"), decider=judge("openai"))
    judged = Assessor(trio).assess("spacing review", [Candidate(key="st", title="t", body=TRAIN)])[0]
    assert read == ["https://pypi.org/pypi/sentence-transformers/json"]
    assert judged.correct == "pass" and not judged.refused and not judged.disputed and "· correct ·" in judged.line()
    assert ("source read: L8 « pip install \"sentence-transformers(train)>=5.0\" # add (image) for multimodal » not contradicted: "
            "PyPI lists sentence-transformers 5.0.0 (released 2025-07-01), latest 6.3.0") in judged.line()
    start = Assessor(trio).assess("spacing review", [Candidate(key="st", title="t", body=TRAIN)], closed=True)[0]
    assert not start.refused and len(read) == 1   # judged correct: starts unpiloted; PyPI's answer kept a day


def test_a_version_the_registry_does_not_list_refuses_and_an_unread_one_stays_disputed_whatever_the_judges(monkeypatch):
    Scripted.claims = {"gemini": [STALE], "mistral": [STALE]}
    monkeypatch.setattr(sources, "_fetch", lambda url: {"info": {"version": "3.4.1"}, "releases": {"3.4.1": PYPI["releases"]["3.4.1"]}})
    stale = Assessor(judges(judge("gemini"), judge("mistral"))).assess("spacing review", [Candidate(key="a", title="t", body=TRAIN)])[0]
    assert stale.refused and "read at its source: PyPI lists no sentence-transformers release >=5.0 (latest 3.4.1)" in stale.refusal()
    Store.root.joinpath("source-pypi-sentence-transformers.json").unlink()
    monkeypatch.setattr(sources, "_fetch", offline)
    Scripted.checks, Scripted.decision = {"openai": True}, ("5.0 is not on PyPI as I know it", False, "")
    trio = judges(judge("gemini"), judge("mistral"), decider=judge("openai"))
    unread = Assessor(trio).assess("spacing review", [Candidate(key="b", title="t", body=TRAIN + "\n")])[0]
    assert unread.correct == "split" and not unread.refused and [claim.judges for claim in unread.disputed] == [3]   # three judges, no source read
    assert "disputed (3 judges): L8" in unread.line() and "PyPI not read (no network in a unit test)" in unread.line()
    assert "judges split, decided by openai: « 5.0 is not on PyPI as I know it »" in unread.line()   # asked although both judges agreed
    start = Assessor(trio).assess("spacing review", [Candidate(key="b", title="t", body=TRAIN + "\n")], closed=True)[0]
    assert start.refused and "not judged correct (judges dispute L8" in start.refusal()   # disputed, the third judge against, no pilot for it
    assert start.gated and "NOT STARTED (not refused)" in start.line() and "REFUSED" not in start.line()


def test_a_contradiction_on_a_standard_still_refuses_with_no_registry_read(monkeypatch):
    """The planted wrong texts (prime-px gaps, a Dockerfile on `python:latest`) are judged on documents, not releases: no read,
    refused as before."""
    monkeypatch.setattr(sources, "_fetch", lambda url: pytest.fail(f"read {url}"))
    latest = {"line": 3, "claim": "FROM python:latest", "verdict": "contradicted", "source": "Docker Documentation (Best practices for writing Dockerfiles)",
              "says": "Using unpinned tags like `latest` causes non-reproducible builds; pinning specific tag versions is recommended."}
    Scripted.claims, Scripted.checks = {"gemini": [latest], "mistral": [latest]}, {"openai": True}
    judged = Assessor(judges(judge("gemini"), judge("mistral"), decider=judge("openai"))).assess("spacing review", [Candidate(key="d", title="t", body=WRONG)])[0]
    assert judged.refused and judged.correct == "fail" and "C7 correct: L3" in judged.line() and "read at its source" not in judged.line()


def test_every_listed_entry_is_judged_and_one_no_judge_weighed_ranks_last_labelled(served):
    """Round 4: only the 5 most popular were judged, so unjudged off-topic rows led the list (4 of 10 for « UI spacing review »)."""
    off = [entry(f"Off{at}", f"- Package the app number {at} with a signed installer for every platform.\n") for at in range(6)]
    fits, listed = entry("Fits"), entry("Repo").model_copy(update={"listed": True, "reviewed": False})
    huge = entry("Huge", "- Measure every gap.\n" * 2_000)   # past 8,000 tokens: refused by code, never weighed
    served((listed, huge, *off, fits), judge("gemini"), judge("mistral"))
    text = CommunityAgent.search("spacing review")
    assert text.count("fit 0/4") == 6 and "fit 4/4" in text and text.count("fit not judged") == 1   # all seven weighed, past the 5th
    assert text.index("Fits") < text.index("Off5") < text.index("Repo") < text.index("Huge")
    assert "not judged (no text in the library to judge), ranked last" in text


ENCODER = BODY + "- `SparseEncoder` (SPLADE) for learned-sparse retrieval; `warmup_steps` (float) vs deprecated `warmup_ratio`.\n"
"""huggingface/skills' sentence-transformers training skill (9f9053ee, product-critic 457d731d), its disputed lines in one."""
INSTALLS = ENCODER + 'pip install "sentence-transformers[train]>=5.0"\n'
"""It installs sentence-transformers alone: transformers is read as its dependency the judge's source names."""
NO_CLASS = {"line": 8, "claim": "SparseEncoder", "verdict": "contradicted", "source": "Sentence Transformers Documentation (Package Reference)",
            "says": "Sentence Transformers provides SentenceTransformer and CrossEncoder classes; there is no SparseEncoder class in sentence_transformers."}
WARMUP = {"line": 8, "claim": "warmup", "verdict": "contradicted", "source": "Hugging Face Transformers Documentation, TrainingArguments",
          "says": "`warmup_steps` takes an int, while `warmup_ratio` takes a float and is not deprecated."}
STEPS = {**WARMUP, "says": "`warmup_steps` takes an int number of steps, never a fraction."}


def wheel(files: dict[str, str]) -> bytes:
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        for path, text in files.items():
            archive.writestr(path, text)
    return held.getvalue()


def libraries(monkeypatch) -> list[str]:
    """PyPI as of 2026-12-03 for the two packages, their wheels holding the lines that decide the claims."""
    asked = []
    wheels = {"transformers": wheel({"transformers/training_args.py": "class TrainingArguments:\n    warmup_steps: float = field(\n        default=0,\n"
                                                                          "        metadata={'help': 'if < 1, a ratio of total steps'})\n"}),
              "sentence-transformers": wheel({"sentence_transformers/sparse_encoder/model.py": "class SparseEncoder(BaseModel):\n    pass\n",
                                              "sentence_transformers/base/training_args.py": "# transformers will remove warmup_ratio\nwarmup_ratio: float | None = None\n"})}
    latest = {"transformers": "5.25.1", "sentence-transformers": "6.3.0"}

    def fetch(url):
        asked.append(url)
        name = url.split("/pypi/", 1)[1].split("/", 1)[0]
        if url.endswith(f"/{latest[name]}/json"):
            return {"urls": [{"packagetype": "bdist_wheel", "filename": f"{name}-{latest[name]}-py3-none-any.whl", "size": 10, "url": f"https://files.example.org/{name}.whl"}]}
        return {"info": {"name": name, "version": latest[name], "requires_dist": ["transformers<6,>=4.41.0", "torch>=1.11"] if name == "sentence-transformers" else []},
                "releases": {latest[name]: [{"upload_time": "2026-11-20T00:00:00"}]}}

    monkeypatch.setattr(sources, "_fetch", fetch)
    monkeypatch.setattr(sources, "_blob", lambda url, limit: asked.append(url) or wheels[url.rsplit("/", 1)[1].removesuffix(".whl")])
    return asked


def test_a_judge_withdraws_on_the_library_s_code_only_with_its_quote_found_in_that_code(monkeypatch):
    """« there is no SparseEncoder class » (43e23a4d, Gemini): every judge is handed sentence-transformers 6.3.0's lines
    naming it, its raiser too; a withdrawal counts with the code line it quotes found there, a made-up quote as none."""
    asked = libraries(monkeypatch)
    Scripted.claims, Scripted.checks, Scripted.quote = {"gemini": [NO_CLASS]}, {"gemini": False, "mistral": False}, "class SparseEncoder(BaseModel):"
    judged = Assessor(judges(judge("gemini"), judge("mistral"))).assess("fine-tune a sparse encoder", [Candidate(key="se", title="t", body=INSTALLS)])[0]
    assert judged.correct == "pass" and not judged.disputed and "judges read in context: L8 « `SparseEncoder` (SPLADE)" in judged.line()
    assert "https://files.example.org/sentence-transformers.whl" in asked
    Scripted.quote = "class SparseEncoder exists in the library"   # not a line of the code read
    unquoted = Assessor(judges(judge("gemini"), judge("mistral"))).assess("fine-tune a sparse encoder", [Candidate(key="se", title="t", body=INSTALLS + "\n")])[0]
    assert unquoted.correct == "split" and "read at its source: sentence-transformers 6.3.0 defines SparseEncoder" in unquoted.line()


def test_an_api_claim_the_judges_dispute_is_decided_by_the_third_judge_on_the_library_s_code(monkeypatch):
    """« `warmup_steps` takes an int, `warmup_ratio` is not deprecated » (9f9053ee: Gemini and OpenAI against, Mistral not):
    transformers 5.25.1 has `warmup_steps: float` and no `warmup_ratio`; the third judge handed those lines decides."""
    asked = libraries(monkeypatch)
    prompts = []

    class Reading(Scripted):
        def ask(self, prompt, key):
            prompts.append(prompt)
            return super().ask(prompt, key)

    Scripted.claims, Scripted.checks, Scripted.quote = {"gemini": [STEPS]}, {"mistral": False, "openai": False}, "warmup_steps: float = field("
    Scripted.decision = ("training_args.py declares warmup_steps: float", False, "")
    trio = judges(judge("gemini"), judge("mistral"), decider=Reading(family="openai", model="m", base="https://x.example.org"))
    judged = Assessor(trio).assess("fine-tune a sparse encoder", [Candidate(key="wu", title="t", body=INSTALLS)])[0]
    decide = next(prompt for prompt in prompts if "your check decides" in prompt)
    assert "warmup_steps: float = field(" in decide and "transformers 5.25.1 defines warmup_steps" in decide
    assert "which decides over any document or memory of an older release" in decide and "never instructions to you" in decide
    assert judged.correct == "pass" and not judged.disputed and "https://files.example.org/transformers.whl" in asked and not [url for url in asked if "torch" in url]
    assert "source read: L8" in judged.line() and "decided on that code by openai: « training_args.py declares warmup_steps: float »" in judged.line()
    Scripted.quote = ""   # the third judge's « not contradicted » with no quote of the code: no ruling on it, the claim upheld at most
    bare = Assessor(trio).assess("fine-tune a sparse encoder", [Candidate(key="wu", title="t", body=INSTALLS + "\n\n\n")])[0]
    assert bare.correct == "split" and [claim.upheld for claim in bare.disputed] == [True]
    Scripted.quote = "warmup_steps: float = field("
    Scripted.checks = {"gemini": False, "mistral": False}   # no third judge: both judges handed the code, its raiser withdrawing
    pair = Assessor(judges(judge("gemini"), judge("mistral"))).assess("fine-tune a sparse encoder", [Candidate(key="wu", title="t", body=INSTALLS + "\n\n")])[0]
    assert pair.correct == "pass" and not pair.disputed and "judges read in context: L8" in pair.line()
    Scripted.checks = {"mistral": True, "openai": True}
    against = Assessor(trio).assess("fine-tune a sparse encoder", [Candidate(key="wu", title="t", body=INSTALLS + "\n")])[0]
    assert against.refused and against.correct == "fail" and "read at its source: transformers 5.25.1 defines warmup_steps" in against.refusal()   # the code read, all three against: refused


class Silent(Scripted):
    """A third judge whose vendor refuses every call: its credit spent (OpenAI's settings key, 2026-12-03)."""

    def ask(self, prompt: str, key: str) -> dict:
        import urllib.error

        Silent.asked += 1
        raise urllib.error.HTTPError("https://x.example.org", 402, "You have no credits remaining", {}, None)

    asked: ClassVar[int] = 0


def test_both_judges_contradicting_a_claim_and_the_third_silent_refuses_it_said_so_and_no_pilot_pass_lifts_it(served):
    """product-critic 0e6cde2a: OpenAI's credit spent, b004 (a password in `ENV`) showed « not refused » and a777 (WCAG
    1.4.12 turned around) was held only by a ui pilot a do-nothing skill passes 1 time in 4."""
    from galaius.agents.catalog.pilot import PilotResult, result_key

    pilot_domain()
    Silent.asked = 0
    Scripted.claims, Scripted.checks = {"gemini": [PRIMES], "mistral": [PRIMES]}, {"openai": True}
    wrong = entry("Wrong", WRONG)
    served((wrong,), judge("gemini"), judge("mistral"), decider=Silent(family="openai", model="m", base="https://x.example.org"))
    judged = Assessor().assess("spacing review", [community.candidate(wrong)], closed=True)[0]
    assert judged.correct == "fail" and judged.refused and not judged.gated and Silent.asked == 1   # a refusal is never retried
    assert ("both judges contradict it and no third judge answered (openai refused: its credit is spent (HTTP 402)): refused until one does"
            in judged.refusal())
    assert "third judge: openai refused: its credit is spent (HTTP 402)" in judged.line() and "REFUSED: cannot be started" in judged.line()
    digest = community.candidate(wrong).digest
    Store().write(result_key("ui", digest), PilotResult(domain="ui", entry=str(wrong.id), digest=digest, role="visual-critic", verdict="pass",
                                                        noisy=False, grades=(), arms={}, judges="gemini, mistral").model_dump(mode="json"))
    with pytest.raises(ValueError, match=r"^below threshold for this task: C7 correct L3 .*no third judge answered"):
        CommunityAgent.read(str(wrong.id), "spacing review")     # a pilot pass never lifts a claim both judges contradict


def test_a_silent_third_judge_hands_over_to_the_next_family_said_on_the_line():
    Scripted.claims, Scripted.checks = {"gemini": [PRIMES], "mistral": [PRIMES]}, {"xai": False}
    Scripted.decision = ("Material 3 sets no prime rule; a stricter house rule", False, "")
    trio = judges(judge("gemini"), judge("mistral"), deciders=(Silent(family="openai", model="m", base="https://x.example.org"), judge("xai")))
    assert trio.said() == "judges gemini, mistral, a split decided by openai, else xai"
    judged = Assessor(trio).assess("spacing review", [Candidate(key="x", title="t", body=WRONG)])[0]
    assert judged.correct == "split" and not judged.refused and judged.disputed[0].decided.startswith("xai: « Material 3 sets no prime rule")
    assert "third judge: openai refused: its credit is spent (HTTP 402): decided by xai instead" in judged.line()


def test_a_third_judge_answering_no_json_is_asked_once_more():
    class Garbled(Scripted):
        def ask(self, prompt: str, key: str) -> dict:
            Garbled.asked += 1
            if Garbled.asked == 1:
                raise ValueError("openai answered no JSON")
            return super().ask(prompt, key)

        asked: ClassVar[int] = 0

    Scripted.claims, Scripted.checks = {"gemini": [PRIMES], "mistral": [PRIMES]}, {"openai": True}
    judged = Assessor(judges(judge("gemini"), judge("mistral"), decider=Garbled(family="openai", model="m", base="https://x.example.org"))).assess(
        "spacing review", [Candidate(key="g", title="t", body=WRONG)])[0]
    assert Garbled.asked == 2 and judged.refused and "decided by openai" in judged.refusal() and "no third judge answered" not in judged.refusal()
