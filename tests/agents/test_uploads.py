"""Agent runs' uploads within one budget (`agent_upload_kbit`): what an agent's command line becomes, and what never keeps a run's relay."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest

from galaius.agents import run as launcher
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.providers import provider_for
from galaius.agents.registry import AgentRun
from galaius.host import front, uploads

ROOT = Path(__file__).resolve().parents[2]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
RELAY = "http://galaius-uploads:0f@127.0.0.1:4000"


RUN = uploads.Sender(run_id="run-1", conversation="web-1", folder="/work/site")


@pytest.mark.parametrize(("kbit", "program", "takes", "expected"), [
    (0, "/r/galaius-front", True, ["claude", "-p"]),
    (700, None, True, ["claude", "-p"]),
    (700, "/r/galaius-front", False, ["claude", "-p"]),   # the native program of an older runtime
    (700, "/r/galaius-front", True, ["/r/galaius-front", "uploads", "paced", "700", "agents", "claude", "-p"]),
])
def test_an_agent_is_paced_where_a_budget_is_set_and_the_program_does_it(monkeypatch, kbit, program, takes, expected):
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_KBIT", str(kbit))
    monkeypatch.setattr(front, "native_program", lambda: program)
    monkeypatch.setattr(front, "answers", lambda *_: takes)
    assert launcher._fenced(["claude", "-p"], None, provider_for("claude"), RUN) == expected


@pytest.mark.parametrize(("held", "paced"), [
    ("", True), ("run-1", True), ("other, web-1", True), ("/work", True), ("copies, run-1", True),
    ("run-2", False), ("web", False), ("/work/sit", False), ("other", False),
])
def test_a_budget_for_some_runs_leaves_the_others_and_the_copies_alone(monkeypatch, held, paced):
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_KBIT", "700")
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_FOR", held)
    monkeypatch.setattr(front, "native_program", lambda: "/r/galaius-front")
    monkeypatch.setattr(front, "answers", lambda *_: True)
    waited = []
    monkeypatch.setattr(uploads.subprocess, "run", lambda argv, **_: waited.append(argv))
    assert (launcher._fenced(["claude"], None, provider_for("claude"), RUN) != ["claude"]) is paced
    assert b"".join(uploads.copied(b"a copy")) == b"a copy" and bool(waited) is (held in ("", "copies, run-1"))


COMMUNITY = CommunityAgent(entry=uuid4(), kind="agent", title="Reviewer", author="someone/agents", instructions="Review.", digest="0" * 64, nonce="n0nce")


@pytest.mark.parametrize(("origin", "parent", "community", "first"), [
    ("web", None, None, True), ("web", "run-0", None, False), ("web", None, COMMUNITY, False),
    ("pc", None, None, False),   # what a session in an editor started, its caller unknown to the records
])
def test_only_a_conversation_of_the_persons_own_goes_first(origin, parent, community, first):
    run = AgentRun(run_id="run-1", provider="claude", name="", session_id="web-1", cwd="/work/site", origin=origin, parent_run_id=parent, community=community)
    assert run.sender == RUN._replace(person=first)


@pytest.mark.parametrize(("kbit", "program", "takes", "expected"), [
    (0, "/r/front", True, []), (700, None, True, []), (700, "/r/front", False, []),
    (700, "/a b/front", True, ["-o", "ProxyCommand='/a b/front' uploads through 700 last %h:%p"]),
])
def test_an_ssh_waits_its_turn_where_a_budget_is_set(monkeypatch, kbit, program, takes, expected):
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_KBIT", str(kbit))
    monkeypatch.setattr(front, "native_program", lambda: program)
    monkeypatch.setattr(front, "answers", lambda *_: takes)
    assert uploads.ssh_options() == expected


def test_what_a_run_starts_never_keeps_its_relay(monkeypatch):
    theirs = {"HTTPS_PROXY": RELAY, "https_proxy": "http://proxy.example:3128", "PATH": os.environ["PATH"], "HOME": os.environ["HOME"]}
    child = provider_for("claude").child_environment(theirs, mcp_wait_seconds=0)
    assert "HTTPS_PROXY" not in child and child["https_proxy"] == theirs["https_proxy"], "the person's own proxy stays"
    monkeypatch.setenv("HTTPS_PROXY", RELAY)
    uploads.leave_relay()
    assert "HTTPS_PROXY" not in os.environ


@pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")
def test_the_agent_is_the_process_started_with_a_relay_of_its_own(tmp_path):
    seen = "import json, os, sys; print(json.dumps([os.getpid(), os.environ.get('HTTPS_PROXY'), os.environ.get('NO_PROXY'), sys.stdin.read()]))"
    environment = {name: value for name, value in os.environ.items() if name.lower() not in ("https_proxy", "no_proxy")} | {"XDG_RUNTIME_DIR": str(tmp_path)}

    def started(**extra: str) -> tuple[int, list]:
        agent = subprocess.Popen([str(FRONT), "uploads", "paced", "700", "person", sys.executable, "-c", seen], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=environment | extra)
        out, _ = agent.communicate(b"the turn", timeout=60)   # ends though the relay may not have: it holds none of the agent's outputs
        return agent.pid, json.loads(out)

    pid, (own, proxy, direct, turn) = started()
    assert own == pid and turn == "the turn" and direct == "localhost,127.0.0.1,::1" and uploads.without_relay({"HTTPS_PROXY": proxy}) == {}
    assert started(HTTPS_PROXY="http://proxy.example:3128")[1][1:3] == ["http://proxy.example:3128", None]


@pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")
def test_what_goes_through_arrives_whole_no_faster_than_the_budget_and_ends_with_the_other_side(tmp_path):
    """As `ssh -o ProxyCommand` runs it: input to the place, the place's words to the output, over once the place is done."""
    door, sent = socket.create_server(("127.0.0.1", 0)), bytes(range(256)) * 400

    def said_back(link: socket.socket) -> None:
        with link, link.makefile("rb") as heard:
            link.sendall(b"SSH-2.0-here\r\n")
            link.sendall(heard.read())

    def answers() -> None:   # each one: other programs of the computer open its ports too
        while True:
            threading.Thread(target=said_back, args=door.accept()[:1], daemon=True).start()

    threading.Thread(target=answers, daemon=True).start()
    started = time.monotonic()
    done = subprocess.run([str(FRONT), "uploads", "through", "1600", "last", f"127.0.0.1:{door.getsockname()[1]}"], input=sent, capture_output=True, timeout=30,
                          env=os.environ | {"XDG_RUNTIME_DIR": str(tmp_path)})
    assert (done.returncode, done.stdout) == (0, b"SSH-2.0-here\r\n" + sent)
    assert time.monotonic() - started > len(sent) / 200_000 - 0.2   # 1600 kbit/s, less the burst
