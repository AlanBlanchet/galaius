"""A message to a run between its turns, started by the launcher that holds the run's next child
(`FollowUps`), and what a launcher that stopped left queued or in flight, recovered by the run's
dispatcher with no message lost or sent twice. Real child processes: the next turn's child reads
its message from its stdin, as Claude's stream-json input does."""

import asyncio
import dataclasses
import os
import sys
from uuid import UUID

import pytest

from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.gateway.tool_gateway import AgentToolList, ToolGateway
from galaius.agents.turns import followup as followup_module
from galaius.agents import run as run_module
from galaius.agents.turns.followup import FollowUps
from galaius.agents.limits.warm import WarmStart
from galaius.agents.providers import ClaudeCodeProvider
from galaius.mcp.announcement import GatewayToolWire, McpAnnouncement
from tests.support.agents import ScriptedProvider, install_provider, said, use_policy

#: The next turn's child: waits for its message, says it read it (as `--replay-user-messages` does), answers it.
READER = (
    "import json, sys\n"
    "said = next(m for line in sys.stdin if (m := json.loads(line))['type'] == 'user')['message']['content']\n"
    "print(json.dumps({'type':'user','isReplay':True,'message':{'role':'user','content':said}}), flush=True)\n"
    "print(json.dumps({'type':'assistant','session_id':'vendor','message':{'content':[{'type':'text','text':'got ' + said}]}}), flush=True)\n"
    "print(json.dumps({'type':'result','is_error':False,'session_id':'vendor'}), flush=True)\n"
)


class _Provider(ScriptedProvider):
    name = "followup-fake"
    can_resume = True
    starts_ahead = True

    def __init__(self) -> None:
        self.resumed: list[str] = []

    def resume_command(self, session_id, message, **kwargs):
        message = said(message)
        self.resumed.append(message)  # the dispatcher's own resume: the message on its command line, no echo
        script = READER.replace("next(m for line in sys.stdin if (m := json.loads(line))['type'] == 'user')['message']['content']", repr(message))
        return [sys.executable, "-c", "\n".join(line for line in script.splitlines() if "isReplay" not in line)]

    def resume_ahead_command(self, session_id, **kwargs):
        return [sys.executable, "-c", READER]

    def task_message(self, task, images=()):
        return ClaudeCodeProvider().task_message(said(task), images)

    def took_message(self, line):
        return ClaudeCodeProvider().took_message(line)

    def valid_definition(self, agent):
        return True

    def permission_modes(self):
        return []


RUNS = ("r1", "r2", "r3", "r4")
RUN = str(UUID(int=7))


@pytest.fixture
def provider(monkeypatch):
    provider = _Provider()
    install_provider(monkeypatch, provider)
    monkeypatch.setattr(messaging, "provider_for", lambda _: provider)
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "followup-model"}, providers={provider.name: True})
    dispatchers: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **_: dispatchers.append(run_id) or 1)
    provider.dispatchers = dispatchers
    for run_id in RUNS:  # between turns: the last turn's process is gone
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name="worker", task="t", agent="tester", provider_session_id="vendor")
    return provider


async def _until(check, what: str) -> None:
    for _ in range(500):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(what)


def _replies(run_id: str = "r1") -> list[str]:
    return [event.text for event in reg.read_events(run_id) if event.kind == "text"]


@pytest.mark.asyncio
async def test_a_follow_up_goes_to_the_child_started_when_the_turn_ended(provider):
    followups = FollowUps(warm=WarmStart(delay=0, check_every=0.02, hold=60))
    try:
        await followups.ready("r1", environment=dict(os.environ))
        await _until(lambda: followups.warm.holding == ("r1",), "no child started for the next turn")
        held = followups.warm._held["r1"].process.pid

        delivery = await followups.send("r1", "hello", environment=dict(os.environ))

        assert delivery.state == "queued" and reg.get_run("r1").pid == held
        await _until(lambda: agent_queue.items("r1")[-1].state == "replied", "the turn was not settled")
        await _until(lambda: reg.get_run("r1").status == "done", "the run's turn did not end")
        assert _replies() == ["got hello"]
        assert provider.resumed == [] and provider.dispatchers == [], "no dispatcher, no second resume"
        await _until(lambda: followups.warm.holding == ("r1",), "no child started for the turn after")
    finally:
        followups.close()


