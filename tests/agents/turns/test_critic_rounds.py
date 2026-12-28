"""A critic role takes at most `Config.agent_critic_cap` rounds on one slice (its maker's branch), counted across fresh
instances, fresh makers and hand-offs; an agent asking for one more is refused in one line, the person never is
(`galaius.agents.turns.critic_rounds`). A week to 2026-10-20: 274 visual-critic runs in 71 subjects reviewed again and again."""

import asyncio
import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents.catalog import relations
from galaius.agents.catalog.track import FAILING, PASSING, verdict_of
from galaius.agents.providers import PROVIDERS
from galaius.agents.turns.critic_rounds import CriticRounds, artifact_of
from galaius.agents import registry as reg
from galaius.agents.spawn_line import Spawn
from tests.support import register_run

NAMES = ("lead", "eng", "eng2", "rev1", "rev2", "p1", "p2", "p3", "helper")
IDS = {name: str(uuid.UUID(int=n << 96)) for n, name in enumerate(NAMES, start=1)}
ROLES = {"lead": "main", "eng": "app-engineer", "eng2": "app-engineer", "rev1": "visual-critic", "rev2": "visual-critic",
         "p1": "visual-critic", "p2": "visual-critic", "p3": "visual-critic", "helper": "app-engineer"}


def _run(name: str, *, parent: str | None = None, **rest) -> reg.AgentRun:
    return register_run(IDS[name], agent=ROLES[name], name=ROLES[name], task=f"{name} task", parent_run_id=IDS[parent] if parent else None,
                        pid=os.getpid(), **rest)


def _spawned(name: str, *, parent: str, for_run: str | None) -> None:
    """Run `name` started as `Spawn.start` starts it, `--for` run `for_run`."""
    async def runner(provider, task, *, run_id, **rest):
        register_run(run_id, agent=ROLES[name], name=ROLES[name], task=task, parent_run_id=IDS[parent], pid=os.getpid(),
                     asked_by=rest["asked_by"], provider_session_id=run_id)

    asyncio.run(Spawn(task=f"{name}: review it", cwd=".", agent=ROLES[name], parent_run_id=IDS[parent],
                      for_run=IDS[for_run] if for_run else None).start(IDS[name], runner))


def _next_turn(name: str) -> None:
    """Run `name` takes its next turn: a message reached it and its turn began (its dispatcher claimed it)."""
    agent_queue.enqueue(IDS[name], message_id=f"turn-{len(agent_queue.items(IDS[name]))}", sender=reg.PERSON_SENDER)
    with reg.record_lock(IDS[name]):
        agent_queue.claim_next_locked(IDS[name])


def _ends(name: str, said: str | None, *, status: str = "done") -> None:
    """Run `name` ended `status`, its last words `said` (None: it never answered, its process killed)."""
    if said is not None:
        reg.raw_events_path(IDS[name]).write_text("".join(json.dumps(line) + "\n" for line in (
            {"type": "system", "subtype": "init", "session_id": "s"},
            {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": said})))
    reg.finish(IDS[name], exit_code=0 if status == "done" else 1, first=0)
    reg._merge_record_locked(IDS[name], {"status": status, "finished_at": time.time()})


def _rounds(*ended: tuple[str, str | None, str]) -> None:
    """eng's work asked of one visual-critic run per turn of lead, each ending as given (name, last words, status)."""
    _run("lead")
    _run("eng", parent="lead")
    for index, (name, said, status) in enumerate(ended):
        _next_turn("lead") if index else None
        _spawned(name, parent="lead", for_run="eng")
        _ends(name, said, status=status)
    _next_turn("lead")


def _ask(role: str, *, parent: str | None, for_run: str) -> str | None:
    return Spawn(task="review it again", cwd=".", agent=role, parent_run_id=IDS[parent] if parent else None, for_run=IDS[for_run]).naming_refusal()


@pytest.fixture
def three_rounds(monkeypatch) -> None:
    """eng's work reviewed three times: a critic spawned for it, a task eng sent that critic, then — eng having handed its
    work to eng2 — a fresh critic for eng2."""
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, None, run.model, None))
    monkeypatch.setattr(messaging, "_dispatch", lambda *arguments, **keywords: None, raising=False)
    _run("lead")
    _run("eng", parent="lead")
    _spawned("rev1", parent="lead", for_run="eng")
    assert messaging.queue_message(IDS["rev1"], "fixed rows 2 and 3: check again", sender=IDS["eng"]).state != "error"
    _run("eng2", parent="lead")
    assert relations.succeed(IDS["eng"], IDS["eng2"])
    _next_turn("lead")
    _spawned("rev2", parent="lead", for_run="eng2")
    _next_turn("lead")   # asked again in a later turn: a new round, never part of the last one's panel


def test_an_agent_asking_a_fourth_critic_round_on_one_makers_work_is_refused_in_one_line(three_rounds):
    refused = _ask("visual-critic", parent="lead", for_run="eng")
    assert refused == (f"visual-critic already took 3 rounds with a verdict on {IDS['eng'][:8]}'s work (runs {IDS['rev1'][:8]}, {IDS['rev2'][:8]}; cap 3): "
                       "no further visual-critic round is started for it by an agent. Fix what its last verdict lists, or ask the "
                       "person for another round.")
    assert _ask("visual-critic", parent="lead", for_run="eng2") is not None   # the hand-off kept the count
    sent = messaging.queue_message(IDS["rev2"], "and once more", sender=IDS["eng2"])
    assert sent.state == "error" and "visual-critic already took 3 rounds with a verdict" in sent.text


@pytest.mark.parametrize("role, parent", [
    pytest.param("visual-critic", None, id="the-person-asking"),
    pytest.param("ux-critic", "lead", id="another-critic-role"),
    pytest.param("backend-engineer", "lead", id="no-critic-role"),
])
def test_the_person_and_other_roles_are_never_refused_for_it(three_rounds, role, parent):
    assert _ask(role, parent=parent, for_run="eng") is None


def test_an_agent_clearing_its_run_id_is_still_the_agent_asking(three_rounds, monkeypatch):
    """`GALAIUS_RUN_ID= galaius agents send …` from an agent's process: its process says which run asks."""
    monkeypatch.setattr(messaging, "asking_run", lambda: IDS["lead"])
    sent = messaging.queue_message(IDS["rev1"], "one more look", sender=reg.PERSON_SENDER, for_run=IDS["eng2"])
    assert sent.state == "error" and "visual-critic already took 3 rounds with a verdict" in sent.text


def test_a_lead_dispatching_critics_with_no_maker_named_is_not_capped_by_them(monkeypatch):
    """A coordinator sending visual-critic to slice after slice, or over the whole product, has no maker to name: each round is written down
    (it counts on the branch its report says it judged), none keeps it from the next work, nor reads as a cap reached on what it queues."""
    _run("lead")
    _run("eng", parent="lead")
    for index, name in enumerate(("p1", "p2", "p3")):
        _next_turn("lead") if index else None
        _spawned(name, parent="lead", for_run=None)
    _next_turn("lead")
    assert _ask("visual-critic", parent="lead", for_run="eng") is None and CriticRounds.here().spent("visual-critic", IDS["lead"]) == []
    assert Spawn(task="review it", cwd=".", agent="visual-critic", parent_run_id=IDS["lead"]).naming_refusal() is None


def test_a_blind_panel_asked_in_one_turn_is_one_round():
    _run("lead")
    _run("eng", parent="lead")
    for name in ("p1", "p2", "p3"):   # three blind critics, one dispatch
        _spawned(name, parent="lead", for_run="eng")
    assert len(CriticRounds.here().spent("visual-critic", IDS["eng"])) == 1


@pytest.mark.parametrize("sender", [pytest.param("lead", id="its-coordinator"), pytest.param("eng2", id="another-agent")])
def test_a_task_any_agent_sends_a_critic_already_reviewing_a_makers_work_is_one_of_its_rounds(monkeypatch, sender):
    """A critic spawned `--for` eng, asked again by a run other than eng with no `--for` (2026-11-09: a coordinator's
    `galaius agents send` gave tester and code-reviewer three rounds each on one maker, the ledger saw one): each turn's
    ask counts on eng's work, the fourth is refused, the person's message neither counts nor is refused."""
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, None, run.model, None))
    monkeypatch.setattr(messaging, "_dispatch", lambda *arguments, **keywords: None, raising=False)
    _run("lead")
    _run("eng", parent="lead")
    _run("eng2", parent="lead") if sender == "eng2" else None
    _spawned("rev1", parent="lead", for_run="eng")
    for _ in range(2):
        _next_turn(sender)
        assert messaging.queue_message(IDS["rev1"], "fixed: check again", sender=IDS[sender]).state != "error"
    assert messaging.queue_message(IDS["rev1"], "what did you mean by row 2?", sender=reg.PERSON_SENDER).state != "error"
    assert len(CriticRounds.here().spent("visual-critic", IDS["eng"])) == 3
    _next_turn(sender)
    refused = messaging.queue_message(IDS["rev1"], "once more", sender=IDS[sender])
    assert refused.state == "error" and "visual-critic already took 3 rounds with a verdict" in refused.text
    assert messaging.queue_message(IDS["rev1"], "once more, please", sender=reg.PERSON_SENDER).state != "error"


