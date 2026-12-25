"""Delivering a message to a running agent.

Two surfaces send messages — the `agent_send` MCP tool (an agent addressing a teammate) and the
CLI (`galaius agents send`, which is how the VS Code panel lets the OPERATOR join in). They must
agree on every refusal, so the checks live here once rather than being written twice and drifting.
"""

import asyncio
import base64
import json
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from galaius_core import OWNER_MAKER, file_key

from galaius.agents import messaging

from galaius.agents.limits import walk
from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.providers import PermissionMode
from tests.support import ScriptedProvider, install_provider, register_run, use_policy


def test_an_unknown_run_id_says_how_to_find_the_real_ones():
    error = messaging.check_deliverable("nope")[1]
    assert error and "nope" in error and "agent_list" in error


def test_it_refuses_to_type_into_one_of_the_users_own_editor_sessions(monkeypatch):
    """A foreign run is a session the user is driving — galaius watches it, never types in it.
    It has no stored record: only the provider's own session listing knows it."""
    monkeypatch.setattr(reg, "foreign_runs", lambda: [_Foreign()])
    error = messaging.check_deliverable("r1")[1]
    assert error and "must not type into it" in error


class _Foreign:
    run_id, name, provider, foreign, cwd = "r1", "my editor", "claude", True, "."