def _shape(name: str) -> GatewayToolWire:
    return GatewayToolWire(name=f"ext__x_shapes_ab12cd__{name}", description="[external:shapes] Makes it.", inputSchema={"type": "object"})


@pytest.mark.asyncio
@pytest.mark.parametrize("told, now, ahead, dispatched", [
    (("make",), ("make",), True, False),             # nothing moved: the child started ahead, its list the one it holds now
    (("make",), None, True, False),                  # the server does not say: the last list stands, a call is decided there anyway
    (("make",), (), True, True),                     # taken back since: that child is ended, another starts with the list of now
    (("make",), ("make", "paint"), True, True),      # one more given since
    (None, ("make",), False, False),                 # never told (given since its first message): none ahead, its child starts with the message
])
async def test_the_next_turn_of_a_run_given_a_tool_is_started_ahead_and_never_on_another_list(provider, tmp_path, monkeypatch, told, now, ahead, dispatched):
    """2026-12-28, real models: a CLI fixes its tools as it starts, and what a run was given is read of a run at work alone. Started
    ahead with the first turn's list it missed what changed since; started with each message it cost nine seconds a message, and
    past ten the turn went without any tool."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    load, asked = run_module.load_policy, []
    monkeypatch.setattr(run_module, "load_policy", lambda *args, **options: dataclasses.replace(load(*args, **options), gateway=AgentToolList(given_roles=("tester",))))
    if told is not None:
        McpAnnouncement.record_given(RUN, tuple(map(_shape, told)))

    def tell(cls, run_id):
        asked.append((run_id, reg.get_run(run_id).working()))
        if now is not None:
            McpAnnouncement.record_given(run_id, tuple(map(_shape, now)))
        return McpAnnouncement.told(run_id)
    monkeypatch.setattr(ToolGateway, "tell", classmethod(tell))
    monkeypatch.setattr(ToolGateway, "ahead", classmethod(lambda cls, run_id: tell(cls, run_id)))
    reg.register(run_id=RUN, pid=999999, provider=provider.name, name="worker", task="t", agent="tester", provider_session_id="vendor")
    followups = FollowUps(warm=WarmStart(delay=0, check_every=0.02, hold=60))
    try:
        await followups.ready(RUN, environment=dict(os.environ))
        if ahead:
            await _until(lambda: followups.warm.holding == (RUN,), "no child started ahead")
        else:
            await asyncio.sleep(0.2)
            assert followups.warm.holding == ()
        assert asked == [], "nothing is asked of a run between two turns"
        assert (await followups.send(RUN, "hello", environment=dict(os.environ))).state == "queued"
        if dispatched:
            await _until(lambda: provider.dispatchers == [RUN], "the changed list did not start another child")
            assert _replies(RUN) == [] and agent_queue.items(RUN)[-1].state == "pending"
        else:
            await _until(lambda: agent_queue.items(RUN)[-1].state == "replied", "the turn was not settled")
            assert _replies(RUN) == ["got hello"] and provider.dispatchers == []
        assert asked == [(RUN, True)], "asked once, of the run at work"
    finally:
        followups.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("now, said", [((), True), (("make",), False)])
async def test_a_message_long_after_the_last_turn_says_what_was_taken_back_since(provider, tmp_path, monkeypatch, now, said):
    """No child waits by then, and what the run holds is read once it is at work: after its card was written, before its message is handed."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    load, giving = run_module.load_policy, AgentToolList(given_roles=("tester",))   # its agent holds it on another project still
    monkeypatch.setattr(run_module, "load_policy", lambda *args, **options: dataclasses.replace(load(*args, **options), gateway=giving))
    monkeypatch.setattr(ToolGateway, "linked", classmethod(lambda cls: ToolGateway.model_construct()))
    monkeypatch.setattr(ToolGateway, "kept", lambda self, revision=None: giving)
    monkeypatch.setattr(ToolGateway, "told", classmethod(lambda cls, *, online: giving))

    def tell(cls, run_id):
        McpAnnouncement.record_given(run_id, tuple(map(_shape, now)))
        return McpAnnouncement.told(run_id)
    monkeypatch.setattr(ToolGateway, "tell", classmethod(tell))
    monkeypatch.setattr(ToolGateway, "ahead", classmethod(lambda cls, run_id: tell(cls, run_id)))
    reg.register(run_id=RUN, pid=999999, provider=provider.name, name="worker", task="t", agent="tester", provider_session_id="vendor")
    reg.note_given(RUN, ("shapes",))
    handed = []
    hand = run_module.ResumeLaunch.hand
    monkeypatch.setattr(run_module.ResumeLaunch, "hand", lambda self, process, text, images=(): handed.append(text) or hand(self, process, "hello", images))
    followups = FollowUps(warm=WarmStart(capacity=0))
    try:
        assert (await followups.send(RUN, "hello", environment=dict(os.environ))).state == "queued"
        await _until(lambda: agent_queue.items(RUN)[-1].state == "replied", "the turn was not settled")
        assert [text.count("No longer yours to use: shapes ") for text in handed] == [int(said)] and handed[0].rstrip().endswith("hello") and provider.dispatchers == []
    finally:
        followups.close()