def test_a_round_whose_run_ended_with_no_verdict_is_not_counted():
    """2026-12-08: test computers killed during the rounds used the cap up, the work shipped unjudged. A run killed before
    it answered, and one that answered BLOCKED, judged nothing: one verdict round spent, a next one may start."""
    _rounds(("p1", None, "interrupted"), ("p2", "BLOCKED: the test computer died, nothing judged.", "done"),
            ("p3", "FAIL: row 2 overflows.", "done"))
    rounds = CriticRounds.here()
    assert [entry.run_id for entry in rounds.spent("visual-critic", IDS["eng"])] == [IDS["p3"]]
    assert [entry.run_id for entry in rounds.unjudged("visual-critic", IDS["eng"])] == [IDS["p1"], IDS["p2"]]
    assert _ask("visual-critic", parent="lead", for_run="eng") is None


@pytest.mark.parametrize("said", [
    "PASS: every row holds.", "FAIL: row 2 overflows.", "PARTIAL: 2 of 3 rows checked.", "ACCEPTED", "REJECTED: row 1.",
    "**GO WITH 2 fixes, both small.** Rows 1 and 3 are closed.", "Verdict: **GO WITH R1 to R3**. Judged on fakes.", "VERDICT: GO, nothing left.",
    "**GO**", "NO-GO: an outsider reads the file.", "**NO.** Condition 1 misses some conversations.",
    "Row 1 of 2: ÉCHEC, a file still gets round it.", "RÉUSSITE, 3 small fixes.",
    "OK to queue: all four fixes hold.", "JUDGED: 0123abc.\n\n**OK to queue, with no blocking finding.**", "OK: the findings are closed.",
    "**NOT OK to queue: one byte hides a whole script.**", "HOLD: a connector opens wider than he is told.", "**HOLD**", "Verdict: OK."])
def test_a_round_whose_run_ended_with_a_verdict_is_counted(said):
    """2026-12-24: three security reviews that answered « GO WITH … » were counted as ended with no verdict, a fourth refused.
    2026-12-27: again with « OK to queue » and « NOT OK to queue », the refusal saying « 0 of 3 rounds with a verdict »."""
    _rounds(("p1", said, "done"))
    assert [entry.run_id for entry in CriticRounds.here().spent("visual-critic", IDS["eng"])] == [IDS["p1"]]


@pytest.mark.parametrize("said", ["The plan is not written yet: three proposals are queued.", "OK", "NO verdict: the venue never answered.",
                                  "The owner's GO of Monday covers it; nothing judged yet.", "BLOCKED: waiting for a GO.",
                                  "OK, reading the brief first.", "The queue is on HOLD: nothing judged.", "The venue is not OK to use.",
                                  "Three acts can become buttons.\n1. **Approve: OK with changes.**\n- OK: the marks\n| OK: | row 2 |"])
def test_a_report_with_no_verdict_word_is_no_round_spent(said):
    _rounds(("p1", said, "done"))
    assert CriticRounds.here().spent("visual-critic", IDS["eng"]) == []


def test_three_verdict_rounds_refuse_a_fourth_and_the_refusal_counts_verdicts():
    _rounds(("p1", None, "interrupted"), ("p2", "FAIL: row 2.", "done"), ("p3", "PARTIAL: row 3 not checked.", "done"),
            ("rev1", "FAIL: row 3.", "done"))
    assert _ask("visual-critic", parent="lead", for_run="eng") == (
        f"visual-critic already took 3 rounds with a verdict on {IDS['eng'][:8]}'s work (runs {IDS['p2'][:8]}, {IDS['p3'][:8]}, "
        f"{IDS['rev1'][:8]}; cap 3; 1 more ended with no verdict, not counted (runs {IDS['p1'][:8]})): no further visual-critic "
        "round is started for it by an agent. Fix what its last verdict lists, or ask the person for another round.")


