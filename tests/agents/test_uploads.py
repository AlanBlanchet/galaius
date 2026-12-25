"""Agent runs' uploads within one budget (`agent_upload_kbit`): what an agent's command line becomes, and what never keeps a run's relay."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from galaius.agents import run as launcher
from galaius.agents.providers import provider_for
from galaius.host import front, uploads

ROOT = Path(__file__).resolve().parents[2]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
RELAY = "http://galaius-uploads:0f@127.0.0.1:4000"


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
    assert launcher._fenced(["claude", "-p"], None, provider_for("claude"), "run-1") == expected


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