def test_a_provider_that_cannot_resume_is_refused_with_the_alternative(monkeypatch):
    """Without resume the message would arrive with no context, which is worse than refusing."""
    register_run("r1", name="reviewer", provider="codex", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")

    class _NoResume:
        can_resume = False

    monkeypatch.setattr(messaging, "provider_for", lambda name: _NoResume())
    error = messaging.check_deliverable("r1")[1]
    assert error and "agent_spawn" in error


def test_a_deliverable_run_returns_no_error(monkeypatch):
    register_run("r1", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")

    class _Ok:
        can_resume = True

    monkeypatch.setattr(messaging, "provider_for", lambda name: _Ok())
    run, error = messaging.check_deliverable("r1")
    assert error is None and run.run_id == "r1"


# ── Cross-session delivery: a run id is not a bearer token ─────────────────────────────────
# `run_agent` already refuses a spawn whose parent's owning conversation is unrecorded (#server
# revision guard); `agent_send` had no equivalent — any caller that already held a run id, however
# it got it, could resume ANY known run regardless of which conversation started either side.


def test_it_refuses_to_message_a_run_recorded_in_a_different_session(monkeypatch):
    register_run("sender", name="me", provider="claude", task="t", pid=1, session_id="conversation-a")
    register_run("r1", name="reviewer", provider="claude", task="t", pid=1234, agent="tester",
                provider_session_id="vendor-r1", session_id="conversation-b")

    class _Ok:
        can_resume = True

    monkeypatch.setattr(messaging, "provider_for", lambda name: _Ok())
    run, error = messaging.check_deliverable("r1", sender="sender")
    assert run is None and error and "different session" in error


def test_same_session_delivery_is_allowed(monkeypatch):
    register_run("sender", name="me", provider="claude", task="t", pid=1, session_id="conversation-a")
    register_run("r1", name="reviewer", provider="claude", task="t", pid=1234, agent="tester",
                provider_session_id="vendor-r1", session_id="conversation-a")

    class _Ok:
        can_resume = True

    monkeypatch.setattr(messaging, "provider_for", lambda name: _Ok())
    run, error = messaging.check_deliverable("r1", sender="sender")
    assert error is None and run.run_id == "r1"


def test_unknown_session_ownership_on_either_side_is_never_treated_as_a_mismatch(monkeypatch):
    """The operator (CLI/panel) has no recorded run of its own, and an old run predating session
    tracking has none either — unknown must never be read as a refusal, only a genuine conflict."""
    register_run("r1", name="reviewer", provider="claude", task="t", pid=1234, agent="tester",
                provider_session_id="vendor-r1", session_id="conversation-a")

    class _Ok:
        can_resume = True

    monkeypatch.setattr(messaging, "provider_for", lambda name: _Ok())
    run, error = messaging.check_deliverable("r1", sender="operator")
    assert error is None and run.run_id == "r1"


# ── One conversation on several surfaces: editor → web → editor, a hand-off ─────────────────
# 2026-12-09: an editor conversation he continued from the web ran as a copy recorded under the PC's web session; the
# agents it had spawned in the editor (recorded under the editor's session) were "a different session" to it, and their
# reports could not reach it. One conversation keeps its agents wherever he continues it; another one stays refused.


class _Resumable:
    can_resume = True


def _copy_of(editor_session: str, run_id: str = "copy", **rest) -> reg.AgentRun:
    """A conversation continued from the web: recorded under the PC's web session, continuing `editor_session`."""
    register_run(run_id, name="Editor conversation", provider="claude", task="t", pid=1, session_id="web-pc",
                 provider_session_id=run_id, **rest)
    reg.mark_continues(run_id, editor_session)
    return reg.get_run(run_id)


def test_a_conversation_continued_from_the_web_messages_its_editor_agents_and_hears_them(monkeypatch):
    monkeypatch.setattr(messaging, "provider_for", lambda name: _Resumable())
    _copy_of("editor-a")
    register_run("child", name="app-engineer", provider="claude", task="t", pid=1, agent="tester", provider_session_id="child", session_id="editor-a")
    run, error = messaging.check_deliverable("child", sender="copy")
    assert error is None and run.run_id == "child"
    run, error = messaging.check_deliverable("copy", sender="child", policed=False)   # its report back
    assert error is None and run.run_id == "copy"


def test_a_continued_conversation_still_cannot_reach_another_conversation(monkeypatch):
    monkeypatch.setattr(messaging, "provider_for", lambda name: _Resumable())
    _copy_of("editor-a")
    register_run("elsewhere", name="tester", provider="claude", task="t", pid=1, agent="tester", provider_session_id="elsewhere", session_id="editor-b")
    register_run("child", name="app-engineer", provider="claude", task="t", pid=1, agent="tester", provider_session_id="child", session_id="editor-a")
    register_run("web-other", name="tester", provider="claude", task="t", pid=1, agent="tester", provider_session_id="web-other", session_id="web-pc")
    register_run("web-elsewhere", name="tester", provider="claude", task="t", pid=1, agent="tester", provider_session_id="web-elsewhere", session_id="web-other-pc")
    for recipient, sender in (("elsewhere", "copy"), ("web-elsewhere", "copy"), ("child", "web-other"), ("web-other", "child"), ("copy", "elsewhere")):
        run, error = messaging.check_deliverable(recipient, sender=sender, policed=False)
        assert run is None and "different session" in error, (recipient, sender)


def test_a_web_conversation_resumed_in_the_editor_keeps_the_agents_spawned_there(monkeypatch):
    """The editor that resumes web run `w` records its spawns under `w`'s vendor session."""
    monkeypatch.setattr(messaging, "provider_for", lambda name: _Resumable())
    register_run("w", name="main", provider="claude", task="t", pid=1, agent="tester", provider_session_id="w-vendor", session_id="web-pc")
    register_run("spawned", name="tester", provider="claude", task="t", pid=1, agent="tester", provider_session_id="spawned", session_id="w-vendor")
    register_run("stranger", name="tester", provider="claude", task="t", pid=1, agent="tester", provider_session_id="stranger", session_id="x-vendor")
    assert messaging.check_deliverable("spawned", sender="w")[1] is None
    assert messaging.check_deliverable("w", sender="spawned")[1] is None
    assert "different session" in messaging.check_deliverable("stranger", sender="w")[1]


def test_a_run_taking_over_a_continued_conversation_keeps_its_editor_agents(monkeypatch):
    from galaius.agents.catalog import relations
    monkeypatch.setattr(messaging, "provider_for", lambda name: _Resumable())
    _copy_of("editor-a")
    register_run("successor", name="main", provider="claude", task="t", pid=1, agent="tester", provider_session_id="successor", session_id="web-pc")
    register_run("child", name="app-engineer", provider="claude", task="t", pid=1, agent="tester", provider_session_id="child", session_id="editor-a")
    assert relations.succeed("copy", "successor", cross_project=True)
    assert reg.get_run("successor").continues_session == "editor-a"
    assert messaging.check_deliverable("child", sender="successor")[1] is None


def test_an_agents_report_to_a_continued_conversation_is_one_of_its_turns(monkeypatch):
    """The copy has no role, so a policed turn was refused (« no named agent role »): an agent's message or report opens
    one of its own turns, as his do, opened by who wrote it; a run with a role keeps its policed turn."""
    monkeypatch.setattr(messaging, "provider_for", lambda name: _Resumable())
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    copy = _copy_of("editor-a")
    register_run("child", name="app-engineer", provider="claude", task="t", pid=1, agent="tester", provider_session_id="child", session_id="editor-a")
    report = agent_queue.MessageTurn(reports=("child",))
    taken = agent_queue.EditorTurn.taking(report, copy)
    assert isinstance(taken, agent_queue.EditorTurn) and not taken.policed and taken.reports == ("child",)
    assert agent_queue.EditorTurn.taking(report, reg.get_run("child")) is report
    delivery = messaging.queue_message("copy", "## app-engineer child — done\nshipped", sender="child", turn=report)
    assert delivery.state == "queued", delivery.text
    item = agent_queue.items_seen("copy")[-1]
    assert isinstance(item.turn, agent_queue.EditorTurn)
    prompt = item.turn.prompt(reg.get_run("copy"), item.message_id)
    assert prompt.endswith("shipped") and not prompt.startswith("## app-engineer")


# ── Run ids: what the tool PRINTS must be what it ACCEPTS ───────────────────────────────────
# `galaius agents list` shows 8-character ids, and every command that takes one demanded the full
# uuid — so copying an id straight off the tool's own output failed with "no agent run". The panel
# passes full ids, but a human reading the list cannot.


def test_a_unique_prefix_resolves_to_the_full_id():
    register_run("abcd1234-0000-0000-0000-000000000000", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    assert reg.resolve_run_id("abcd1234") == "abcd1234-0000-0000-0000-000000000000"


def test_an_exact_id_still_resolves_to_itself():
    register_run("abcd1234-0000-0000-0000-000000000000", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    full = "abcd1234-0000-0000-0000-000000000000"
    assert reg.resolve_run_id(full) == full


def test_an_ambiguous_prefix_resolves_to_nothing_rather_than_guessing():
    """Picking one at random could stop or message the WRONG agent — refuse instead."""
    register_run("abcd1111-0000-0000-0000-000000000000", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    register_run("abcd2222-0000-0000-0000-000000000000", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    assert reg.resolve_run_id("abcd") is None


def test_an_unknown_prefix_resolves_to_nothing():
    assert reg.resolve_run_id("zzzz") is None


def test_resolving_a_stored_prefix_never_derives_the_whole_history(monkeypatch):
    """Deriving every run re-parses every transcript: at 1.4 GB of history `agents send` sat for
    minutes before queuing a single message. A prefix naming a stored record is a filename lookup."""
    register_run("abcd1234-0000-0000-0000-000000000000", name="reviewer", provider="codex", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    monkeypatch.setattr(reg, "list_runs", lambda **_: pytest.fail("delivery derived every run"))
    monkeypatch.setattr(messaging, "provider_for", lambda name: type("_Ok", (), {"can_resume": True})())
    assert reg.resolve_run_id("abcd1234") == "abcd1234-0000-0000-0000-000000000000"
    run, error = messaging.check_deliverable("abcd1234")
    assert error is None and run.run_id == "abcd1234-0000-0000-0000-000000000000"


def test_delivery_accepts_the_id_the_list_printed(monkeypatch):
    register_run("abcd1234-0000-0000-0000-000000000000", name="reviewer", provider="claude", task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")

    class _Ok:
        can_resume = True

    monkeypatch.setattr(messaging, "provider_for", lambda name: _Ok())
    run, error = messaging.check_deliverable("abcd1234")
    assert error is None and run.run_id.startswith("abcd1234")


class _DeliveryProvider(ScriptedProvider):
    """The delivery side of the shared scripted provider: it records the queue/resume argv it was
    asked for instead of running one."""

    name = "fake"
    can_resume = True
    can_queue = True
    calls: list = []

    def validate_tool_policy(self, allowed_tools, denied_tools, *, coarse_accepted=False):
        assert not allowed_tools and not denied_tools

    def valid_definition(self, agent):
        return True

    def definition_path(self, agent):
        return None

    def discover(self):
        return []

    def permission_modes(self):
        return [PermissionMode("workspace-write", "write", "write")]

    def resume_command(self, session_id, message, **kwargs):
        self.calls.append(("resume", session_id, message, kwargs))
        return ["fake", "resume", session_id, message]


class _ResumeProvider(_DeliveryProvider):
    name = "resume-fake"
    can_queue = False
    script = (
        "import json,sys,time\n"
        "print(json.dumps({'type':'assistant','session_id':'vendor-thread',"
        "'message':{'content':[{'type':'text','text':'resumed reply'}]}}), flush=True)\n"
        "print(json.dumps({'type':'result','is_error':False,'stop_reason':'end_turn',"
        "'session_id':'vendor-thread'}), flush=True)\n"
    )

    def resume_command(self, session_id, message, **kwargs):
        self.calls.append(("resume", session_id, message, kwargs))
        return [sys.executable, "-c", self.script]

def _continuation_policy(monkeypatch):
    provider = _DeliveryProvider()
    provider.calls = []
    install_provider(monkeypatch, provider)
    use_policy(monkeypatch, messaging, agents={"tester": "fresh-model"},
               reasoning={"tester": "high"}, providers={"fake": True})
    return provider


def _resume_policy(monkeypatch):
    use_policy(monkeypatch, messaging, agents={"tester": "fresh-model"},
               reasoning={"tester": "high"}, providers={"resume-fake": True})


def test_delivery_queues_against_vendor_session_not_galaius_id(monkeypatch):
    from galaius.agents import agent_queue
    provider = _continuation_policy(monkeypatch)
    register_run("galaius-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("galaius-run", "ping", sender="operator")

    assert delivery.state == "queued" and delivery.queue_id
    assert provider.calls == []
    assert agent_queue.items("galaius-run")[0].message_id


def test_a_message_its_dispatcher_refused_is_cancelled_never_left_to_run_later(monkeypatch):
    """The caller is told it failed: a pending item would still run once any dispatcher starts (a spawn
    falling through to a new run would then do the task twice)."""
    from galaius.agents import agent_queue
    _continuation_policy(monkeypatch)
    register_run("galaius-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("no scope")))

    delivery = messaging.deliver_message("galaius-run", "ping", sender="operator")

    assert delivery.state == "error" and "no scope" in delivery.text
    assert [item.state for item in agent_queue.items("galaius-run")] == ["cancelled"]


def test_a_message_only_for_an_idle_run_is_refused_when_one_waits_already(monkeypatch):
    from galaius.agents import agent_queue
    _continuation_policy(monkeypatch)
    register_run("galaius-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    assert messaging.deliver_message("galaius-run", "first", sender="operator").state == "queued"

    delivery = messaging.deliver_message("galaius-run", "second", sender="operator", only_if_idle=True)

    assert delivery.state == "error" and "busy" in delivery.text
    assert len(agent_queue.items("galaius-run")) == 1


def test_peer_message_carries_registry_model_context_without_inventing_capability(monkeypatch):
    _continuation_policy(monkeypatch)
    register_run("recipient", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    reg.register(
        run_id="sender", pid=None, provider="fake", name="source reviewer", agent="tester",
        model="fixture/reviewer", requested_criterion="aa.intelligence >= 35", reasoning="low",
    )
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("recipient", "Verified files are attached.", sender="sender")
    queued = agent_queue.items("recipient")[0]
    message = reg.message_for("recipient", queued.message_id)

    assert delivery.state == "queued"
    header = json.loads(message.text.splitlines()[1])
    assert header["model"] == "fixture/reviewer"
    assert header["reasoning"] == "low"
    assert header["requested_criterion"] == "aa.intelligence >= 35"
    assert header["benchmark_evidence"].startswith("not recorded")
    assert message.text.endswith("Verified files are attached.")


def test_stopped_delivery_resumes_with_fresh_policy_and_tracks_new_pid(monkeypatch):
    from galaius.agents import agent_queue
    provider = _continuation_policy(monkeypatch)
    register_run("galaius-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(reg, "_discover_foreign", lambda: [])

    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    delivery = messaging.deliver_message("galaius-run", "continue", sender="operator")

    assert delivery.state == "queued" and delivery.queue_id
    assert provider.calls == []
    tracked = reg.get_run("galaius-run")
    assert tracked is not None and tracked.pid == 1234


# ── A crashed or finished run resumes exactly like a stopped one ───────────────────────────
# `galaius agents send` never checked "running" — the dispatcher only asks whether the recorded
# pid is ALIVE (`_active`). A machine restart kills the pid without ever calling `finish()`, so a
# genuinely crashed run's on-disk record is indistinguishable from `status="running"` until
# something re-derives it; a normally finished run's `status="done"` is exactly the same shape the
# dispatcher already re-activates. Both are exercised here through a REAL child process
# (`_ResumeProvider`), not a call-recording double, so the whole
# spawn → persist → classify-the-reply path runs, not just argv construction.


@pytest.mark.parametrize("recorded_status,exit_code", [("running", None), ("done", 0), ("crashed", None)])
def test_a_crashed_or_finished_run_resumes_with_full_context(monkeypatch, recorded_status, exit_code):
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=99999,
                agent="tester", provider_session_id="vendor-thread")
    # A dead pid the supervisor never reaped — the exact shape a machine restart leaves behind:
    # no `finish()` ever ran, so `exit_code` stays whatever it last was, and `status` is whatever
    # was last written, never derived fresh unless something calls `_derive`.
    reg._merge_record_locked("r1", {"status": recorded_status, "exit_code": exit_code})
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "keep going", sender="operator")
    agent_queue.dispatch("r1")
    reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied" and "resumed reply" in reply
    assert reg.get_run("r1").status == "done"


@pytest.mark.parametrize("sender,status,counted", [
    (reg.PERSON_SENDER, "failed", 1), (reg.CUT_RESUME_SENDER, "failed", 0), (reg.PERSON_SENDER, "done", 0),
])
def test_only_a_persons_message_to_a_run_that_needed_him_counts_as_his_resume_and_once_per_ending(monkeypatch, sender, status, counted):
    _continuation_policy(monkeypatch)
    register_run("hand-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    reg._merge_record_locked("hand-run", {"status": status, "exit_code": 0 if status == "done" else 1, "finished_at": time.time() - 5})
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    for _ in range(2):  # a second message before its turn begins answers the same ending
        assert messaging.queue_message("hand-run", "continue", sender=sender).state == "queued"
    assert reg.get_run("hand-run").hand_resumes == counted


def test_a_vendor_session_that_no_longer_exists_fails_with_its_own_message_not_silently(monkeypatch):
    """The provider's own refusal (an expired/deleted vendor session, an unknown id) must reach
    the caller as a named failure — never swallowed, never reported as a successful reply."""
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    provider.script = "import sys; sys.stderr.write('Error: no conversation found for that id\\n'); sys.exit(1)"
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=99999,
                agent="tester", provider_session_id="vendor-thread-long-gone")
    reg._merge_record_locked("r1", {"status": "crashed", "exit_code": None})
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "keep going", sender="operator")
    agent_queue.dispatch("r1")
    reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "error" and "1" in reply
    assert reg.get_run("r1").status == "failed"


# ── A resumed turn re-resolves against the policy AND the cooldown memory ──────────────────
# "the resumed turn launched on that same dead model and died immediately with 'reached your
# Fable limit'" — a fresh spawn passes a quota-cooled candidate over BEFORE it ever runs
# (`run_agent`'s own `cooled` filter); resume replayed `run.model` untouched instead. Fixed by
# routing continuation through `resume_model`, which walks the SAME ranked list
# scoped to the run's own provider (a vendor session cannot switch CLI mid-conversation) and
# skips anything `quota.blocked_until` still remembers.


class _FixtureCatalogProvider(_ResumeProvider):
    """Runs models from a throwaway `fixture` catalog instead of any real vendor's, so the test
    controls exactly which candidate ranks first without touching the real bundled catalog."""

    native_providers = frozenset({"fixture"})


def _cooldown_policy(monkeypatch):
    use_policy(monkeypatch, messaging, agents={"tester": "cap.llm"},
               reasoning={"tester": "high"}, providers={"resume-fake": True})


def test_a_resumed_turn_skips_a_cooled_model_and_uses_the_next_ranked_one(monkeypatch):
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota
    from galaius.models.capability import ModelCapability
    from tests.support import catalog_of, model as fixture_model

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _cooldown_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=99999,
                agent="tester", provider_session_id="vendor-thread", model="fable")
    reg._merge_record_locked("r1", {"status": "crashed", "exit_code": None})
    # Sent by a PEER RUN, not by him: his own message to a cut run is his « Continuer » and asks
    # the vendor again whatever this PC remembers (`AgentRun.prepare_continue`), so only an agent's
    # message is still answered from the cooldown memory this test is about.
    register_run("r2", name="peer", provider="resume-fake", task="t", pid=99998, agent="tester",
                 provider_session_id="other-thread", model="fable")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    with catalog_of(
        fixture_model("fable", provider="fixture", caps={ModelCapability.LLM}, input_cost=0.1, output_cost=0.1),
        fixture_model("opus", provider="fixture", caps={ModelCapability.LLM}, input_cost=5.0, output_cost=5.0),
    ):
        # "fable" is the cheaper, normally-preferred candidate for "cap.llm" — exactly the
        # dead-model-gets-replayed shape from the bug report.
        quota.record_refusal("resume-fake", "fable")
        delivery = messaging.deliver_message("r1", "keep going", sender="r2")
        agent_queue.dispatch("r1")
        reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied" and "resumed reply" in reply
    resume_calls = [call for call in provider.calls if call[0] == "resume"]
    assert resume_calls[-1][3]["model"] == "opus"


def test_a_resumed_turn_asks_the_vendor_when_every_candidate_for_its_provider_is_cooled(monkeypatch):
    """Every model this session's provider can run is cooled: the turn is NEVER refused here (owner 2026-11-20: « The
    harness should never dissalow if i have any form of usage »). The note is a forecast, so the vendor is asked
    about the model whose note ends first — still the same provider (a vendor session cannot switch CLI mid-conversation)."""
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota
    from galaius.models.capability import ModelCapability
    from tests.support import catalog_of, model as fixture_model

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _cooldown_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=99999,
                agent="tester", provider_session_id="vendor-thread", model="fable")
    reg._merge_record_locked("r1", {"status": "crashed", "exit_code": None})
    register_run("r2", name="peer", provider="resume-fake", task="t", pid=99998, agent="tester",
                 provider_session_id="other-thread", model="fable")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    with catalog_of(
        fixture_model("fable", provider="fixture", caps={ModelCapability.LLM}, input_cost=0.1, output_cost=0.1),
        fixture_model("opus", provider="fixture", caps={ModelCapability.LLM}, input_cost=5.0, output_cost=5.0),
    ):
        quota.record_refusal("resume-fake", "fable", now=time.time() - 600)
        quota.record_refusal("resume-fake", "opus")
        delivery = messaging.deliver_message("r1", "keep going", sender="r2")
        agent_queue.dispatch("r1")
        asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied"
    assert [call for call in provider.calls if call[0] == "resume"][-1][3]["model"] == "fable"


def test_delivery_is_a_validated_model_not_a_dataclass():
    from dataclasses import is_dataclass
    from pydantic import BaseModel

    delivery = messaging.Delivery(state="queued", text="queued", run_id="r1")
    assert isinstance(delivery, BaseModel)
    assert not is_dataclass(delivery)


def test_concurrent_resumes_have_one_writer_and_one_busy_result(monkeypatch):
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    provider.script = "import time; time.sleep(1)\n" + provider.script
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    use_policy(monkeypatch, messaging, agents={"tester": "fresh-model"},
               reasoning={"tester": "high"}, providers={"resume-fake": True})
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: pid != 1234)

    results = []
    barrier = threading.Barrier(2)

    def send():
        barrier.wait()
        results.append(messaging.deliver_message("r1", "continue", sender="operator"))

    threads = [threading.Thread(target=send) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [result.state for result in results] == ["queued", "queued"]  # a send that raised says so here
    assert len(agent_queue.items("r1")) == 2


def test_wait_records_nonzero_exit_and_bounded_redacted_stderr(monkeypatch):
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    provider.script = "import sys; sys.stderr.write('api_key=test-secret-value\\n'); sys.exit(7)"
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "fail", sender="operator")
    agent_queue.dispatch("r1")
    reply = asyncio.run(messaging.wait_for_reply(delivery))
    assert delivery.state == "error" and "7" in reply
    assert "test-secret-value" not in reply
    assert "test-secret-value" not in reg.read_stderr("r1")
    assert reg.get_run("r1").status == "failed"


def test_wait_rejects_a_clean_process_that_emits_no_resume_event(monkeypatch):
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    provider.script = "pass"
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "silent", sender="operator")
    agent_queue.dispatch("r1")
    reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "error"
    assert "acceptance was not confirmed" in reply
    assert agent_queue.items("r1")[0].state == "uncertain"
    assert reg.get_run("r1").status == "done"


def test_wait_false_still_reaps_and_records_the_resumed_process(monkeypatch):
    from galaius.agents import agent_queue
    provider = _ResumeProvider()
    provider.script = "import time; time.sleep(0.05)"
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "async", sender="operator")
    agent_queue.dispatch("r1")

    assert delivery.state == "queued"
    assert reg.get_run("r1").status == "done"


def test_queued_reply_lookup_uses_persisted_attempt_anchor(monkeypatch):
    from galaius.agents import agent_queue

    provider = _ResumeProvider()
    _resume_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(reg, "_alive", lambda pid: False)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    delivery = messaging.deliver_message("r1", "anchor", sender="operator")
    agent_queue.dispatch("r1")
    reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied" and "resumed reply" in reply
    assert "[Galaius agent provenance]" in reply


def test_queue_preserves_effective_policy_and_records_fresh_policy_separately(monkeypatch):
    from galaius.agents import agent_queue
    install_provider(monkeypatch, _DeliveryProvider())
    use_policy(monkeypatch, messaging, agents={"tester": "fresh-model"},
               reasoning={"tester": "high"}, providers={"fake": True})
    register_run("r1", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    stored = reg.get_run("r1")
    stored.model = "current-model"
    stored.requested_criterion = "current-criterion"
    stored.reasoning = "low"
    reg.save_run(stored)
    monkeypatch.setattr(reg, "_alive", lambda pid: True)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    result = messaging.deliver_message("r1", "queued", sender="operator")
    stored = reg.get_run("r1")

    assert result.state == "queued"
    assert stored.model == "current-model" and stored.reasoning == "low"
    assert stored.pending_model == "fresh-model" and stored.pending_reasoning == "high"


# ── A message says WHO, and which way ───────────────────────────────────────────────────────
# The row read "reviewer → 6f7a8b9c: ..." where 6f7a8b9c is reviewer's OWN id — an arrow pointing
# at itself. It looks exactly like the agent-to-agent messaging the owner asked to SEE, while
# actually showing nothing of the kind. A message needs a direction and a name.


def test_a_message_the_agent_RECEIVED_points_inward_and_names_the_sender():
    from galaius.agents.transport.events import AgentEvent

    event = AgentEvent(kind="message", from_run="operator", to_run="r1", text="check the tests")
    assert event.summary(viewer="r1") == "← operator: check the tests"


def test_a_message_the_agent_SENT_points_outward_and_names_the_recipient(tmp_path, monkeypatch):
    from galaius.agents.transport.events import AgentEvent

    reg.register(run_id="r2", name="perf", provider="claude", task="t", pid=None)
    event = AgentEvent(kind="message", from_run="r1", to_run="r2", text="numbers look fine")
    assert event.summary(viewer="r1") == "→ perf: numbers look fine"


def test_with_no_viewer_it_still_names_both_ends_rather_than_a_bare_hash(tmp_path, monkeypatch):
    from galaius.agents.transport.events import AgentEvent

    reg.register(run_id="r1", name="reviewer", provider="claude", task="t", pid=None)
    reg.register(run_id="r2", name="perf", provider="claude", task="t", pid=None)
    event = AgentEvent(kind="message", from_run="r1", to_run="r2", text="hi")
    assert event.summary() == "reviewer → perf: hi"


def test_an_unknown_id_falls_back_to_its_short_form():
    from galaius.agents.transport.events import AgentEvent

    event = AgentEvent(kind="message", from_run="operator", to_run="deadbeef-1111", text="hi")
    assert event.summary(viewer="deadbeef-1111") == "← operator: hi"


# ── The conversation shows BOTH sides, in order ─────────────────────────────────────────────
# Messages live in their own file and were APPENDED to the end of the event list, and the mirror
# the VS Code panel reads was written WITHOUT them at all. So the chat showed the agent talking to
# nobody: you could not see what you had asked, and an agent-to-agent exchange was invisible in
# the very view built to show it.


def test_a_message_is_placed_where_it_was_sent_not_at_the_end(tmp_path, monkeypatch):
    reg.register(run_id="r1", name="reviewer", provider="claude", task="t", pid=None)
    raw = reg.raw_events_path("r1")
    raw.parent.mkdir(parents=True, exist_ok=True)
    # One turn, then a message arrives, then the reply.
    raw.write_text(_assistant("first answer") + "\n")
    reg.record_message(from_run="operator", to_run="r1", text="now do the other thing")
    with raw.open("a") as f:
        f.write(_assistant("second answer") + "\n")

    kinds = [(e.kind, (e.text or "")[:20]) for e in reg.read_events("r1")]
    assert kinds == [
        ("text", "first answer"),
        ("message", "now do the other thi"),
        ("text", "second answer"),
    ]


def test_the_mirror_the_panel_reads_contains_the_messages(tmp_path, monkeypatch):
    reg.register(run_id="r1", name="reviewer", provider="claude", task="t", pid=None)
    reg.raw_events_path("r1").parent.mkdir(parents=True, exist_ok=True)
    reg.raw_events_path("r1").write_text(_assistant("hi") + "\n")
    reg.record_message(from_run="operator", to_run="r1", text="hello")
    reg.read_events("r1")  # writes the mirror

    mirrored = reg.events_path("r1").read_text()
    assert '"message"' in mirrored, "the panel reads this file; a missing message is invisible"


def _assistant(text):
    import json

    return json.dumps({
        "type": "assistant", "session_id": "s",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}], "usage": {}},
    })


def test_a_message_with_no_anchor_goes_LAST_not_first(tmp_path, monkeypatch):
    """Messages recorded before the anchor existed carry none. We do not know where they belong,
    so they go at the end — `(index or 0)` silently read "unknown" as "the very beginning" and
    dropped every one of them above the run's own first turn."""
    reg.register(run_id="r1", name="reviewer", provider="claude", task="t", pid=None)
    raw = reg.raw_events_path("r1")
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(_assistant("a turn") + "\n")
    from galaius.agents.transport.events import AgentEvent

    reg.messages_path("r1").write_text(
        AgentEvent(kind="message", text="unanchored", from_run="operator",
                   to_run="r1").model_dump_json() + "\n"
    )
    assert [e.kind for e in reg.read_events("r1")] == ["text", "message"]


def test_the_mirror_updates_when_the_CONTENT_changes_not_only_its_length(tmp_path, monkeypatch):
    """The mirror was rewritten only when the event COUNT changed, so a fix to how events are
    ordered or rendered never reached the panel — it kept serving the old shape forever, and the
    only way to notice was that the UI disagreed with the CLI."""
    reg.register(run_id="r1", name="reviewer", provider="claude", task="t", pid=None)
    events_file = reg.events_path("r1")
    events_file.parent.mkdir(parents=True, exist_ok=True)
    from galaius.agents.transport.events import AgentEvent

    stale = [AgentEvent(kind="text", text="WRONG"), AgentEvent(kind="text", text="ORDER")]
    events_file.write_text("".join(e.model_dump_json() + "\n" for e in stale))

    fresh = [AgentEvent(kind="text", text="ORDER"), AgentEvent(kind="text", text="RIGHT")]
    reg._mirror_normalised("r1", fresh)  # same LENGTH, different content
    assert "RIGHT" in events_file.read_text()


#: A pasted screenshot as the web sends it (owner 2026-10-20): a PNG.
PASTED_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


@pytest.mark.parametrize("content, words, sent", [
    pytest.param(PASTED_PNG, "what is on this screen?", True, id="words-and-an-image"),
    pytest.param(PASTED_PNG, "", True, id="an-image-alone"),
    pytest.param(b"not an image", "look", False, id="a-file-that-is-no-image"),
])
def test_a_message_sent_with_an_image_shows_it_to_the_run_it_reaches(tmp_path, monkeypatch, capsys, content, words, sent):
    """Owner 2026-10-20: an image sent from the web to a running agent never reached it (its PC's mirror ran
    `galaius agents send RUN TEXT`, words alone). `--image` keeps it with the run and queues the message showing it."""
    from galaius.cli.commands.agents.conversations import agents_send

    provider = _continuation_policy(monkeypatch)
    register_run("r1", name="reviewer", provider=provider.name, task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    monkeypatch.setattr(messaging, "start_dispatcher", lambda run_id, environment: None)
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    (image := tmp_path / "screen.png").write_bytes(content)
    if not sent:
        with pytest.raises(SystemExit):
            agents_send("r1", words, image_paths=[image])
        assert "--image takes an image file" in capsys.readouterr().out and not agent_queue.items("r1")
        return
    agents_send("r1", words, image_paths=[image])
    [queued] = agent_queue.items("r1")
    [name] = queued.turn.media
    assert reg.RunMedia.path("r1", name).read_bytes() == PASTED_PNG


@pytest.mark.parametrize("words", [pytest.param("read page 1", id="words-and-a-file"), pytest.param("", id="a-file-alone")])
def test_a_message_sent_with_a_file_of_the_web_names_it_to_the_run_it_reaches(tmp_path, monkeypatch, capsys, words):
    """`--attached KEY=NAME` pulls the file under this computer's link, keeps it with the run and queues the message naming it; a file
    the server no longer holds is said, and nothing is queued."""
    from galaius.cli.commands.agents.conversations import agents_send
    from galaius.machine.connection.runner import MachineRunner
    from galaius.machine.projects.workspace_copy import WorkspaceRefused, WorkspaceTransfers

    provider = _continuation_policy(monkeypatch)
    register_run("r1", name="reviewer", provider=provider.name, task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    monkeypatch.setattr(messaging, "start_dispatcher", lambda run_id, environment: None)
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    monkeypatch.setattr(MachineRunner, "read", lambda path: SimpleNamespace(endpoint=str, authorization={}))
    held = {file_key(b"%PDF-1.7", ".pdf"): b"%PDF-1.7"}

    def pull_file(self, key, target):
        if key not in held:
            raise WorkspaceRefused("source_missing", "the server does not hold this file")
        target.write_bytes(held[key])

    monkeypatch.setattr(WorkspaceTransfers, "pull_file", pull_file)
    [key] = held
    with pytest.raises(SystemExit):
        agents_send("r1", words, attached=[f"{file_key(b'gone', '.zip')}=all.zip"])
    assert "all.zip" in capsys.readouterr().out and not agent_queue.items("r1")
    agents_send("r1", words, attached=[f"{key}=Devis = été.pdf"])
    [queued] = agent_queue.items("r1")
    [handed] = reg.message_for("r1", queued.message_id).files
    assert (handed.name, handed.story.maker) == ("Devis = été.pdf", OWNER_MAKER) and reg.RunFiles.path("r1", key).read_bytes() == held[key]


@pytest.mark.parametrize("message_id, recorded", [
    pytest.param("7b44f970-1c2d-4e5f-8a9b-0c1d2e3f4a5b", True, id="an-outbox-row-id"),
    pytest.param("two words", False, id="an-id-no-row-could-carry"),
])
def test_the_id_its_sender_gives_a_message_is_the_one_its_run_records(monkeypatch, capsys, message_id, recorded):
    """Owner 2026-10-21: his message showed twice (the web paired its copy with the run's by words + clock).
    `--message-id` (the web's outbox row) is the id the run's transcript records it under; sent again, nothing new."""
    from galaius.cli.commands.agents.conversations import agents_send

    provider = _continuation_policy(monkeypatch)
    register_run("r1", name="reviewer", provider=provider.name, task="t", pid=1234, agent="tester", provider_session_id="vendor-r1")
    monkeypatch.setattr(messaging, "start_dispatcher", lambda run_id, environment: None)
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    if not recorded:
        with pytest.raises(SystemExit):
            agents_send("r1", "hello", message_id=message_id)
        assert "--message-id takes" in capsys.readouterr().out and not agent_queue.items("r1")
        return
    agents_send("r1", "hello", message_id=message_id)
    agents_send("r1", "hello", message_id=message_id)
    assert [event.event_id for event in reg.read_messages("r1")] == [message_id]
    assert [item.message_id for item in agent_queue.items("r1")] == [message_id]


# ── A resume never moves the conversation DOWN the capability ranking ──────────────────────────
# 2026-10-23, the owner's main conversation: one context overflow benched opus-5.5, the resume walked
# the ranked list down to haiku-5.5, and Claude Code then refused to compact a 1M-token conversation
# with it (`[claude-code:unrecognized_model] {"model":"claude-haiku-5-5","query_source":"compact"}`).
# A smaller model cannot hold what the bigger one was already too small for.


def _ranked_policy(monkeypatch, criterion: str = "aa.intelligence >= 0"):
    use_policy(monkeypatch, messaging, agents={"tester": criterion},
               reasoning={"tester": "high"}, providers={"resume-fake": True})


def _ranked_catalog():
    from galaius.models.capability import ModelCapability
    from tests.support import catalog_of, model as fixture_model

    return catalog_of(
        fixture_model("opus", provider="fixture", caps={ModelCapability.LLM}, input_cost=5.0, output_cost=5.0, score=70.0),
        fixture_model("haiku", provider="fixture", caps={ModelCapability.LLM}, input_cost=0.1, output_cost=0.1, score=30.0),
    )


def _cut_run_on(monkeypatch, provider, model: str):
    register_run("r1", name="reviewer", provider="resume-fake", task="t", pid=99999,
                 agent="tester", provider_session_id="vendor-thread", model=model)
    reg._merge_record_locked("r1", {"status": "crashed", "exit_code": None})
    monkeypatch.setattr(reg, "_alive", lambda pid: False)


def test_a_resumed_turn_whose_model_is_held_goes_on_with_the_rules_next_model(monkeypatch):
    """Its own model held and only a SMALLER one live: the turn is never refused here (owner 2026-11-20 « never dissalow if i
    have any form of usage »); the rule's next model takes it. The size of the history, not a rating floor, keeps a model
    that cannot hold it out (`resume_model`, its engine row in test_agent_subscriptions)."""
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _ranked_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    _cut_run_on(monkeypatch, provider, "opus")
    register_run("r2", name="peer", provider="resume-fake", task="t", pid=99998, agent="tester",
                 provider_session_id="other-thread", model="opus")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    with _ranked_catalog():
        quota.record_refusal("resume-fake", "opus")
        delivery = messaging.deliver_message("r1", "keep going", sender="r2")

        agent_queue.dispatch("r1")
        asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied"
    assert [call for call in provider.calls if call[0] == "resume"][-1][3]["model"] == "haiku"


def test_a_resumed_turn_may_still_move_its_conversation_to_a_bigger_model(monkeypatch):
    """The floor is one-way: a run cut on the small model takes the big one when the criterion prefers it."""
    from galaius.agents import agent_queue

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _ranked_policy(monkeypatch, "aa.intelligence >= 60")
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    _cut_run_on(monkeypatch, provider, "haiku")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    with _ranked_catalog():
        delivery = messaging.deliver_message("r1", "keep going", sender="operator")
        agent_queue.dispatch("r1")
        asyncio.run(messaging.wait_for_reply(delivery))

    assert [call for call in provider.calls if call[0] == "resume"][-1][3]["model"] == "opus"


@pytest.mark.parametrize("said", [
    "You've reached your Opus limit. Switch to another model to continue.",
    "Prompt is too long · automatic compaction failed: You've reached your Opus limit. Switch to another model to continue.",
])
def test_a_resumed_turn_leaves_a_model_whose_own_pool_is_shut_for_the_next_ranked(monkeypatch, said):
    """2026-11-20: the floor answers a conversation's SIZE. The model it runs on refusing for its own pool (the account
    still answers) is no size: the rule's next model carries it."""
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _ranked_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    _cut_run_on(monkeypatch, provider, "opus")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    from galaius.models.capability import ModelCapability
    from tests.support import catalog_of, model as fixture_model

    with catalog_of(
        fixture_model("haiku", provider="fixture", caps={ModelCapability.LLM}, input_cost=0.1, output_cost=0.1, score=30.0),
        fixture_model("sonnet", provider="fixture", caps={ModelCapability.LLM}, input_cost=1.0, output_cost=1.0, score=55.0),
        fixture_model("opus", provider="fixture", caps={ModelCapability.LLM}, input_cost=5.0, output_cost=5.0, score=70.0),
    ):
        quota.remember(quota.classify(said), "resume-fake", "opus", said=said, login="")
        delivery = messaging.deliver_message("r1", "keep going", sender="operator")
        agent_queue.dispatch("r1")
        asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied"
    assert [call for call in provider.calls if call[0] == "resume"][-1][3]["model"] == "haiku"


# ── His message to a cut run asks the vendor again, as « Continuer » does ──────────────────────
# The account switched, « continue » typed into the cut conversation: the person
# got « every model 'claude' can run for 'aa.intelligence' is in quota cooldown » — only the Continue
# BUTTON dropped what this PC remembered against the login; a typed message never asked at all.


def test_his_message_to_a_cut_run_asks_the_vendor_again(monkeypatch):
    """A person's message to a run that is no longer running is his « Continuer »: the vendor answers
    the turn itself, instead of this PC's memory of an earlier refusal answering for it."""
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _ranked_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    _cut_run_on(monkeypatch, provider, "opus")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    # Whether another CLI of this computer could take the conversation (`walk`) is its own row's question: here none installed.
    monkeypatch.setattr(walk, "PROVIDERS", {provider.name: provider})

    with _ranked_catalog():
        quota.record_refusal("resume-fake", "opus", said="You've hit your session limit · resets 9pm (Europe/Paris)")
        delivery = messaging.deliver_message("r1", "continue", sender="operator")
        agent_queue.dispatch("r1")
        asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "replied"
    # The login's window was noted against the run's model and the whole login: nothing of the table is open, so the vendor is asked about
    # the table's first row (the cheapest-first value order lists haiku above opus), never refused by what this PC remembers.
    assert [call for call in provider.calls if call[0] == "resume"][-1][3]["model"] == "haiku"


def test_an_agents_message_to_a_cut_run_is_never_refused_by_this_pcs_memory(monkeypatch):
    """Only a PERSON's message drops what this PC remembers (his « Continuer »). An agent's is answered from it, and when it
    leaves no model open the vendor is asked, never the message refused."""
    from galaius.agents import agent_queue
    from galaius.agents.limits import quota

    provider = _FixtureCatalogProvider()
    provider.calls = []
    _ranked_policy(monkeypatch)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    install_provider(monkeypatch, provider)
    _cut_run_on(monkeypatch, provider, "opus")
    register_run("r2", name="peer", provider="resume-fake", task="t", pid=99998, agent="tester",
                 provider_session_id="other-thread", model="opus")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)

    with _ranked_catalog():
        quota.record_refusal("resume-fake", "opus", said="You've hit your session limit · resets 9pm (Europe/Paris)")
        delivery = messaging.deliver_message("r1", "keep going", sender="r2")

    # Never refused: the login's window is shut, so the turn is queued and held until it reopens (`admission`).
    assert delivery.state == "queued" and delivery.queue_id is not None


def test_a_message_waits_while_the_catalog_is_unreachable_and_is_never_refused(monkeypatch):
    """A PC up, its link down for some minutes: « Non transmis : votre PC a refusé » on a message its person
    wrote. The policy read before recording resolves the run's pinned revision over the network; unreachable, the
    message is kept and waits for the link (`CatalogOffline`), and the dispatcher keeps it pending instead of failing
    the turn."""
    from galaius.agents.catalog.connection import CatalogOffline
    _continuation_policy(monkeypatch)
    register_run("galaius-run", name="reviewer", provider="fake", task="t", pid=1234, agent="tester", provider_session_id="vendor-thread")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    offline = CatalogOffline("this computer cannot be reached by the agent catalog service just now")
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda *args, **kwargs: (_ for _ in ()).throw(offline))

    delivery = messaging.deliver_message("galaius-run", "ce que je viens de dicter", sender="operator", message_id="press-1")

    assert delivery.state == "queued" and "waits" in delivery.text.lower()
    (item,) = agent_queue.items("galaius-run")
    assert (item.state, item.message_id) == ("pending", "press-1")
    # Its transcript holds it once: the same press again records and enqueues nothing new.
    again = messaging.deliver_message("galaius-run", "ce que je viens de dicter", sender="operator", message_id="press-1")
    assert again.state == "queued" and len(agent_queue.items("galaius-run")) == 1