def test_a_venue_that_keeps_dying_is_refused_at_its_own_ceiling():
    """Rounds with no verdict are bounded apart (`CriticCap.unjudged`): a dead venue never starts critics for ever."""
    _rounds(("p1", None, "interrupted"), ("p2", None, "interrupted"), ("p3", "BLOCKED: venue down.", "done"))
    refused = _ask("visual-critic", parent="lead", for_run="eng")
    assert refused is not None and refused.startswith(
        f"visual-critic took 3 rounds on {IDS['eng'][:8]}'s work that ended with no verdict (runs {IDS['p1'][:8]}, "
        f"{IDS['p2'][:8]}, {IDS['p3'][:8]}; ceiling 3; 0 of 3 rounds with a verdict)")
    assert _ask("visual-critic", parent=None, for_run="eng") is None   # the person still may


def test_critics_a_maker_spawns_with_no_for_are_rounds_on_its_own_work():
    """2026-12-09: an app-engineer spawned visual-critic and product-critic three times each, only one of them `--for`
    itself; the ledger read 1 of 3 and the deploy queue refused its at-cap fixes. The spawning run is the maker."""
    _run("lead")
    _run("eng", parent="lead")
    for index, name in enumerate(("p1", "p2", "p3")):
        _next_turn("eng") if index else None
        _spawned(name, parent="eng", for_run=None)
    _next_turn("eng")
    assert len(CriticRounds.here().spent("visual-critic", IDS["eng"])) == 3
    assert "visual-critic already took 3 rounds with a verdict" in Spawn(task="review it again", cwd=".", agent="visual-critic",
                                                                        parent_run_id=IDS["eng"]).naming_refusal()


def _on_branch(name: str, folder) -> None:
    """Run `name`'s CLI saved conversation says it last worked in `folder` (Claude Code's `cwd` per record)."""
    run = reg.get_run(IDS[name])
    program = PROVIDERS[run.provider]
    path = program.session_files(reg.login_folder(program, None), Path(run.cwd), run.provider_session_id or run.run_id)[0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps({"type": "user", "cwd": str(place)}) + "\n" for place in (folder, Path(run.cwd))))


def _git(folder, *arguments: str) -> None:
    subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main", "-C", str(folder), *arguments), check=True)


def _commit(folder, *files: str) -> None:
    for name in files:
        (folder / name).write_text(name)
        _git(folder, "add", name)
        _git(folder, "commit", "-q", "-m", name)


def _worktree(tmp_path, branch: str, start: str = "line"):
    """A linked git worktree of one repository (made with its first branch), on new branch `branch` cut from `start`. That
    repository's main checkout sits on « line », ahead of a « main » nobody moves any more."""
    repository = tmp_path / "repository"
    if not repository.exists():
        repository.mkdir()
        _git(repository, "init", "-q")
        _commit(repository, "start")
        _git(repository, "checkout", "-q", "-b", "line")
        _commit(repository, "ahead")
    _git(repository, "worktree", "add", "-q", "-b", branch, str(tmp_path / branch), start)
    return tmp_path / branch


@pytest.mark.parametrize("member", ["one-long-turn", "a-turn-per-report", "a-fresh-maker-on-the-same-branch"])
def test_a_fourth_round_after_three_verdicts_is_refused_however_the_maker_asks(member, tmp_path):
    """2026-12-09: an app-engineer asked ux and visual critics six times on one slice; rounds 2-6 were asked in one long
    turn and the ledger counted them as one panel. An ask after a verdict is a new round in any turn, and a fresh maker on
    the same branch, handed nothing, inherits the rounds spent on it."""
    _run("lead")
    _run("eng", parent="lead")
    if member == "a-fresh-maker-on-the-same-branch":
        slice_folder = _worktree(tmp_path, "slice")
        _on_branch("eng", slice_folder / "frontend")
    for index, name in enumerate(("p1", "p2", "p3")):
        _spawned(name, parent="eng", for_run=None)
        _ends(name, f"FAIL: round {index + 1}, row 2 overflows.")
        _next_turn("eng") if member == "a-turn-per-report" else None   # its report resumes the maker
    asker = "eng"
    if member == "a-fresh-maker-on-the-same-branch":
        _run("eng2", parent="lead")   # no hand-off: the coordinator started another maker on the branch
        _on_branch("eng2", slice_folder)
        asker = "eng2"
    assert len(CriticRounds.here().spent("visual-critic", IDS[asker])) == 3
    refused = Spawn(task="review it again", cwd=".", agent="visual-critic", parent_run_id=IDS[asker]).naming_refusal()
    assert refused is not None and "visual-critic already took 3 rounds with a verdict" in refused


