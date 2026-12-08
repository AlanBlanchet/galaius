"""The build pilot (`galaius.agents.catalog.pilot`, kind « build »): arm B is our role with the entry added, each build graded
on its page as it renders (`rendered`), a refused entry passed over without stopping the others, and a verdict refusing
only needs of its own kind."""

import json
from uuid import uuid4

import pytest

from galaius.agents.catalog import rendered
from galaius.agents.catalog.assessment import Assessor, Candidate, Judges, Store
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.pilot import Pilot, PilotResult, result_key

DEFECTS = ("the chip covers the state word on phones", "the e-mail is cut to a stub between 600 and 1024 px")
PROBE = "return {present: document.body.innerText.includes(MARK), said: 'read'};"


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setattr(Store, "root", tmp_path / "kept")
    folder = tmp_path / "kept" / "pilot" / "ui-build"
    folder.mkdir(parents=True)
    (spec := tmp_path / "spec.md").write_text("Build it")
    (bad := tmp_path / "bad.html").write_text("CHIP-OVER STUB")
    (good := tmp_path / "good.html").write_text("fine")
    probes = [{"defect": 0, "js": PROBE.replace("MARK", "'CHIP-OVER'")}, {"defect": 1, "js": PROBE.replace("MARK", "'STUB'")}]
    folder.joinpath("tasks.json").write_text(json.dumps([{"id": f"t{at}", "kind": "build", "task": "Build it", "files": [str(spec)], "key": list(DEFECTS),
                                                          "probes": probes, "bad": str(bad), "good": str(good)} for at in (1, 2, 3)]))
    # The page's text decides, as the real probes read it: no browser in a unit test.
    monkeypatch.setattr(rendered, "measure", lambda html, probes: [
        rendered.Measure(defect=probe.defect, present=("CHIP-OVER" if probe.defect == 0 else "STUB") in html, said="read") for probe in probes])
    return Pilot("ui-build", "app-engineer", Judges(()))


def run(pilot, entries, pages, refused=()):
    """Steps the pilot twice (start, then read and grade), arm `name` writing `pages[name]`; an entry in `refused` cannot start."""
    started: dict[str, str] = {}

    def spawn(arm, task, name):
        if any(arm.endswith(entry) for entry in refused):
            raise RuntimeError("below threshold for this task: C1 fit")
        started[f"run-{len(started)}"] = arm
        return f"run-{len(started) - 1}"

    kwargs = {"at_once": 20, "max_arms": 20, "spawn": spawn, "ended": lambda run: ("report", False), "built": lambda run, keep: pages[started[run]]}
    pilot.step(entries, **kwargs)
    return pilot.step(entries, **kwargs), started


def test_arm_b_is_our_role_with_the_entry_and_a_build_avoiding_more_defects_passes(pilot):
    (verdicts, _), started = run(pilot, [("e1", "d1")], {"role:app-engineer": "CHIP-OVER", "role:app-engineer+e1": "clean"})
    assert set(started.values()) == {"role:app-engineer", "role:app-engineer+e1"}
    result = verdicts[0]
    assert result.kind == "build" and result.verdict == "pass" and result.totals == (6, 3, 6)
    assert result.said() == "pilot PASS (ui-build: 6/6 defects avoided vs 3/6 of app-engineer)"
    assert all(grade.pairwise == "tie" for grade in result.grades) and "1: present, read" in result.measured["a-t1"]


def test_a_build_worse_past_the_noise_fails_naming_what_it_built_in(pilot):
    (verdicts, _), _ = run(pilot, [("e1", "d1")], {"role:app-engineer": "clean", "role:app-engineer+e1": "CHIP-OVER STUB"})
    assert verdicts[0].verdict == "fail" and verdicts[0].reasons[0].startswith("avoided 0 known defects of 6 against 6 for app-engineer")
    assert "built in where app-engineer did not: t1: « the chip covers" in verdicts[0].reasons[0]


def test_an_entry_refused_for_the_task_is_passed_over_and_the_others_go_on(pilot):
    (verdicts, notes), started = run(pilot, [("e1", "d1"), ("e2", "d2")], {"role:app-engineer": "STUB", "role:app-engineer+e2": "clean"}, refused=("e1",))
    assert [verdict.entry for verdict in verdicts] == ["e2"] and "role:app-engineer+e1" not in started.values()
    assert any(note.startswith("role:app-engineer+e1: passed over") for note in notes)


def test_a_probe_that_cannot_tell_the_bad_page_from_the_good_leaves_the_task_unmeasured(pilot, tmp_path):
    (tmp_path / "bad.html").write_text("CHIP-OVER")   # the bad page lost its stub: probe 2 cannot be trusted
    (verdicts, _), _ = run(pilot, [("e1", "d1")], {"role:app-engineer": "CHIP-OVER STUB", "role:app-engineer+e1": "clean"})
    assert verdicts[0].verdict == "even" and "the bad page avoids defect 2" in verdicts[0].reasons[0]


