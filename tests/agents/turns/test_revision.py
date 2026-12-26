"""An idle run takes its role's current revision when a person writes to it once its prompt cache has lapsed, whichever launcher
starts that turn, and stays on its own, with the reason, in every other case (`galaius.agents.turns.revision`)."""

import asyncio
import hashlib
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from galaius_core import AgentCatalogSnapshot, AgentRevision, AgentRevisionRef, PromptExecutionRef, PromptKey, PromptRevision

from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents import run as run_module
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.catalog.entries import AgentCatalog, CatalogSnapshot
from galaius.agents.turns.followup import FollowUps
from galaius.agents.turns.revision import decide
from tests.agents.turns.test_followup import _Provider as Reader
from tests.agents.turns.test_followup import _until
from tests.support.agents import install_provider

HOUR = 3600.0
WORKER, LEAD = uuid4(), uuid4()


def ref(agent: AgentRevision) -> AgentRevisionRef:
    return AgentRevisionRef(id=agent.id, revision=agent.revision)


def role(text: str, age: float, *, id=WORKER, role_key="worker", **fields) -> tuple[AgentRevision, PromptRevision]:
    """A revision of a role written `age` seconds ago, whose instructions are `text`, with them."""
    prompt = PromptRevision(key=PromptKey(namespace="fixture", slug=role_key), revision=uuid4(), content=text,
                            digest=hashlib.sha256(text.encode()).hexdigest(), source_commit="a" * 40, created_at=datetime.now(UTC))
    return AgentRevision(id=id, revision=uuid4(), name=role_key, role_key=role_key, resources=(), created_at=datetime.now(UTC) - timedelta(seconds=age),
                         prompt=PromptExecutionRef(key=prompt.key, revision=prompt.revision, digest=prompt.digest, channel="stable"),
                         **{"criteria": "price.in >= 1", "reasoning": "high", "harness_tools": ("Read", "Glob"), **fields}), prompt


@pytest.fixture
def catalog(monkeypatch):
    """`put(*roles)` makes them this computer's catalog; the revisions it held before stay readable by their exact name."""
    connection = CatalogConnection(endpoint="http://localhost:8767", auth_mode="preview", workspace_id=uuid4())

    def put(*roles, stale=False) -> None:
        wire = AgentCatalogSnapshot.create(tuple(agent for agent, _ in roles), tuple(prompt for _, prompt in roles))
        held = AgentCatalog(connection=connection, snapshot=CatalogSnapshot.model_validate_json(wire.model_dump_json()), fetched_at=datetime.now(UTC), stale=stale)
        for agent, _ in roles:
            held.at_revision(ref(agent))
        monkeypatch.setattr(AgentCatalog, "active", classmethod(lambda cls: held))
    return put


class Provider(Reader):
    """A CLI whose resumed turns run on the instructions handed with them, kept cached for an hour; it notes each turn's."""

    resumes_role_prompt = True
    prompt_cache_seconds = HOUR

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    def validate_tool_policy(self, *_, **__) -> None:
        """It enforces every tool list."""

    def resume_command(self, session_id, message, **options):
        self.prompts.append(options["agent_prompt"])
        return super().resume_command(session_id, message, **options)

    def resume_ahead_command(self, session_id, **options):
        self.prompts.append(options["agent_prompt"])
        return super().resume_ahead_command(session_id, **options)


