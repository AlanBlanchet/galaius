"""An agent already in the conversation takes the next task, and a new one starts for a reason read from the records. Owner 2026-12-27:
« you made multiple instances of agents, instead of re-using them (for the ones we can call multiple times !). Whereas we should re-use
conversations as much as possible »."""

import uuid

import pytest

from galaius.agents import registry as reg, spawn_line
from galaius.agents.policy import Policy
from galaius.agents.spawn_line import Continued, Spawn
from galaius.agents.transport.events import AgentEvent
from galaius.agents.turns.subject import subject
from galaius_core import AgentRelation, AgentRevisionRef
from tests.support import register_run

LEAD, REVIEWER, MAKER = (str(uuid.UUID(int=n << 96 | 0xA)) for n in (0x1A2B3C41, 0x1A2B3C42, 0x1A2B3C43))
REVISION = AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))


@pytest.fixture
def work(tmp_path):
    """A project whose lines of work stand side by side: the main checkout, a submodule, two linked worktrees."""
    for name, marker in (("app-shop", "gitdir: /r/.git/worktrees/app-shop"), ("app-mail", "gitdir: /r/.git/worktrees/app-mail"), ("lib", "gitdir: ../.git/modules/lib")):
        (tmp_path / "lines" / name).mkdir(parents=True)
        (tmp_path / "lines" / name / ".git").write_text(marker)
        (tmp_path / "lines" / name / "a.py").write_text("")
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "brief.md").write_text("Judge lines/app-shop/a.py at 5f3c2b1a9.")
    return tmp_path


@pytest.mark.parametrize(("text", "named"), [
    ("Fix {root}/lines/app-shop/a.py", {"app-shop"}),
    ("Fix lines/app-shop/a.py, and lines/app-mail.", {"app-shop", "app-mail"}),
    ("Work in lines/app-next/src (make it)", {"app-next"}),               # not there yet, or removed since
    ("See lines/lib/a.py and notes/brief.txt", set()),                    # what every task reads is no subject
    ("Your findings of run 1a2b3c42 on 5f3c2b1a9d0e", {"1a2b3c42", "5f3c2b1a"}),
    ("Brief: notes/brief.md", {"app-shop", "5f3c2b1a"}),
    ("On 20261227 the defaced page was added", {"20261227"}),             # a date reads as a commit
    ("Make it nicer", set()),
])
def test_what_a_task_is_about(work, text, named):
    assert subject([text.format(root=work)], work, notes=True) == named


def test_what_the_whole_conversation_names_is_no_subject(work):
    assert subject([f"Brief of {LEAD}: 5f3c2b1a"], work, but=[LEAD]) == {"5f3c2b1a"}