@pytest.mark.parametrize("asker", ["eng", "its-hand-off", "another-maker"])
@pytest.mark.parametrize("member, inherits", [
    ("the-judged-branch", True),
    ("a-new-branch-from-the-main-line", False),
    ("the-judged-branch-renamed", True),
    ("a-new-branch-on-the-judged-commits", True),
    ("a-new-branch-on-part-of-the-judged-commits", True),
    ("a-new-branch-on-part-of-the-judged-commits-the-judged-one-deleted", True),
    ("a-new-branch-once-the-judged-one-is-merged", False),
    ("a-new-branch-once-the-judged-one-is-on-the-remotes-main", False),
])
def test_a_slice_inherits_the_rounds_of_its_own_branch_only(member, inherits, asker, tmp_path):
    """2026-12-24: a maker whose first slice took three rounds was refused a critic on its next slice, on another branch. One
    carrying judged commits the main line does not hold yet is the judged slice under another name, but for another maker's own work on
    a branch still there (2026-12-28)."""
    inherits = inherits and (member, asker) != ("a-new-branch-on-part-of-the-judged-commits", "another-maker")
    judged = _worktree(tmp_path, "slice")
    _commit(judged, "one", "two")
    _run("lead")
    _run("eng", parent="lead")
    _on_branch("eng", judged)
    for index, name in enumerate(("p1", "p2", "p3")):
        _spawned(name, parent="eng", for_run=None)
        _ends(name, f"FAIL: round {index + 1}.")
    maker = "eng"
    if asker != "eng":
        maker = "eng2"
        _run("eng2", parent="lead")
        assert asker == "another-maker" or relations.succeed(IDS["eng"], IDS["eng2"])
    match member:
        case "the-judged-branch":
            folder = judged
        case "a-new-branch-from-the-main-line":
            folder = _worktree(tmp_path, "next")
            _commit(folder, "other")
        case "the-judged-branch-renamed":
            _git(judged, "branch", "-m", "next")
            _commit(judged, "three")
            folder = judged
        case "a-new-branch-on-the-judged-commits":
            folder = _worktree(tmp_path, "next", "slice")
        case "a-new-branch-on-part-of-the-judged-commits":
            folder = _worktree(tmp_path, "next", "slice~1")
            _commit(folder, "other")
        case "a-new-branch-on-part-of-the-judged-commits-the-judged-one-deleted":
            folder = _worktree(tmp_path, "next", "slice~1")
            _commit(folder, "other")
            _git(tmp_path / "repository", "worktree", "remove", "--force", str(judged))
            _git(tmp_path / "repository", "branch", "-q", "-D", "slice")
        case "a-new-branch-once-the-judged-one-is-merged":
            _git(tmp_path / "repository", "merge", "-q", "--no-ff", "-m", "land it", "slice")
            folder = _worktree(tmp_path, "next", "slice")
            _commit(folder, "other")
        case "a-new-branch-once-the-judged-one-is-on-the-remotes-main":
            _git(tmp_path / "repository", "update-ref", "refs/remotes/origin/main", "slice")   # fetched, not followed here
            folder = _worktree(tmp_path, "next", "slice")
            _commit(folder, "other")
    _on_branch(maker, folder)
    refused = Spawn(task="review it", cwd=".", agent="visual-critic", parent_run_id=IDS[maker]).naming_refusal()
    assert len(CriticRounds.here().spent("visual-critic", IDS[maker])) == (3 if inherits else 0)
    branch = "slice" if member == "the-judged-branch" else "next"
    assert f"'s work on branch {branch} (runs " in refused if inherits else refused is None


@pytest.mark.parametrize("unknown", ["the-makers-branch", "the-rounds-branch"])
def test_a_branch_nobody_can_name_falls_back_on_the_makers_hand_offs(unknown, tmp_path):
    """No branch known on either side: the maker and the runs it handed off to are what one slice is."""
    folder = _worktree(tmp_path, "slice")
    _run("lead")
    _run("eng", parent="lead")
    _run("eng2", parent="lead")
    _on_branch("eng", folder) if unknown == "the-makers-branch" else None
    _spawned("p1", parent="eng", for_run=None)
    _ends("p1", "FAIL: row 2.")
    _git(tmp_path / "repository", "worktree", "remove", str(folder)) if unknown == "the-makers-branch" else _on_branch("eng", folder)
    rounds = CriticRounds.here()
    assert len(rounds.spent("visual-critic", IDS["eng"])) == 1 and rounds.spent("visual-critic", IDS["eng2"]) == []
    assert relations.succeed(IDS["eng"], IDS["eng2"]) and len(rounds.spent("visual-critic", IDS["eng2"])) == 1


@pytest.mark.parametrize("said, word", [
    ("OK: rows 1 and 2.\nFAIL: row 3 overflows.", "FAIL"), ("**OK:** rows 1, 2\n**FAIL:** row 3", "FAIL"), ("## OK: what holds\nrow 1\n## FAIL: row 3", "FAIL"),
    ("**OK**: rows 1, 2.\n**NOT OK**: row 3, blocking.", "NOT OK"), ("> OK to queue?\n\nFAIL: row 3.", "FAIL"), ("OK to queue? No: row 3 fails.", "OK"),
    ("OK to queue once the two blocking findings are fixed.", "OK"), ("OK to merge only after row 3 is fixed.", "OK"), ("OK to queue: NO, row 3 is blocking.", "OK"),
    ("Verdict: OK with conditions 1 and 2.", "OK"), ("Verdict: OK once row 3 is fixed.", "OK"), ("Verdict: OK to queue after the fix.", "OK"),
    ("I can give no verdict. OK to retry when the venue is back.", None), ("No verdict: OK, the venue is down.", None), ("No verdict\n\nOK so the test PC died.", None),
    ("BLOCKED: no venue.\nOK to queue: not judged.", "BLOCKED"), ("OK: brief read, starting.", "OK"), ("OK to ship was the question; the venue died before I judged.", "OK"),
    ("OK to queue: all four fixes hold.\nRow 1: PASS", "OK"),
    ("Not OK to queue: row 3.", "NOT OK"), ("Verdict: not OK.", "NOT OK"), ("**Not OK**: row 3. Row 1 PASS.", "NOT OK"), ("NOT YET OK to queue: row 3.", "NOT OK"),
    ("**GO WITH 2 fixes.**", "GO WITH"), ("**GO** WITH 2 fixes.", "GO WITH"), ("GO with 2 fixes.\nRow 1: PASS", "GO WITH"), ("Go with conditions 1 and 2: PASS after them.", "GO WITH"),
    ("HOLD until row 3 is fixed.", "HOLD"), ("**HOLD** until row 3 is fixed.\nRow 1: PASS", "HOLD"), ("Hold: row 3.\nRow 1: PASS", "HOLD"), ("- NOT OK: row 3\n- row 1: PASS", "NOT OK")])
def test_a_refusal_a_condition_or_a_report_that_judged_nothing_never_reads_as_a_pass(said, word):
    assert verdict_of(said) == word and word not in PASSING


@pytest.mark.parametrize("said", ["PASS: every row holds.", "ACCEPTED", "**PASS**, one low row.\nHOLD: nothing."])
def test_only_pass_and_accepted_read_as_a_pass(said):
    assert verdict_of(said) in PASSING and PASSING == {"PASS", "PASSES", "PASSED", "ACCEPTED"} and not PASSING & FAILING


def _head(folder) -> str:
    return subprocess.run(("git", "-C", str(folder), "rev-parse", "HEAD"), check=True, capture_output=True, text=True).stdout.strip()


def _judging(maker: str, folder, *rounds: tuple[str, str]) -> None:
    """`maker`, on the branch of `folder`, has each critic run of `rounds` answer once: (name, last words)."""
    _on_branch(maker, folder)
    for name, said in rounds:
        _spawned(name, parent=maker, for_run=None)
        _ends(name, said)


def _count(maker: str, folder) -> int:
    """How many rounds count for `maker`'s work on the branch of `folder`, the refusal agreeing with it."""
    _on_branch(maker, folder)
    spent = len(CriticRounds.here().spent("visual-critic", IDS[maker]))
    assert (_ask("visual-critic", parent=maker, for_run=maker) is None) == (spent < CriticRounds.here().cap.rounds)
    return spent


