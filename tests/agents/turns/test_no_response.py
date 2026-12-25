"""GUARD: a turn its provider never answered comes back by itself and answers what it was asked, once; the same sentence after the turn
did something is that turn's own failure.

Driven through the real lifecycle on a stand-in program (`standin_silent.py`: each program's own recorded lines, a real subprocess per
turn): `run_agent`, the PC's own pass (`MachineAgents.resume_paused`), the dispatcher's turn (`agent_queue.dispatch`)."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pytest

from galaius.agents import agent_queue, messaging, registry as reg, run as run_module
from galaius.agents.limits import quota, walk
from galaius.agents.providers import PROVIDERS, ClaudeCodeProvider
from galaius.agents.run import run_agent
from tests.agents.turns.standin_silent import NO_RESPONSE
from tests.machine.test_machine_agents import _agents, base   # noqa: F401 — the fixture
from tests.support.agents import QueueProvider, setup_queue, use_policy

STANDIN = Path(__file__).with_name("standin_silent.py")
HIS = reg.PERSON_SENDER
#: Each program, by how it ends a turn its provider never answered.
SILENCES = [("claude", "silent"), ("codex", "silent"), ("codex", "hung_up"), ("mistral", "silent")]


class Driven(NamedTuple):
    """One run on the stand-in: `plan` its turns, `asked` the prompts it was given, `comes_back` the PC's own pass then its dispatcher."""

    launch: Callable[[str, list[str]], object]
    asked: Callable[[], list[str]]
    comes_back: Callable[[str], object]


@pytest.fixture
def driven(monkeypatch: pytest.MonkeyPatch, base: Path, tmp_path: Path) -> Driven:
    plan = tmp_path / "plan.json"
    monkeypatch.setenv("SILENT_PLAN", str(plan))
    monkeypatch.setattr(reg, "NETWORK_RESUME_BACKOFF", (0.0,) * len(reg.NETWORK_RESUME_BACKOFF))   # its length is what bounds the tries
    monkeypatch.setattr(agent_queue, "RESUME_BACKOFF", (0.0, 0.0))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    # Under a live dispatcher a run reads `starting` until its item is settled: how its turn ended is read off its stream alone.
    monkeypatch.setattr(reg, "_in_flight", lambda run: any(item.state == "running" for item in agent_queue.items(run.run_id)))
    reg.cut_resume_since(now=0.0)

    async def launch(program: str, turns: list[str]) -> str:
        real = PROVIDERS[program]

        class Silent(QueueProvider):
            name = program
            auth_home_env = ()
            NO_RESPONSE = real.NO_RESPONSE
            command = lambda self, task, **_: [sys.executable, str(STANDIN), program, task]   # noqa: E731
            resume_command = lambda self, session_id, message, **_: [sys.executable, str(STANDIN), program, message]   # noqa: E731
            parse = lambda self, line, ledger=None: real.parse(line, ledger)   # noqa: E731

        provider = setup_queue(monkeypatch, Silent())
        use_policy(monkeypatch, agents={"tester": "queue-model"}, reasoning={"tester": "medium"}, providers={program: True})
        monkeypatch.setattr(walk, "PROVIDERS", {program: provider})
        monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, **_: (reg.LaunchCandidate(provider=program, model="model-a", rank=0),))
        monkeypatch.setattr(run_module, "_context_of", lambda model, candidates: None)
        monkeypatch.setattr(run_module, "resolve_model", lambda model, env, *, provider, weights="": ({}, model))
        quota.forget()
        plan.write_text(json.dumps(turns), encoding="utf-8")
        handle = await run_agent(None, "THE BRIEF", agent="tester", cwd=str(tmp_path), quota_window=0.1)
        await handle.wait()
        return handle.run_id

    async def comes_back(run_id: str) -> bool:
        back = await _agents(base, tmp_path).resume_paused()
        agent_queue.dispatch(run_id)
        return back == [run_id]

    return Driven(launch, lambda: [json.loads(line) for line in Path(f"{plan}.asked").read_text(encoding="utf-8").splitlines()], comes_back)


def _send(run_id: str, text: str, message_id: str) -> None:
    messaging.queue_message(run_id, text, sender=HIS, message_id=message_id)


def _states(run_id: str) -> dict[str, tuple[str, str]]:
    return {item.message_id: (item.state, item.error) for item in agent_queue.items(run_id) if not item.message_id.startswith(agent_queue.RETRY_ID)}