@pytest.mark.asyncio
async def test_a_message_sent_while_the_run_works_is_read_when_its_turn_ends_even_with_no_dispatcher(provider, monkeypatch):
    """The web sends while the agent works (`next_step`), in the runner's scrubbed environment, and
    no dispatcher ever runs (one started in the wrong registry exits at once): the end of the turn
    hands it to the next turn, whose child reads the runner's registry, and it is named read."""
    spawned: list[str | None] = []
    spawn = asyncio.create_subprocess_exec

    async def recording(*argv, **options):
        if "env" in options:  # a turn the launcher starts
            spawned.append(options["env"].get("GALAIUS_AGENTS_DIR"))
        return await spawn(*argv, **options)

    monkeypatch.setattr(run_module.asyncio, "create_subprocess_exec", recording)
    scrubbed = {key: value for key, value in os.environ.items() if key != "GALAIUS_AGENTS_DIR"}
    provider.reads_mid_turn = True  # as Claude: its inbox hook would hand it over after a tool call
    followups = FollowUps(warm=WarmStart(capacity=0))
    # The turn works until the test ends it: a timed sleep ended before the send on a loaded runner.
    working = await asyncio.create_subprocess_exec(sys.executable, "-c", "import sys; sys.stdin.read()", stdin=asyncio.subprocess.PIPE)
    reg.save_run(reg.get_run("r1").model_copy(update={"pid": working.pid, "pid_started": None, "status": "running"}))
    followups.follow("r1", working, environment=scrubbed)
    try:
        delivery = await followups.send("r1", "also create f7.txt", environment=scrubbed, message_id="5b0e3c1a-8f2d-4c4e-9a51-0d6f2a7b9c10")

        assert delivery.reads_at == "next_step" and provider.dispatchers == ["r1"]
        working.stdin.close()
        await _until(lambda: agent_queue.items("r1")[-1].state == "replied", "the message was never read")
        assert _replies() == ["got also create f7.txt"] and agent_queue.read_ids("r1") == ["5b0e3c1a-8f2d-4c4e-9a51-0d6f2a7b9c10"]
        assert spawned and set(spawned) == {str(reg.agents_dir())}
    finally:
        working.stdin.close()
        followups.close()


@pytest.mark.parametrize("left", ["pending", "running", "replied"])
@pytest.mark.asyncio
async def test_a_send_asked_again_delivers_what_nothing_took_and_never_redoes_what_was_read(provider, left):
    """The server asks again when its first answer never came: a message nothing took (its
    dispatcher died) is handed over now; one a turn took whose process is gone is settled or sent
    again by its dispatcher; one already answered is left alone."""
    message_id = "0c2f4e6a-1b3d-4f5e-8a7b-9c0d1e2f3a4b"
    first = messaging.queue_message("r1", "still there?", sender="operator", message_id=message_id)  # queued, then nothing ran
    if left != "pending":
        with reg.record_lock("r1"):
            agent_queue.claim_next_locked("r1")  # a turn took it, then its process went away
        if left == "replied":
            agent_queue.mark("r1", first.queue_id, "replied")
    followups = FollowUps(warm=WarmStart(capacity=0))

    again = await followups.send("r1", "still there?", environment=dict(os.environ), message_id=message_id)

    assert again.repeated and again.queue_id == first.queue_id and len(agent_queue.items("r1")) == 1
    if left == "pending":
        await _until(lambda: agent_queue.items("r1")[-1].state == "replied", "the waiting message was never handed over")
        assert _replies() == ["got still there?"]
    else:  # its dispatcher (recorded, not run here) settles or re-sends a taken one; an answered one is left alone
        assert provider.dispatchers == (["r1"] if left == "running" else []) and _replies() == []
    followups.close()