@pytest.mark.parametrize("member", ["cut-from-the-same-base", "merged-into-the-judged-one", "the-base-itself"])
def test_a_round_on_a_sibling_branch_is_no_round_of_this_one(member, tmp_path):
    """2026-12-27: four branches cut from one base not merged yet; three rounds on two of them refused a critic to the makers of
    the others, whose work no critic had judged. Sharing the base, or being merged into the judged branch, is not being judged."""
    base = _worktree(tmp_path, "base")
    _commit(base, "shared", "shared2")
    cards, mine = _worktree(tmp_path, "cards", "base"), _worktree(tmp_path, "mine", "base")
    _commit(mine, "mine1")
    if member == "merged-into-the-judged-one":
        _git(cards, "merge", "-q", "--no-ff", "-m", "take mine", "mine")
    _commit(cards, "cards1")
    for name in ("lead", "eng", "eng2"):
        _run(name)
    _judging("eng", cards, *((name, f"FAIL: row 1.\nJUDGED: {_head(cards)}") for name in ("p1", "p2", "p3")))
    assert _count("eng2", base if member == "the-base-itself" else mine) == 0
    assert _count("eng", cards) == 3


@pytest.mark.parametrize("member, counted", [
    ("another-maker-s-next-slice", 0),            # what it stands on passed or not
    ("another-maker-s-the-parent-passed", 0),
    ("another-maker-s-the-parent-passed-then-failed", 0),
    ("the-same-maker-s", 3),                    # its own judged work under a new name: a new cut never resets the count
    ("its-hand-off-s", 3),
    ("another-maker-s-nothing-written-yet", 3),   # still exactly what was judged
    ("another-maker-s-the-judged-one-deleted", 3),
])
def test_a_slice_cut_from_a_branch_not_merged_yet_is_not_judged_by_that_branch_s_rounds(member, counted, tmp_path):
    """2026-12-27: three rounds on a branch not merged yet, each naming one of its commits; another maker cut the next slice from
    it, wrote on it, took the parent's later commits by a rebase and wrote again. It starts at none, the parent passed or not
    (2026-12-28: two makers on a third's branch were refused a critic on its rounds). The parent keeps its three; so does
    its own work cut again, by its maker or one it was handed to, or by anyone once the parent is gone or while nothing is written on
    the cut."""
    parent = _worktree(tmp_path, "parent")
    _run("lead")
    _run("eng", parent="lead")
    _run("eng2", parent="lead")
    for name in ("p1", "p2", "p3"):
        _commit(parent, f"for-{name}")
        _judging("eng", parent, (name, f"{'PASS' if name == 'p3' and 'passed' in member else 'FAIL: row 1.'}\nJUDGED: {_head(parent)}"))
    if "then-failed" in member:
        _commit(parent, "for-rev1")
        _judging("eng", parent, ("rev1", f"FAIL: row 1.\nJUDGED: {_head(parent)}"))
    _commit(parent, "after-the-last-round")
    child = _worktree(tmp_path, "child", "parent")
    maker = "eng" if member == "the-same-maker-s" else "eng2"
    if member == "its-hand-off-s":
        assert relations.succeed(IDS["eng"], IDS["eng2"])
    if "nothing-written" not in member:
        _commit(child, "own1")
        _commit(parent, "later")
        _git(child, "rebase", "-q", "parent")
        _commit(child, "own2")
    if "deleted" in member:
        _git(tmp_path / "repository", "worktree", "remove", "--force", str(parent))
        _git(tmp_path / "repository", "branch", "-q", "-D", "parent")
    assert _count(maker, child) == counted
    if "deleted" not in member and member != "the-same-maker-s":
        assert _count("eng", parent) == (4 if "then-failed" in member else 3), "the judged branch keeps its rounds"


@pytest.mark.parametrize("member, counted", [
    ("beside-the-judged-one-and-took-its-passed-commit", 0),
    ("cut-from-that-one", 0),
    ("beside-the-judged-one-its-last-verdict-a-fail", 3),
    ("beside-the-judged-one-its-last-verdict-ok-to-queue", 3),   # only PASS closes a slice
    ("beside-the-judged-one-its-last-verdict-not-ok-to-queue", 3),
    ("beside-the-judged-one-its-last-verdict-hold", 3),
    ("beside-the-judged-one-its-last-verdict-go-with-conditions", 3),
    ("beside-the-judged-one-its-last-verdict-ok-then-failed", 3),
    ("beside-the-judged-one-its-last-verdict-ok-once-fixed", 3),
    ("beside-the-judged-one-its-last-verdict-ok-with-conditions", 3),
    ("beside-the-judged-one-its-last-verdict-none-ok-to-retry", 2),
    ("cut-elsewhere-then-reset-to-it", 3),
    ("cut-elsewhere-then-rebased-on-it", 3),
    ("copied-from-it", 3),
    ("cut-from-the-passed-commit", 3),
    ("cut-elsewhere-then-moved-forward-to-it", 3),
    ("beside-the-judged-one-since-deleted", 3),
])
def test_rounds_on_a_passed_slice_are_not_those_of_the_next_one_built_beside_it(member, counted, tmp_path):
    """2026-12-27: a maker's second slice, on its own branch, merged the first once its third round passed: refused a critic
    none had given it. The first slice under another name (cut from its judged commit) keeps the count, passed or not."""
    first = _worktree(tmp_path, "first")
    _commit(first, "one")
    beside = _worktree(tmp_path, "beside", "first")
    _run("lead")
    _run("eng", parent="lead")
    last = {"a-fail": "FAIL: row 3.", "not-ok-to-queue": "**NOT OK to queue: row 3.**", "verdict-ok-to-queue": "OK to queue: all hold.",
            "hold": "HOLD: row 3.", "go-with-conditions": "**GO WITH conditions 1 and 2.**", "ok-then-failed": "OK: rows 1 and 2.\nFAIL: row 3 overflows.",
            "ok-once-fixed": "OK to queue once the two blocking findings are fixed.", "ok-with-conditions": "Verdict: OK with conditions 1 and 2.",
            "none-ok-to-retry": "I can give no verdict. OK to retry when the venue is back."}
    said_last = next((said for end, said in last.items() if member.endswith(end)), "PASS, nothing blocking.")
    for name, said in (("p1", "PASS"), ("p2", "FAIL: row 2."), ("p3", said_last)):
        _commit(first, f"for-{name}") if name != "p1" else None
        _judging("eng", first, (name, f"{said}\nJUDGED: {_head(first)}"))
    if member == "cut-from-the-passed-commit":
        folder = _worktree(tmp_path, "again", "first")
    elif member == "cut-elsewhere-then-moved-forward-to-it":
        folder = _worktree(tmp_path, "again")
        _git(folder, "merge", "-q", "--ff-only", "first")
    elif member in ("cut-elsewhere-then-reset-to-it", "cut-elsewhere-then-rebased-on-it"):
        folder = _worktree(tmp_path, "again")
        _git(folder, *(("reset", "-q", "--hard") if "reset" in member else ("rebase", "-q")), "first")
    elif member == "copied-from-it":
        _git(tmp_path / "repository", "branch", "-c", "first", "again")
        folder = tmp_path / "again"
        _git(tmp_path / "repository", "worktree", "add", "-q", str(folder), "again")
    else:
        _git(beside, "merge", "-q", "--no-ff", "-m", "take the first", "first")
        folder = beside
    _commit(folder, "own")
    if member == "cut-from-that-one":
        folder = _worktree(tmp_path, "third", "beside")
        _commit(folder, "own3")
    if "deleted" in member:
        _git(tmp_path / "repository", "worktree", "remove", "--force", str(first))
        _git(tmp_path / "repository", "branch", "-q", "-D", "first")
    assert _count("eng", folder) == counted


