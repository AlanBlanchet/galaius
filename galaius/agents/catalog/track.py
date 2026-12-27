"""An entry's track record here (C6 of the cheap pass, `assessment`): how often the first critic round on the work of runs
started from it passed, against the same role's other runs over the same window, so that the measure is the entry's and
not the difficulty of the tasks it was given.

Read on this PC from its own records: the critic-rounds ledger (`galaius.agents.turns.critic_rounds`: which critic run
judged which maker run; it keeps `CriticCap.kept_days`, so the window is that, not more) and each critic run's report,
whose first verdict word (`verdict_of`) is its verdict. A verdict is kept once its run ended
(`Store`): a report never changes after.

- fewer than `MIN_RUNS` judged runs of the entry: « unproven », no effect;
- the Wilson 90 % interval of its PASS rate wholly below the base rate: « demoted », refused with the numbers;
- wholly above: « proven », ranked first."""

import math
import re
from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel

MIN_RUNS = 5
Z90 = 1.6449
#: Where a critic states a verdict in words a sentence also uses: opening a line, or after « Verdict: », never after « no verdict ».
_STATED = r"(?:^{before}|(?<!(?i:no ))\b(?i:verdict)\W*)"
#: The verdict words of a critic's report, the one list every reader takes (the critic-rounds cap, an entry's track record, whoever asks
#: `verdict_of`). « The owner's GO » in a sentence is none, nor is « OK » alone, or before a list's row.
VERDICT = re.compile(r"\b(?P<word>PASS(?:ES|ED)?|ACCEPTED|RÉUSSITE|FAIL(?:S|ED|ING)?|REJECTED|ÉCHEC|PARTIAL|BLOCKED|NO-GO)\b"
                     r"|\b(?P<conditions>GO[^\w\n]+WITH)\b"
                     r"|" + _STATED.format(before=r"[^\w\n]*") + r"(?:(?P<stated_conditions>(?i:go[^\w\n]+with))\b|(?P<not_ok>(?i:not (?:yet )?ok))\b"
                     r"|(?P<hold>HOLD\b|(?i:hold)(?=[*_ \t]*(?:[:.,;—–]|$)))|(?P<bare>GO\b|NO(?=\W*[.,:;])))"
                     r"|" + _STATED.format(before=r"[*_#> \t]*") + r"(?P<ok>OK(?=[*_ \t]*:| to (?:queue|ship|merge)\b))"
                     r"|(?<!(?i:no ))\b(?i:verdict)\W*(?P<verdict_ok>OK)\b", re.MULTILINE)
#: How a verdict said in several ways is named.
_NAMED = {"conditions": "GO WITH", "stated_conditions": "GO WITH", "not_ok": "NOT OK", "hold": "HOLD", "ok": "OK", "verdict_ok": "OK"}
#: The verdicts that let the work in as it stands, and those that refuse it. Neither: « PARTIAL », « GO », « GO WITH … » and « OK », which also open
#: a condition or a row (« OK to queue once row 3 is fixed »): the round is taken, nothing is passed by it.
PASSING = frozenset({"PASS", "PASSES", "PASSED", "ACCEPTED"})
FAILING = frozenset({"FAIL", "FAILS", "FAILED", "FAILING", "REJECTED", "ÉCHEC", "NO-GO", "NO", "NOT OK", "HOLD"})


def verdict_of(report: str | None) -> str | None:
    """The first verdict word of a critic's `report`; None when it holds none. After an « OK », the first later one that is no pass:
    « OK: rows 1 and 2 », then « FAIL: row 3 »."""
    said = (_NAMED.get(found.lastgroup or "", found[found.lastgroup or 0]) for found in VERDICT.finditer(report or ""))
    first = next(said, None)
    return first if first != "OK" else next((word for word in said if word != "OK" and word not in PASSING), first)


def wilson(passed: int, judged: int, z: float = Z90) -> tuple[float, float]:
    """The Wilson score interval of `passed` / `judged` (0, 1 for none judged)."""
    if judged == 0:
        return 0.0, 1.0
    share = passed / judged
    centre = share + z * z / (2 * judged)
    spread = z * math.sqrt(share * (1 - share) / judged + z * z / (4 * judged * judged))
    scale = 1 + z * z / judged
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