@pytest.fixture
def hand(monkeypatch, work):
    """Hands `task` to role `role`, an idle one of it having done `did` (an earlier task) and `opened` (what its calls touched)."""
    def handed(role: str, did: str, task: str, *, opened: str = "", callers: str = "one", **asked):
        relations = {each: (AgentRelation(callees="many", callers=callers),) for each in ("reviewer", "maker")}
        monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agents={"reviewer": "m", "maker": "m"}, providers={"claude": True}, defaults={"touch": "read_only"},
                                                                      relations=relations, departments={"reviewer": "quality", "maker": "engineering"}))
        monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, REVISION))
        monkeypatch.setattr(spawn_line.messaging, "deliver_message",
                            lambda run_id, text, **_: spawn_line.messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q"))
        monkeypatch.setattr(spawn_line.messaging, "wait_for_start", lambda delivery: None)
        there = {"reviewer": REVIEWER, "maker": MAKER}[role]
        for run_id, fields in ((LEAD, dict(agent="main", parent_run_id=None)), (there, dict(agent=role, parent_run_id=LEAD, model="m", agent_ref=REVISION, permission_mode="read_only", task=did))):
            run = register_run(run_id=run_id, session_id="s1", cwd=str(work), **fields)
            reg.finish(run_id, exit_code=0, first=0, expected_pid=run.pid, expected_lifecycle_token=run.lifecycle_token)
        monkeypatch.setattr(reg, "events_from", lambda run_id, first: [AgentEvent(kind="tool", tool="Read", tool_input=opened)])
        return Spawn(task=task, cwd=str(work), agent=role, parent_run_id=LEAD, session_id="s1", **asked).hand_over()
    return handed


SHOP, MAIL, NONE = "Judge lines/app-shop/a.py", "Judge lines/app-mail/a.py", "Do the next thing"


@pytest.mark.parametrize(("role", "did", "task", "asked", "taken", "why"), [
    ("reviewer", SHOP, "Second read of lines/app-shop", {}, True, None),
    ("reviewer", SHOP, "Second read of lines/app-shop", {"fresh": True}, True, "it has worked on app-shop"),
    ("reviewer", SHOP, f"Your findings of run {REVIEWER[:8]} are fixed", {}, True, None),
    ("reviewer", SHOP, "Brief: notes/brief.md", {"fresh": True}, True, "it has worked on app-shop"),
    ("reviewer", SHOP, MAIL, {}, False, "has not read this work (app-mail)"),
    ("reviewer", SHOP, NONE, {}, False, "has not read this work (none named)"),
    ("reviewer", SHOP, MAIL, {"callers": "many"}, True, None),          # its relation says one of them serves every caller
    ("reviewer", SHOP, MAIL, {"callers": "many", "fresh": True}, False, "has not read this work (app-mail)"),
    ("maker", SHOP, MAIL, {}, True, None),
    ("maker", SHOP, MAIL, {"fresh": True}, False, "worked on other files than this task's (app-mail)"),
    ("maker", SHOP, SHOP, {"fresh": True}, True, "it has worked on app-shop"),
    ("maker", SHOP, NONE, {"fresh": True}, True, "the task names no other work"),
    ("maker", NONE, MAIL, {"fresh": True, "opened": "sed -i s/a/b/ lines/app-mail/a.py"}, True, "it has worked on app-mail"),
])
def test_the_agent_there_takes_the_task_unless_a_reason_read_here_says_a_new_one(hand, role, did, task, asked, taken, why):
    there = {"reviewer": REVIEWER, "maker": MAKER}[role]
    handover = hand(role, did, task, **asked)
    assert isinstance(handover, Continued) is taken
    if taken:
        said = handover.sentence()
        assert there in said and ("Not started fresh" in said) == bool(asked.get("fresh")) and (why is None or why in said)
        assert "keeps one run" not in said
    else:
        assert f"{there[:8]} {why}" in handover.why


def test_why_a_new_one_started_is_kept_on_its_record():
    run = register_run(run_id=MAKER, agent="maker", beside="maker already here, not continued: 1a2b3c42 is at work")
    assert reg.get_run(run.run_id).beside.endswith("is at work")
    assert "beside" not in Spawn.NOT_RUN_ARGUMENTS and "beside" in Spawn.model_fields


@pytest.mark.parametrize(("full", "helper", "taken"), [(True, False, False), (False, False, True), (True, True, True)], ids=["its context full", "with room", "asking a helper"])
def test_an_agent_whose_context_is_full_hands_its_work_to_a_new_one_not_to_an_idle_one(hand, monkeypatch, work, full, helper, taken):
    """What it owed and what is sent to it follow the run that takes over (`Spawn.taking_over`): a task given to another moves neither."""
    caller = register_run(run_id=REVIEWER, agent="maker", session_id="s1", cwd=str(work))
    monkeypatch.setattr(spawn_line.relations, "outgrown", lambda run: full and run.run_id == caller.run_id)
    hand("maker", SHOP, SHOP)
    spawn = Spawn(task="Go on with it", cwd=str(work), agent="maker", parent_run_id=caller.run_id, session_id="s1", helper=helper)
    monkeypatch.setattr(spawn_line.Spawn, "_conversation", lambda self, role: [reg.get_run(MAKER)])
    assert isinstance(spawn.hand_over(), Continued) is taken