@pytest.mark.parametrize("said, on_first, on_other", [
    ("FAIL: row 1.\nJUDGED: {other}", 1, 1),                  # where it was asked, and where it says it judged
    ("FAIL: row 1.\n**JUDGED:** `{other_short}` (its copy)", 1, 1),
    ("FAIL: row 1.\nJUDGED: {first}, beside {other}", 1, 1),
    ("FAIL: row 1.", 1, 0),                                    # none named: its maker's branch
    ("FAIL: row 1, seen on {other}.", 1, 0),
    ("FAIL: row 1.\nJUDGED: {live}", 1, 0),                   # what is merged already is no branch's
    ("FAIL: row 1.\nJUDGED: 0123456789abcdef", 1, 0),         # a commit no repository here holds
    ("FAIL: row 1.\nJUDGED: {amended}", 1, 0),                # its own, before an amend
])
def test_a_round_counts_where_it_was_asked_and_where_its_report_says_it_judged(said, on_first, on_other, tmp_path):
    first, other = _worktree(tmp_path, "first"), _worktree(tmp_path, "other")
    _commit(first, "one")
    _commit(other, "two")
    named = {"amended": _head(first)}
    _git(first, "commit", "-q", "--amend", "-m", "one, said better")
    named |= {"first": _head(first), "other": _head(other), "other_short": _head(other)[:9], "live": _head(tmp_path / "repository")}
    _run("lead")
    _run("eng", parent="lead")
    _judging("eng", first, ("p1", said.format(**named)))
    assert (_count("eng", first), _count("eng", other)) == (on_first, on_other)


def test_a_critic_kept_for_two_slices_leaves_its_earlier_rounds_where_they_were_taken(tmp_path, monkeypatch):
    """Its last report names the second slice's commit; its round on the first one was asked before that."""
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, None, run.model, None))
    monkeypatch.setattr(messaging, "_dispatch", lambda *arguments, **keywords: None, raising=False)
    first, other = _worktree(tmp_path, "first"), _worktree(tmp_path, "other")
    _commit(first, "one")
    _commit(other, "two")
    _run("lead")
    _run("eng", parent="lead")
    _on_branch("eng", first)
    _spawned("rev1", parent="eng", for_run=None)
    _on_branch("eng", other)
    _next_turn("eng")
    assert messaging.queue_message(IDS["rev1"], "the other one now", sender=IDS["eng"]).state != "error"
    with reg.record_lock(IDS["rev1"]):
        agent_queue.claim_next_locked(IDS["rev1"])
    _ends("rev1", f"FAIL: row 1.\nJUDGED: {_head(other)}")
    assert (_count("eng", first), _count("eng", other)) == (1, 1)


def test_a_round_whose_maker_has_no_known_branch_is_on_the_one_its_report_names(tmp_path):
    first, other = _worktree(tmp_path, "first"), _worktree(tmp_path, "other")
    _commit(first, "one")
    _commit(other, "two")
    for name in ("lead", "eng", "eng2"):
        _run(name)
    _spawned("p1", parent="eng", for_run=None)
    _ends("p1", f"FAIL: row 1.\nJUDGED: {_head(first)}")
    assert (_count("eng2", first), _count("eng", other)) == (1, 0)


def test_a_commit_judged_on_a_branch_its_maker_only_merged_is_no_round_of_the_others_cut_from_the_same_base(tmp_path):
    base = _worktree(tmp_path, "base")
    _commit(base, "shared")
    cards, mine, third = _worktree(tmp_path, "cards", "base"), _worktree(tmp_path, "mine", "base"), _worktree(tmp_path, "third")
    _commit(cards, "cards1")
    _commit(mine, "mine1")
    _git(third, "merge", "-q", "--no-ff", "-m", "take the cards", "cards")
    _commit(third, "third1")
    for name in ("lead", "eng", "eng2"):
        _run(name)
    _judging("eng", third, ("p1", f"FAIL: row 1.\nJUDGED: {_head(cards)}"))
    assert (_count("eng2", mine), _count("eng2", cards)) == (0, 1)


@pytest.mark.parametrize("how", ["a-candidate-it-is-merged-into", "a-review-branch-cut-from-it", "a-squashed-review-branch", "the-live-build"])
def test_a_critic_shown_a_makers_branch_inside_another_one_still_spends_that_makers_rounds(how, tmp_path):
    """The report names the commit of what the critic was shown: a round of the branch it was asked for all the same, renamed or not."""
    mine = _worktree(tmp_path, "mine")
    _commit(mine, "one")
    candidate = _worktree(tmp_path, "candidate")
    _run("lead")
    _run("eng", parent="lead")
    for name in ("p1", "p2", "p3"):
        _commit(mine, f"fix-{name}")
        shown = candidate
        match how:
            case "a-candidate-it-is-merged-into":
                _git(candidate, "merge", "-q", "--no-ff", "-m", "candidate", "mine")
            case "a-review-branch-cut-from-it":
                shown = _worktree(tmp_path, f"review-{name}", "mine")
                _commit(shown, f"seed-{name}")
            case "a-squashed-review-branch":
                shown = _worktree(tmp_path, f"review-{name}")
                _git(shown, "merge", "-q", "--squash", "mine")
                _git(shown, "commit", "-q", "-m", "squashed")
            case "the-live-build":
                shown = tmp_path / "repository"
        _judging("eng", mine, (name, f"FAIL: row 1.\nJUDGED: {_head(shown)}"))
    assert _count("eng", mine) == 3
    _git(mine, "branch", "-m", "renamed")
    assert _count("eng", mine) == 3