def verdict(kind: str, digest: str) -> PilotResult:
    return PilotResult(domain="ui" if kind == "review" else "ui-build", entry="e", digest=digest, role="visual-critic", verdict="fail", noisy=True,
                       grades=(), arms={}, judges="j", reasons=("named 3 known defects of 9 against 6",), words=("ui", "frontend", "design", "page"),
                       scope="a web or app screen as a user sees it", kind=kind)


@pytest.mark.parametrize(("kind", "need", "refused"), [
    ("review", "frontend design", False),                         # a build need: a review FAIL says nothing of it
    ("review", "design and build the settings page", False),
    ("review", "UI review of the settings page", True),
    ("review", "review and fix the page's spacing", True),        # both kinds: in part a review
    ("build", "build the settings page UI", True),
    ("build", "UI review of the settings page", False),
])
def test_a_verdict_refuses_only_needs_of_its_own_kind(tmp_path, monkeypatch, kind, need, refused):
    monkeypatch.setattr(Store, "root", tmp_path)
    body = "Its text"
    digest = Candidate(key="e1", title="t", body=body).digest
    Store().write(result_key("ui", digest), verdict(kind, digest).model_dump(mode="json"))
    assert Assessor(Judges(())).assess(need, [Candidate(key="e1", title="t", body=body)])[0].refused is refused


def test_our_role_with_an_entry_keeps_the_role_first_and_names_the_entry():
    role = CommunityAgent(entry=uuid4(), kind="agent", title="app-engineer (built-in)", author="galaius", instructions="Build well.",
                          digest="0" * 64, nonce="n1")
    entry = CommunityAgent(entry=uuid4(), kind="skill", title="Frontend design", author="anthropics", licence="Apache-2.0",
                           origin_url="https://github.com/o/r/blob/abc/SKILL.md", instructions="Pick a bold direction. n2", digest="1" * 64, nonce="n2")
    both = role.adding(entry)
    assert both.instructions.startswith("Build well.\n\n## A skill you may use (Frontend design, https://github.com/o/r/blob/abc/SKILL.md)")
    assert both.instructions.endswith("Pick a bold direction. ") and both.entry == entry.entry and both.licence == "Apache-2.0"
    assert both.title == "app-engineer (built-in) + Frontend design" and both.digest != role.digest


def test_a_page_is_measured_in_chromium_with_nothing_reachable_but_itself():
    import socket

    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    listening.listen()
    listening.settimeout(0.1)
    port = listening.getsockname()[1]
    page = f"""<!doctype html><button data-pilot="mine" style="height:30px">C'était moi</button>
    <script>fetch("https://example.org/").then(() => document.title = "reached", () => document.title = "blocked");
    new WebSocket("ws://127.0.0.1:{port}/ws")</script>"""
    probe = rendered.Probe(defect=0, js="""await wait(300); const r = box($("mine"));
        return {present: r.height < 44, said: `${Math.round(r.height)} px, ${document.title}`};""", widths=(360,))
    found = rendered.measure(page, [probe])
    assert found[0].present and found[0].said == "360 px: 30 px, blocked"
    reached = []   # the page's WebSocket never reached this PC's port; a running galaius of this PC probing it for MCP
    try:           # (`galaius.mcp.found.TRANSPORTS`) is no request of the page's
        while True:
            connection, _ = listening.accept()
            connection.settimeout(1.0)
            with connection:
                request = connection.recv(4096)
            if request.split(b" ")[1:2] not in ([b"/mcp"], [b"/sse"]):
                reached.append(request[:60])
    except TimeoutError:
        pass
    listening.close()
    assert reached == []


def test_an_arm_ended_with_no_report_waits_its_quiet_time_and_an_unread_record_is_still_at_work(monkeypatch):
    import time
    from types import SimpleNamespace

    from galaius.agents import registry as reg
    from galaius.agents.catalog import pilot as module
    from galaius.agents.turns import handback

    runs = {"r": SimpleNamespace(finished_at=time.time() - 60)}
    said = {"r": ""}
    monkeypatch.setattr(reg, "get_run", lambda run_id: runs.get(run_id))
    monkeypatch.setattr(handback.Report, "of", classmethod(lambda cls, run: SimpleNamespace(pending=False, text=said["r"])))
    assert module.arm_ended("r") is None                                   # its first turn ended on a progress line: it may go on
    monkeypatch.setattr(module.time, "sleep", lambda seconds: runs.setdefault("late", runs["r"]))
    assert module.arm_ended("late") is None                                # a record being rewritten reads as none for a moment
    assert module.arm_ended("gone") == ("", True)                          # still none when read again: it failed
    said["r"] = "Built it."
    assert module.arm_ended("r") == ("Built it.", False)
    said["r"], runs["r"].finished_at = "", time.time() - module.QUIET_S - 1
    assert module.arm_ended("r") == ("", True)                             # quiet past its time: it failed