class Judged(BaseModel):
    """One maker run's first round by one critic role: who made it, from which entry, and whether it passed."""

    maker: str
    role: str
    """The maker's role (a community run plays its caller's)."""
    entry: str | None
    critic: str
    passed: bool


class Track(BaseModel):
    """An entry's first-round PASS rate here against its role's base over the same window."""

    state: Literal["unproven", "proven", "demoted"]
    runs: int
    passed: int
    role: str | None = None
    base_runs: int = 0
    base_passed: int = 0
    days: float

    @property
    def rate(self) -> float | None:
        return self.passed / self.runs if self.runs else None

    @property
    def base(self) -> float | None:
        return self.base_passed / self.base_runs if self.base_runs else None

    def said(self) -> str:
        """`track 7 runs 86 % vs 71 % base (backend-engineer, 14 days)`, or why there is none."""
        if not self.runs:
            return f"track: no run of it judged by a critic here ({self.days:g} days)"
        low, high = wilson(self.passed, self.runs)
        base = f"{self.base:.0%} base ({self.role}, {self.base_runs} runs)" if self.base is not None else "no base"
        return (f"track {self.passed}/{self.runs} first-round PASS ({self.rate:.0%}, 90 % {low:.0%}–{high:.0%}) vs {base}, {self.days:g} days"
                + {"unproven": ", unproven" if self.runs < MIN_RUNS else "", "proven": ", proven", "demoted": ", demoted"}[self.state])

    @classmethod
    def of(cls, entry: str, judged: Iterable[Judged], days: float) -> "Track":
        """`entry`'s track out of every first round `judged` in the window."""
        rows = list(judged)
        mine = [row for row in rows if row.entry == entry]
        if not mine:
            return cls(state="unproven", runs=0, passed=0, days=days)
        role = max({row.role for row in mine}, key=lambda name: sum(1 for row in mine if row.role == name))
        base = [row for row in rows if row.entry is None and row.role == role]
        runs, passed = len(mine), sum(row.passed for row in mine)
        base_runs, base_passed = len(base), sum(row.passed for row in base)
        state: Literal["unproven", "proven", "demoted"] = "unproven"
        if runs >= MIN_RUNS and base_runs >= MIN_RUNS:   # a base of one run says nothing of the role
            low, high = wilson(passed, runs)
            state = "demoted" if high < base_passed / base_runs else "proven" if low > base_passed / base_runs else "unproven"
        return cls(state=state, runs=runs, passed=passed, role=role, base_runs=base_runs, base_passed=base_passed, days=days)


def first_rounds(store) -> tuple[list[Judged], float]:
    """Every maker's first round by each critic role in the ledger's window, with its verdict (kept per critic run in
    `store` once it ended); the window in days. A round whose maker or critic run is gone, or whose report holds no
    verdict word, is left out."""
    from galaius.agents import registry as reg
    from galaius.agents.turns.critic_rounds import CriticRounds
    from galaius.agents.turns.handback import Report

    rounds = CriticRounds.here()
    first: dict[tuple[str, str], object] = {}
    for entry in sorted(rounds._ledger(), key=lambda entry: entry.at):
        first.setdefault((entry.role, entry.maker), entry)
    found: list[Judged] = []
    makers: dict[str, object] = {}
    for (role, maker), entry in first.items():
        key = f"verdict-{entry.run_id}"
        kept = store.read(key)
        if kept is None:
            critic = reg.get_run(entry.run_id)
            if critic is None:
                continue
            report = Report.of(critic)
            if report.pending:
                continue
            kept = {"verdict": verdict_of(report.text)}
            store.write(key, kept)
        if kept["verdict"] is None:
            continue
        made = makers[maker] if maker in makers else makers.setdefault(maker, reg.get_run(maker))
        if made is None:
            continue
        community = getattr(made, "community", None)
        found.append(Judged(maker=maker, role=made.agent or "", entry=str(community.entry) if community is not None else None,
                            critic=entry.run_id, passed=kept["verdict"] in PASSING))
    return found, rounds.cap.kept_days


def tracks(entries: Iterable[str], store) -> dict[str, Track]:
    """The track record of each of `entries` (community entry ids); none when the records cannot be read."""
    wanted = list(entries)
    if not wanted:
        return {}
    try:
        judged, days = first_rounds(store)
    except (OSError, ValueError):
        return {}
    return {entry: Track.of(entry, judged, days) for entry in wanted}