def test_a_branch_deleted_and_made_again_under_its_name_keeps_its_rounds(tmp_path):
    mine, repository = _worktree(tmp_path, "mine"), tmp_path / "repository"
    _run("lead")
    _run("eng", parent="lead")
    for name in ("p1", "p2", "p3"):
        _commit(mine, f"fix-{name}")
        _judging("eng", mine, (name, f"FAIL: row 1.\nJUDGED: {_head(mine)}"))
    _git(repository, "branch", "backup", "mine")
    _git(repository, "worktree", "remove", "--force", str(mine))
    _git(repository, "branch", "-q", "-D", "mine")
    mine = _worktree(tmp_path, "mine")
    _commit(mine, "fix-p1", "again")
    assert _count("eng", mine) == 3


@pytest.mark.parametrize("panel", [("FAIL: row 3.", "PASS"), ("PASS", "FAIL: row 3.")])
def test_a_panel_passes_a_slice_only_when_each_of_its_critics_does(panel, tmp_path):
    first = _worktree(tmp_path, "first")
    _commit(first, "one")
    beside = _worktree(tmp_path, "beside", "first")
    _commit(first, "two")
    _run("lead")
    _run("eng", parent="lead")
    _on_branch("eng", first)
    for name in ("p1", "p2"):
        _spawned(name, parent="eng", for_run=None)
    for name, said in zip(("p1", "p2"), panel):
        _ends(name, f"{said}\nJUDGED: {_head(first)}")
    _git(beside, "merge", "-q", "--no-ff", "-m", "take the first", "first")
    _commit(beside, "own")
    assert _count("eng", beside) == 1


@pytest.fixture
def capped(tmp_path, monkeypatch):
    """eng's branch first at its cap: three FAIL verdicts naming its head, the last by rev1, kept. lead started eng, eng2 and helper;
    eng2 works on branch other, judged by nobody; helper worked nowhere."""
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, None, run.model, None))
    monkeypatch.setattr(messaging, "_dispatch", lambda *arguments, **keywords: None, raising=False)
    first, other = _worktree(tmp_path, "first"), _worktree(tmp_path, "other")
    _commit(first, "one")
    _commit(other, "two")
    _run("lead")
    for name in ("eng", "eng2", "helper"):
        _run(name, parent="lead")
    _on_branch("eng2", other)
    _judging("eng", first, *((name, f"FAIL: row 1.\nJUDGED: {_head(first)}") for name in ("p1", "p2", "rev1")))
    return first, other


def _sent(text: str, sender: str, *, for_run: str | None = None, answer: str = "FAIL: row 1.") -> str | None:
    """`text` sent to rev1 by `sender` in a turn of its own: why it is refused, None once rev1 answered `answer`."""
    _next_turn(sender)
    got = messaging.queue_message(IDS["rev1"], text, sender=IDS[sender], for_run=IDS[for_run] if for_run else None)
    if got.state == "error":
        return got.text
    with reg.record_lock(IDS["rev1"]):
        agent_queue.claim_next_locked(IDS["rev1"])
    _ends("rev1", answer)
    return None


def _started(task: str, parent: str, for_run: str | None = None) -> str | None:
    """Why `parent` may not start a visual-critic on `task` in a turn of its own."""
    _next_turn(parent)
    return Spawn(task=task, cwd=".", agent="visual-critic", parent_run_id=IDS[parent], for_run=IDS[for_run] if for_run else None).naming_refusal()


@pytest.mark.parametrize("text", [
    "Judge the branch first again, as it is now. Beside it, for comparison only: {other}.",
    "Judge first again. Notes: /tmp/notes/{other}/rows.md",
    "Judge first again. The lead wrote: « {other} is not yours to read ».",
    "Judge first again at {first}, beside {other}. Base: {live}.",
    "Judge first again at 0badc0de12.",
])
@pytest.mark.parametrize("sender", ["eng", "lead"])
def test_no_commit_an_ask_names_takes_it_off_the_work_it_is_for(text, sender, capped, tmp_path):
    """2026-12-28: a message naming a commit of any other branch was counted there: three more rounds on the capped branch, per branch named."""
    first, other = capped
    refused = _sent(text.format(first=_head(first)[:10], other=_head(other)[:10], live=_head(tmp_path / "repository")[:10]), sender)
    assert refused is not None and "on branch first" in refused
    assert (_count("eng", first), _count("eng2", other)) == (3, 0), "nobody pays for a commit somebody else named"


@pytest.mark.parametrize("asker, for_run, how", [
    ("helper", None, "send"), ("helper", None, "start"), ("lead", None, "send"), ("lead", "helper", "start"),
])
def test_one_empty_commit_on_a_cut_of_the_judged_branch_buys_no_round(asker, for_run, how, capped, tmp_path):
    again = _worktree(tmp_path, "again", "first")
    _git(again, "commit", "-q", "--allow-empty", "-m", "start")
    _on_branch("helper", again)
    text = f"Judge {_head(again)[:10]}."
    assert "already took 3 rounds" in ((_sent if how == "send" else _started)(text, asker, for_run=for_run) or "taken")


@pytest.mark.parametrize("asker, for_run, text, how", [
    pytest.param("lead", "helper", "Judge first again.", "send", id="lead-for-a-run-that-made-nothing"),
    pytest.param("lead", "helper", "Judge {first}.", "start", id="lead-starts-one-for-a-run-that-made-nothing"),
    pytest.param("eng", "helper", "Judge first again.", "send", id="its-maker-for-a-run-that-made-nothing"),
    pytest.param("eng", "helper", "Judge first again.", "start", id="its-maker-starts-one-for-a-run-that-made-nothing"),
    pytest.param("eng", "eng2", "Judge first again.", "send", id="its-maker-for-another-maker"),
    pytest.param("eng", "eng2", "Judge first again.", "start", id="its-maker-starts-one-for-another-maker"),
    pytest.param("lead", None, "Judge {first}.", "start", id="lead-names-no-maker"),
    pytest.param("helper", None, "Judge {first}.", "start", id="a-run-with-no-branch-names-the-judged-commit"),
    pytest.param("eng2", None, "Judge {first}.", "send", id="another-maker-names-the-judged-commit"),
    pytest.param("lead", "eng2", "Judge {first}.", "start", id="lead-for-another-maker-names-the-judged-commit"),
])
def test_whoever_asks_and_whatever_maker_is_named_a_capped_branch_takes_no_round(asker, for_run, text, how, capped):
    refused = (_sent if how == "send" else _started)(text.format(first=_head(capped[0])[:10]), asker, for_run=for_run)
    assert refused is not None and "already took 3 rounds" in refused and "branch first" in refused
    assert "--for" not in refused or artifact_of(IDS[asker]) is None, "a maker's own count is not another's to take"