@pytest.mark.parametrize("program, how", SILENCES)
async def test_a_message_the_model_never_answered_comes_back_by_itself_and_is_answered_once(driven: Driven, program: str, how: str) -> None:
    run_id = await driven.launch(program, ["ok", how, how, "ok"])
    _send(run_id, "HIS WORDS", "m-1")
    agent_queue.dispatch(run_id)
    assert reg.cut_cause(reg.get_run(run_id)) == "no_response" and len(driven.asked()) == 2, "tried again beside the resume that is coming"
    assert _states(run_id) == {"m-1": ("failed", agent_queue.NO_RESPONSE)} and agent_queue.failed_items(run_id) == [], "said not delivered: sent again ahead of his next one"
    assert agent_queue.read_ids(run_id) == ["m-1"]

    assert await driven.comes_back(run_id) and reg.get_run(run_id).status == "failed"   # silent again: the next step
    assert await driven.comes_back(run_id) and reg.get_run(run_id).status == "done"
    retried = driven.asked()[2:]
    assert len(retried) == 2 and all(prompt.count("HIS WORDS") == 1 and reg.NO_RESPONSE_BRIEF in prompt and "git status" not in prompt for prompt in retried)
    assert _states(run_id) == {"m-1": ("replied", "")}, "a reply that covers it leaves it unanswered"
    assert not await driven.comes_back(run_id) and len(driven.asked()) == 4, "answered twice"
    lines = [event for event in reg.read_messages(run_id) if event.text.startswith(reg.NO_RESPONSE_BRIEF)]
    assert len(lines) == 2 and {event.from_run for event in lines} == {reg.CUT_RESUME_SENDER}, "recorded as sent by him"


@pytest.mark.parametrize("program, how", [("claude", "after_tool"), ("claude", "after_thinking"), ("claude", "after_text"), ("codex", "after_tool"),
                                          ("codex", "after_mcp"), ("codex", "after_thinking"), ("codex", "after_text"), ("mistral", "after_tool"), ("mistral", "after_text")])
async def test_the_same_sentence_once_the_turn_did_something_is_its_own_failure(driven: Driven, program: str, how: str) -> None:
    run_id = await driven.launch(program, ["ok", how])
    _send(run_id, "HIS WORDS", "m-1")
    agent_queue.dispatch(run_id)
    run = reg.get_run(run_id)
    assert (run.status, run.stream_digest.produced, reg.cut_cause(run)) == ("failed", True, None)
    assert not await driven.comes_back(run_id) and len(driven.asked()) == 2, "a turn that had begun to act was run again"


async def test_a_first_brief_no_model_answered_comes_back_with_its_words(driven: Driven) -> None:
    run_id = await driven.launch("claude", ["silent", "ok"])
    assert await driven.comes_back(run_id) and reg.get_run(run_id).status == "done"
    assert driven.asked()[1].count("THE BRIEF") == 1 and reg.NO_RESPONSE_BRIEF in driven.asked()[1]


@pytest.mark.parametrize("when", ["during the silent turn", "between two tries", "a retry already queued"])
async def test_a_second_message_is_answered_with_the_first_in_one_turn(driven: Driven, base: Path, tmp_path: Path, when: str) -> None:
    run_id = await driven.launch("claude", ["ok", "silent", "ok"])
    _send(run_id, "FIRST WORDS", "m-1")
    if when == "during the silent turn":
        _send(run_id, "SECOND WORDS", "m-2")
        agent_queue.dispatch(run_id)
    else:
        agent_queue.dispatch(run_id)
        if when == "a retry already queued":
            await _agents(base, tmp_path).resume_paused()
        _send(run_id, "SECOND WORDS", "m-2")
        agent_queue.dispatch(run_id)
    asked = driven.asked()
    assert len(asked) == 3 and asked[2].index("FIRST WORDS") < asked[2].index("SECOND WORDS"), asked[2:]
    assert _states(run_id) == {"m-1": ("replied", ""), "m-2": ("replied", "")}
    assert not await driven.comes_back(run_id) and len(driven.asked()) == 3, "an automatic turn after the one that answered both"


async def test_the_tries_used_up_leave_it_unanswered_until_a_later_reply_covers_it(driven: Driven) -> None:
    tries = len(reg.NETWORK_RESUME_BACKOFF)
    run_id = await driven.launch("claude", ["ok", *["silent"] * (tries + 1), "silent", "ok"])
    _send(run_id, "HIS WORDS", "m-1")
    agent_queue.dispatch(run_id)
    for _ in range(tries):
        assert reg.self_resuming(reg.get_run(run_id)) and await driven.comes_back(run_id)
    assert not await driven.comes_back(run_id), "tried past the backoff's length"
    left = reg.get_run(run_id)
    assert (left.status, left.resumes, reg.self_resuming(left)) == ("failed", None, False)
    assert _states(run_id) == {"m-1": ("failed", agent_queue.NO_RESPONSE)}
    _send(run_id, "HIS WORDS", "m-2")   # « Send again »: the same words, said once; silent too, so it comes back for that message
    agent_queue.dispatch(run_id)
    assert driven.asked()[-1].count("HIS WORDS") == 1
    assert await driven.comes_back(run_id) and reg.get_run(run_id).status == "done"
    assert _states(run_id) == {"m-1": ("replied", ""), "m-2": ("replied", "")}


def test_a_digest_kept_before_it_said_what_its_turn_produced_is_never_run_again() -> None:
    kept = reg.StreamDigest(source="x", ending="error", ending_text=NO_RESPONSE)
    run = reg.AgentRun(run_id="r", provider="claude", name="w", status="failed", finished_at=1.0, exit_code=1, stream_digest=kept)
    assert reg.cut_cause(run) is None
    assert reg.cut_cause(run.model_copy(update={"stream_digest": kept.model_copy(update={"produced": False})})) == "no_response"
    assert ClaudeCodeProvider.cut_of(NO_RESPONSE) is None, "the words alone never say the turn did nothing"