@pytest.mark.asyncio
async def test_a_message_left_at_turn_end_that_nothing_can_start_says_why(provider, monkeypatch, caplog):
    provider.starts_ahead = False  # no child ahead (a fenced run, a CLI that cannot): only a dispatcher could
    monkeypatch.setattr(followup_module, "start_dispatcher", lambda run_id, environment: "could not start worker's dispatcher — no interpreter")
    messaging.queue_message("r1", "still there?", sender="operator")
    await FollowUps(warm=WarmStart(capacity=0)).ready("r1", environment=dict(os.environ))
    assert "no interpreter" in caplog.text and [item.state for item in agent_queue.items("r1")] == ["pending"]


@pytest.mark.asyncio
async def test_a_hand_over_that_fails_leaves_the_message_to_the_dispatcher_once(provider, monkeypatch):
    async def broken(self, process, text):
        raise ConnectionResetError("the child's pipe broke")

    monkeypatch.setattr(run_module.ResumeLaunch, "hand", broken)
    followups = FollowUps(warm=WarmStart(capacity=0))

    delivery = await followups.send("r1", "hello", environment=dict(os.environ))
    agent_queue.dispatch("r1")  # what the dispatcher it started runs

    assert delivery.state == "queued" and provider.dispatchers == ["r1"]
    assert [item.state for item in agent_queue.items("r1")] == ["replied"]
    assert provider.resumed == ["hello"] and _replies() == ["got hello"]


@pytest.mark.asyncio
async def test_a_runner_that_stopped_loses_no_message_and_sends_none_twice(provider):
    """A runner restart (every client upgrade) during a turn, between the claim and the hand-over,
    before the claim, and after a dispatcher's turn it had not settled yet: the next runner's
    `recover`, then each run's dispatcher."""
    followups, env = FollowUps(warm=WarmStart(capacity=0)), dict(os.environ)
    # r1, during a turn: the runner dies once the child has its message; the child ends on its own.
    in_flight = await followups.send("r1", "in flight", environment=env)
    for watcher in list(followups._tasks):
        watcher.cancel()
    await _until(lambda: not reg.get_run("r1").process_running(), "the turn's child did not end")
    # r2, claimed, never handed: the child sees its stdin close with the runner.
    claimed = messaging.queue_message("r2", "never read", sender="operator")
    launch = FollowUps._launch(reg.get_run("r2"), env)
    child = await followups._started(launch)
    assert FollowUps._claim(claimed, child.pid, launch) is not None
    child.stdin.close()
    await child.wait()
    # r3, queued, never claimed.
    queued = messaging.queue_message("r3", "queued", sender="operator")
    # r4, a dispatcher's turn (the message on the command line, no echo) answered; the dispatcher died before settling it.
    dispatched = messaging.queue_message("r4", "dispatched", sender="operator")
    with reg.record_lock("r4"):
        item = agent_queue.claim_next_locked("r4")
        turn = run_module.launch_continuation(provider, reg.get_run("r4"), "vendor", "dispatched", model=None, criterion=None, reasoning=None,
                                              raw_index=item.raw_index or 0, record_locked=True)
    await asyncio.to_thread(turn.wait)

    assert followups.recover([reg.get_run(run_id) for run_id in RUNS], environment=env) == RUNS
    for run_id in RUNS:
        agent_queue.dispatch(run_id)  # what each recovered dispatcher runs

    assert [(item.id, item.state) for run_id in RUNS for item in agent_queue.items(run_id)] == [
        (in_flight.queue_id, "replied"), (claimed.queue_id, "replied"), (queued.queue_id, "replied"), (dispatched.queue_id, "replied")]
    assert provider.resumed == ["dispatched", "never read", "queued"], "a message a child took is settled from its stream, never sent again"
    assert [_replies(run_id) for run_id in RUNS] == [["got in flight"], ["got never read"], ["got queued"], ["got dispatched"]]