@pytest.mark.parametrize("for_run", [None, "helper"])
def test_a_round_its_coordinator_names_no_maker_for_counts_where_its_report_says_it_judged(for_run, capped):
    """Nothing in « review first again » says which branch it is for: it is taken, and known once its report is there."""
    first, other = capped
    assert _started("review first again", "lead", for_run=for_run) is None
    _spawned("rev2", parent="lead", for_run=for_run)
    _ends("rev2", f"FAIL: row 1.\nJUDGED: {_head(first)}")
    assert (_count("eng", first), _count("eng2", other)) == (4, 0)
    assert len(CriticRounds.here().spent("visual-critic", IDS[for_run or "lead"])) == (0 if for_run is None else 1)


def test_a_blind_panel_its_coordinator_names_no_maker_for_is_one_round_of_the_branch_it_judged(tmp_path):
    first = _worktree(tmp_path, "first")
    _commit(first, "one")
    for name in ("lead", "eng"):
        _run(name)
    for name in ("p1", "p2", "p3"):
        _spawned(name, parent="lead", for_run=None)
    for name in ("p1", "p2", "p3"):
        _ends(name, f"FAIL: row 1.\nJUDGED: {_head(first)}")
    assert _count("eng", first) == 1


@pytest.mark.parametrize("line", ["JUDGED: {other}", "", "JUDGED: {first}, {other}"])
def test_three_rounds_asked_on_a_branch_cap_it_whatever_their_reports_say_they_judged(line, tmp_path):
    """2026-12-28: five rounds asked on one branch, each report naming another branch's commit, counted none on it."""
    first, other = _worktree(tmp_path, "first"), _worktree(tmp_path, "other")
    _commit(first, "one")
    _commit(other, "two")
    for name in ("lead", "eng"):
        _run(name)
    said = f"FAIL: row 1.\n{line.format(first=_head(first), other=_head(other))}"
    _judging("eng", first, *((name, said) for name in ("p1", "p2", "p3")))
    assert _count("eng", first) == 3


@pytest.mark.parametrize("asker, for_run, how", [
    pytest.param("eng2", None, "send", id="its-maker-to-the-kept-critic"),   # 2026-12-28: refused on the rounds of the work that critic judged last
    pytest.param("eng2", None, "start", id="its-maker-starts-one"),
    pytest.param("lead", "eng2", "send", id="its-coordinator-to-the-kept-critic"),
    pytest.param("lead", "eng2", "start", id="its-coordinator-starts-one"),
])
def test_work_no_critic_judged_is_read_beside_a_capped_branch(asker, for_run, how, capped):
    first, other = capped
    text = f"Read {_head(other)[:10]}, as run 0badc0de2 left it."
    assert (_sent if how == "send" else _started)(text, asker, for_run=for_run) is None
    if how == "send":
        _next_turn("eng")   # its own next ask is no part of the round rev1 is still on
        assert (_count("eng", first), _count("eng2", other)) == (3, 1)


def test_a_commit_the_asking_branch_holds_names_no_other_work(capped, tmp_path):
    """Said to say what a slice stands on, or what it merged: the branch itself is what is judged, by its own rounds."""
    first, other = capped
    _git(other, "merge", "-q", "--no-ff", "-m", "take the first", "first")
    assert _started(f"Judge {_head(other)[:10]}, which took {_head(first)[:10]}.", "eng2") is None
    assert "on branch first" in (_started(f"Judge {_head(first)[:10]}.", "eng") or "taken")


@pytest.mark.parametrize("maker, how, wrote, counted", [
    ("eng2", "cut", "a-file", 0),            # another maker's work, on the capped branch, merging it or rebased on it
    ("eng2", "merged", "a-file", 0),
    ("eng2", "rebased", "a-file", 0),
    ("eng2", "cut", "nothing", 3),           # nothing of its own to read: the capped work under another name
    ("eng2", "merged", "nothing", 3),
    ("eng2", "cut", "an-empty-commit", 3),
    ("eng2", "merged", "an-empty-commit", 3),
    ("eng2", "cut", "a-merge-of-the-main-line", 3),
    ("eng", "cut", "a-file", 3),             # its own capped work, on a new branch
    ("eng", "merged", "a-file", 3),
    ("eng", "rebased", "a-file", 3),
    ("its-hand-off", "cut", "a-file", 3),
])
def test_a_branch_standing_on_a_capped_one_has_the_rounds_of_its_own_maker_s_commits(maker, how, wrote, counted, capped, tmp_path):
    """2026-12-28: a branch cut from another maker's inherited the three reads of that one's commits. A read of the stacked branch is its
    own alone, the branch under it taking it back included; no new branch gives the capped maker a round."""
    first, _ = capped
    name = "eng" if maker == "eng" else "eng2"
    assert maker != "its-hand-off" or relations.succeed(IDS["eng"], IDS["eng2"])
    stacked = _worktree(tmp_path, "stacked", *(("first",) if how == "cut" else ()))
    if how == "merged":
        _git(stacked, "merge", "-q", "--no-ff", "-m", "take the first", "first")
    if wrote == "a-file":
        _commit(stacked, "own")
    elif wrote == "an-empty-commit":
        _git(stacked, "commit", "-q", "--allow-empty", "-m", "start")
    elif wrote == "a-merge-of-the-main-line":
        _commit(tmp_path / "repository", "live")
        _git(stacked, "merge", "-q", "--no-ff", "-m", "take the main line", "line")
    if how == "rebased":
        _git(stacked, "rebase", "-q", "first")
    assert _count(name, stacked) == counted
    if counted == 0:
        _next_turn(name)
        _judging(name, stacked, ("p3", f"FAIL: row 1.\nJUDGED: {_head(stacked)}"))
        _commit(first, "later")
        _git(first, "merge", "-q", "--no-ff", "-m", "take the stacked one", "stacked")
        assert (_count(name, stacked), _count("eng", first)) == (1, 3)
