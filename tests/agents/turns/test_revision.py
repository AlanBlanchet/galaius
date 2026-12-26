"""An idle run takes its role's current revision when a person writes to it once its prompt cache has lapsed, whichever launcher
starts that turn, and stays on its own, with the reason, in every other case (`galaius.agents.turns.revision`)."""

import asyncio
import hashlib
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from galaius_core import AgentCatalogSnapshot, AgentRevision, AgentRevisionRef, PromptExecutionRef, PromptKey, PromptRevision

from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents import run as run_module
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.catalog.entries import AgentCatalog, CatalogSnapshot
from galaius.agents.spawn_line import Spawn
from galaius.agents.turns.followup import FollowUps
from galaius.agents.turns.revision import decide
from galaius.host.private_files import PRIVATE_FILES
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
    """`put(*roles)` makes them this computer's catalog, the server having confirmed it `confirmed_ago` seconds ago; the revisions it
    held before stay kept (`keep`). The server refuses whatever is asked of it: `put.asked` lists it."""
    connection = CatalogConnection(endpoint="http://localhost:8767", auth_mode="preview", workspace_id=uuid4())
    asked, connect = [], CatalogConnection.connect
    monkeypatch.setattr(CatalogConnection, "load", classmethod(lambda cls, path=None: connection))
    monkeypatch.setattr(CatalogConnection, "connect", lambda self, **_: connect(self, transport=httpx.MockTransport(
        lambda request: asked.append(request.url.path) or httpx.Response(404))))

    def put(*roles, confirmed_ago=0.0, keep=True) -> None:
        wire = AgentCatalogSnapshot.create(tuple(agent for agent, _ in roles), tuple(prompt for _, prompt in roles))
        held = AgentCatalog(connection=connection, snapshot=CatalogSnapshot.model_validate_json(wire.model_dump_json()), fetched_at=datetime.now(UTC))
        for agent, _ in roles if keep else ():
            held.at_revision(ref(agent))
        PRIVATE_FILES.replace_text(AgentCatalog.cache_path(connection), held.model_dump_json())
        with monkeypatch.context() as then:
            then.setattr(time, "time", lambda now=time.time(): now - confirmed_ago)
            connection.confirmed("agent-catalog", tag=held.snapshot.cursor)
        monkeypatch.setattr(AgentCatalog, "active", classmethod(lambda cls: held))
    put.asked = asked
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


def ended(run_id: str, provider: str, agent: AgentRevision, *, ago: float, pid: int = 999999, **fields) -> reg.AgentRun:
    """A run of `agent`'s role launched on that revision, its last turn ended `ago` seconds ago."""
    reg.register(run_id=run_id, pid=pid, provider=provider, name="worker", task="t", agent=agent.role_key, agent_ref=ref(agent),
                 provider_session_id="vendor", **fields)
    with reg.record_lock(run_id):
        return reg._merge_record_locked(run_id, {"status": "done", "finished_at": time.time() - ago, "exit_code": 0} if pid == 999999 else {"status": "running"})


async def persons_turn(run_id: str, launcher: str) -> None:
    """A person's message to `run_id` and the whole turn it starts, by the `dispatcher` or by the `runner`."""
    if launcher == "dispatcher":
        messaging.deliver_message(run_id, "go on", sender=reg.PERSON_SENDER)
        await asyncio.to_thread(agent_queue.dispatch, run_id)
    else:
        followups = FollowUps()
        assert (await followups.send(run_id, "go on", environment={})).state == "queued"
        await _until(lambda: not agent_queue.items(run_id)[0].state in {"pending", "running"}, "the turn ended")
        followups.close()
    assert agent_queue.items(run_id)[0].state == "replied"


@pytest.mark.parametrize("ago, says", [(2 * HOUR, "new rule"), (60.0, "old rule")])
@pytest.mark.parametrize("launcher", ["dispatcher", "runner"])
async def test_a_persons_message_after_the_cache_lapsed_runs_on_the_roles_current_instructions(provider, catalog, launcher, ago, says):
    old, new = role("old rule", 10 * HOUR), role("new rule", 5 * HOUR)
    catalog(old)
    ended("r1", provider.name, old[0], ago=ago)
    catalog(new)

    await persons_turn("r1", launcher)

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
    pytest.param("working", {}, {**LAPSED, "pid": os.getpid()}, "", id="a turn of it is running"),
    pytest.param("unreadable", {"confirmed_ago": HOUR}, LAPSED, "this computer has not read its roles in the last 10 minutes", id="the service is down"),
    pytest.param("unreadable", {"id": uuid4()}, LAPSED, "another agent plays worker now", id="the role was made again as another agent"),
    pytest.param("unreadable", {"role_key": "other"}, LAPSED, "role 'worker' is absent from the active server catalog", id="the role is gone"),
])
def test_what_a_persons_message_does_to_the_revision_and_why(provider, catalog, reason, head, run, detail):
    leads = {name: role(f"lead {name}", age, id=LEAD, role_key="lead", capabilities=(
        {"kind": "delegate", "name": "ask_worker", "description": "Ask it", "agent": ref(names).model_dump(), "input_schema": {"properties": {}, "required": ()}},))
        for name, age, names in (("old", 9 * HOUR, OLD[0]), ("new", 4 * HOUR, NEW[0]))}
    catalog(OLD, leads["old"])
    for name, lead in leads.items():
        ended(f"lead-{name}", provider.name, lead[0], ago=2 * HOUR)
    fields = {"pid": 999999, **run}
    woken = fields.pop("woken", False)
    kept = ended("r1", fields.pop("provider", provider.name), OLD[0], **fields)
    if woken:
        with reg.record_lock("r1"):
            kept = reg.begin_resume_locked("r1")
    changes = dict(head)
    ago = changes.pop("confirmed_ago", 0.0)
    new = NEW[0].model_copy(update=changes)
    catalog((new, NEW[1]), leads["new"], confirmed_ago=ago)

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