@pytest.fixture
def provider(monkeypatch):
    provider = Provider()
    install_provider(monkeypatch, provider)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    for module in (messaging, run_module):
        monkeypatch.setattr(module, "resume_model", lambda *_, **__: ({}, "fixture-model"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **_: 1)
    return provider


def ended(run_id: str, provider: str, agent: AgentRevision, *, ago: float, **fields) -> reg.AgentRun:
    """A run of `agent`'s role launched on that revision, its last turn ended `ago` seconds ago."""
    reg.register(run_id=run_id, pid=999999, provider=provider, name="worker", task="t", agent=agent.role_key, agent_ref=ref(agent),
                 provider_session_id="vendor", **fields)
    with reg.record_lock(run_id):
        return reg._merge_record_locked(run_id, {"status": "done", "finished_at": time.time() - ago, "exit_code": 0})


@pytest.mark.parametrize("ago, says", [(2 * HOUR, "new rule"), (60.0, "old rule")])
@pytest.mark.parametrize("launcher", ["dispatcher", "runner"])
async def test_a_persons_message_after_the_cache_lapsed_runs_on_the_roles_current_instructions(provider, catalog, launcher, ago, says):
    old, new = role("old rule", 10 * HOUR), role("new rule", 5 * HOUR)
    catalog(old)
    ended("r1", provider.name, old[0], ago=ago)
    catalog(new)

    if launcher == "dispatcher":
        messaging.deliver_message("r1", "go on", sender=reg.PERSON_SENDER)
        await asyncio.to_thread(agent_queue.dispatch, "r1")
    else:
        followups = FollowUps()
        assert (await followups.send("r1", "go on", environment={})).state == "queued"
        await _until(lambda: not agent_queue.items("r1")[0].state in {"pending", "running"}, "the turn ended")
        followups.close()

    assert agent_queue.items("r1")[0].state == "replied"
    assert says in provider.prompts[0]
    assert reg.get_run("r1").agent_ref == ref((new if says == "new rule" else old)[0])


OLD = role("old", 10 * HOUR)
NEW = role("new", 5 * HOUR)
LAPSED = {"ago": 2 * HOUR}


@pytest.mark.parametrize("reason, head, run, detail", [
    pytest.param("lapsed", {}, LAPSED, "", id="a conversation left for hours"),
    pytest.param("lapsed", {"harness_tools": ("Read", "Glob", "Write")}, LAPSED, "", id="the newer one adds a tool"),
    pytest.param("lapsed", {}, {**LAPSED, "parent_run_id": "lead-new"}, "", id="a child its parent's revision names at the newer one"),
    pytest.param("lapsed", {"reasoning": "low"}, {**LAPSED, "reasoning_set": "max"}, "", id="the effort a person set holds on either"),
    pytest.param("lapsed", {}, {**LAPSED, "woken": True}, "", id="woken by the message, its turn waiting for a place"),
    pytest.param("warm", {}, {"ago": 60.0}, "", id="minutes after its last turn"),
    pytest.param("parent", {}, {**LAPSED, "parent_run_id": "lead-old"}, "lead-old", id="a child its parent's revision names"),
    pytest.param("chosen", {}, {**LAPSED, "revision_chosen": True}, "", id="started on the older one on purpose"),
    pytest.param("tools", {"harness_tools": ("Read",)}, LAPSED, "Glob", id="the newer one takes a tool"),
    pytest.param("model", {"criteria": "price.in >= 9"}, LAPSED, "price.in >= 1 → price.in >= 9", id="another model rule"),
    pytest.param("effort", {"reasoning": "low"}, LAPSED, "high → low", id="another effort"),
    pytest.param("program", {}, {**LAPSED, "provider": "codex"}, "codex", id="a CLI that keeps its first instructions"),
    pytest.param("unreadable", {"stale": True}, LAPSED, "the Galaius service does not answer", id="the service is down"),
    pytest.param("unreadable", {"role_key": "other"}, LAPSED, "role 'worker' is absent from the active server catalog", id="the role is gone"),
])
def test_what_a_persons_message_does_to_the_revision_and_why(provider, catalog, reason, head, run, detail):
    leads = {name: role(f"lead {name}", age, id=LEAD, role_key="lead", capabilities=(
        {"kind": "delegate", "name": "ask_worker", "description": "Ask it", "agent": ref(names).model_dump(), "input_schema": {"properties": {}, "required": ()}},))
        for name, age, names in (("old", 9 * HOUR, OLD[0]), ("new", 4 * HOUR, NEW[0]))}
    catalog(OLD, leads["old"])
    for name, lead in leads.items():
        ended(f"lead-{name}", provider.name, lead[0], ago=2 * HOUR)
    fields = dict(run)
    woken = fields.pop("woken", False)
    kept = ended("r1", fields.pop("provider", provider.name), OLD[0], **fields)
    if woken:
        with reg.record_lock("r1"):
            kept = reg.begin_resume_locked("r1")
    changes = dict(head)
    stale = changes.pop("stale", False)
    new = NEW[0].model_copy(update=changes)
    catalog((new, NEW[1]), leads["new"], stale=stale)

    move = decide(kept)

    assert (move.reason, move.detail) == (reason, detail)
    sent = {sender: agent_queue.QueueItem(id="i", message_id="m", sender=sender, enqueued_at=0.0) for sender in (reg.PERSON_SENDER, "lead-old")}
    person = sent[reg.PERSON_SENDER]
    assert person.lands(kept, person.move(kept)) == (ref(new) if reason == "lapsed" else ref(OLD[0]))
    assert sent["lead-old"].move(kept) is None and sent["lead-old"].lands(kept, move) == ref(OLD[0])   # an agent's message moves nothing
    assert move.lands(kept.model_copy(update={"lifecycle_token": "a turn since"})) == ref(OLD[0])


async def test_a_task_handed_over_on_another_revision_never_starts_on_a_child_of_the_old_one(provider, catalog):
    """A spawn's task waiting behind a turn names its own revision: the runner, whose child is on the run's, leaves it to the dispatcher."""
    old, new = role("old rule", 10 * HOUR), role("new rule", 5 * HOUR)
    catalog(old)
    ended("r1", provider.name, old[0], ago=60.0)
    catalog(new)
    messaging.deliver_message("r1", "the task", sender=reg.PERSON_SENDER, turn=agent_queue.MessageTurn(agent_ref=ref(new[0])))
    followups = FollowUps()

    await followups.ready("r1", environment={})

    followups.close()
    assert agent_queue.items("r1")[0].state == "pending" and reg.get_run("r1").agent_ref == ref(old[0])