def test_a_run_taking_over_from_another_moves_as_that_one_would(provider, catalog):
    """A relaunch names the revision of the run it replaces, which is no choice of anyone's: only a chosen one stays chosen."""
    catalog(OLD)
    runs = [ended(name, provider.name, OLD[0], ago=2 * HOUR, revision_chosen=chosen) for name, chosen in (("r1", False), ("r2", True))]
    assert [Spawn.relaunching(run).revision_chosen for run in runs] == [False, True]


@pytest.mark.parametrize("launcher", ["dispatcher", "runner"])
async def test_a_moved_run_is_held_by_the_tools_of_its_last_turn_not_of_its_launch(provider, catalog, launcher):
    """Its revision no longer kept here, its record alone says which tools it has: those of the turn that moved it."""
    provider.exact_tools = True
    first, wider = role("first", 10 * HOUR), role("wider", 5 * HOUR, harness_tools=("Read", "Glob", "Write"))
    catalog(first)
    ended("r1", provider.name, first[0], ago=2 * HOUR, served_tools=("Read", "Glob"))
    catalog(wider, keep=False)
    await persons_turn("r1", launcher)
    assert reg.get_run("r1").agent_ref == ref(wider[0])
    for pin in AgentCatalog.pins_path().glob("*/*.json"):
        pin.unlink()
    catalog(role("narrower", HOUR), keep=False)

    move = decide(reg.get_run("r1"), now=time.time() + 2 * HOUR)

    assert (move.reason, move.detail) == ("tools", "Write")


@pytest.mark.parametrize("left", ["the parent's role left the catalog", "the parent's revision is not kept", "its own is not kept"])
def test_deciding_asks_no_server_and_costs_this_computer_neither_its_access_nor_a_kept_revision(provider, catalog, left):
    lead, now = role("lead", 9 * HOUR, id=LEAD, role_key="lead"), role("lead now", HOUR, id=LEAD, role_key="lead")
    catalog(OLD, lead, keep="not kept" not in left)
    ended("lead", provider.name, lead[0], ago=2 * HOUR)
    run = ended("r1", provider.name, OLD[0], ago=2 * HOUR, parent_run_id=None if left.startswith("its own") else "lead",
                served_tools=("Read", "Glob"), requested_criterion="price.in >= 1", reasoning="high")
    catalog(NEW, *(() if "left" in left else (now,)))
    connection = CatalogConnection.load()
    before = connection.access_generation(), sorted(AgentCatalog.pins_path().glob("*/*.json"))

    move = decide(run)

    assert move.reason == ("unreadable" if left.startswith("the parent's revision") else "lapsed"), move.detail
    assert (catalog.asked, (connection.access_generation(), sorted(AgentCatalog.pins_path().glob("*/*.json")))) == ([], before)


async def test_a_role_no_launch_could_run_on_leaves_the_message_its_turn_on_the_runs_own(provider, catalog):
    old = role("old rule", 10 * HOUR)
    catalog(old)
    ended("r1", provider.name, old[0], ago=2 * HOUR)
    catalog(role("---\nfrontmatter that never ends", 5 * HOUR), keep=False)
    messaging.deliver_message("r1", "go on", sender=reg.PERSON_SENDER)

    await asyncio.to_thread(agent_queue.dispatch, "r1")

    assert (agent_queue.items("r1")[0].state, reg.get_run("r1").agent_ref) == ("replied", ref(old[0])) and "old rule" in provider.prompts[0]


def test_a_resume_that_failed_before_any_turn_leaves_a_lapsed_cache_lapsed(provider, catalog):
    catalog(OLD)
    ended("r1", provider.name, OLD[0], ago=2 * HOUR)
    catalog(NEW)
    with reg.record_lock("r1"):
        for _ in range(2):
            reg.begin_resume_locked("r1")
            reg.fail_turn_locked("r1", "resume refused")
        assert decide(reg.get_run("r1")).reason == "lapsed"
        reg.begin_turn_locked("r1", pid=999999)
        reg.fail_turn_locked("r1", "cut")
    assert decide(reg.get_run("r1")).reason == "warm"   # a turn began: its vendor was asked
