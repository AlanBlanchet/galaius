"""The native dispatcher (`rust/front`, `hub serve` and `hub park`) with a decider that says what each test scripts: it
starts a turn, collects it, asks again when what a run waits for changed, and keeps no decider meanwhile."""

import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from galaius.agents.turns import deciding
from galaius.config.place_rules import PLACE_RULES

ROOT = Path(__file__).resolve().parents[3]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
pytestmark = [pytest.mark.timeout(120),
              pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")]

#: A decider: what it is asked goes to `asks.jsonl`, and `ANSWER(ask, start, nth)` says what the run waits for.
DECIDER = """\
#!{python}
import json, os, sys, time
sys.path.insert(0, {root!r})
from galaius.agents.turns.deciding import Answer, Host, Rest, Turn
host = Host.taking_streams()
home = {home!r}

def drained(run_id):
    hubs = json.load(open(home + "/agents/#agent-dispatcher.state"))
    hubs["runs"] = {{token: [run for run in runs if run != run_id] for token, runs in hubs["runs"].items()}}
    open(home + "/next", "w").write(json.dumps(hubs))
    os.replace(home + "/next", home + "/agents/#agent-dispatcher.state")
    return Rest(kind="drained")

def turn(ask, code):
    child = host.start(ask.run_id, [sys.executable, "-c", code], cwd=home, env=dict(os.environ), stdin=b"hello")
    return Rest(kind="turn", turn=Turn(run_id=ask.run_id, item_id="i", pid=child.pid, raw_index=0, lifecycle_token="t"))

def decide(ask):
    with open(home + "/asks.jsonl", "a") as asks:
        asks.write(json.dumps({{**ask.model_dump(mode="json"), "by": os.getpid(), "at": time.time()}}) + "\\n")
    nth = len(open(home + "/asks.jsonl").readlines())
{answer}
    return Answer(run_id=ask.run_id, rest=rest, carry=("noted",))

host.serve(decide)
"""


class Scene:
    def __init__(self, home: Path) -> None:
        self.home, self.agents, self.python = home, home / "agents", home / "python"
        self.agents.mkdir(mode=0o700)
        self.gates = json.dumps({"limit": 1, "memory": None, "agents": str(self.agents), "web_runs": str(home / "web.json")})

    def hand(self, *run_ids: str, current: bool = False) -> None:
        hub = {"token": "token", "runtime": "x"} if current else None
        (self.agents / "#agent-dispatcher.state").write_text(json.dumps({"current": hub, "runs": {"token": run_ids}}))

    def decides(self, answer: str) -> None:
        self.python.write_text(DECIDER.format(python=sys.executable, root=str(ROOT), home=str(self.home),
                                              answer=textwrap.indent(textwrap.dedent(answer), "    ")))
        self.python.chmod(0o755)

    def start(self) -> subprocess.Popen:
        return subprocess.Popen(deciding.native_command(str(FRONT), "token", self.gates, str(self.python), None), env={**os.environ, "HOME": str(self.home)})

    def asks(self) -> list[dict]:
        file = self.home / "asks.jsonl"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


@pytest.fixture
def scene(tmp_path) -> Scene:
    return Scene(tmp_path)


def test_a_program_says_whether_it_dispatches(tmp_path):
    other = tmp_path / "front"
    other.write_text("#!/bin/sh\necho 'usage: hub park KEPT GATES PYTHON' >&2\nexit 2\n")
    other.chmod(0o755)
    assert deciding.serves(str(FRONT)) and not deciding.serves(str(other)) and not deciding.serves(str(tmp_path / "none"))


def test_it_starts_a_turn_collects_it_and_ends_with_its_last_run(scene):
    scene.hand("r")
    scene.decides("""\
        rest = turn(ask, "import sys; print(sys.stdin.read()); sys.stderr.write('boom'); sys.exit(3)") if nth == 1 else drained(ask.run_id)
        """)
    assert scene.start().wait(timeout=60) == 0
    first, ended = scene.asks()
    assert (first["kind"], first["carry"], ended["kind"], ended["code"], ended["stderr"], ended["carry"]) == ("look", [], "ended", 3, "boom", ["noted"])
    assert ended["turn"]["lifecycle_token"] == "t"
    assert (scene.agents / "r.raw.jsonl").read_text() == "hello\n"


def test_a_run_let_go_with_a_message_handed_meanwhile_is_looked_at_again(scene):
    scene.hand("r")
    scene.decides("""\
        rest = drained(ask.run_id) if nth > 1 else Rest(kind="drained")   # the state still names it: handed again at once
        """)
    assert scene.start().wait(timeout=60) == 0
    assert [ask["kind"] for ask in scene.asks()] == ["look", "look"]


def test_an_ask_lost_with_its_decider_is_asked_again(scene):
    scene.hand("r")
    scene.decides("""\
        if nth == 1:
            os._exit(1)
        rest = drained(ask.run_id)
        """)
    assert scene.start().wait(timeout=90) == 0
    first, again = scene.asks()
    assert first["kind"] == again["kind"] == "look" and first["by"] != again["by"]
    assert again["at"] - first["at"] >= PLACE_RULES.hub.decider_retry_seconds - 1


def test_a_python_dispatcher_begun_before_it_becomes_it_with_its_children(scene):
    """An older galaius's dispatcher, parking: the same process, its turn's child still its own."""
    scene.hand("r")
    scene.decides("rest = drained(ask.run_id)")
    launcher = textwrap.dedent(f"""\
        import json, os, subprocess, sys, tempfile
        errors = tempfile.TemporaryFile()
        child = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.stderr.write('boom'); sys.stderr.flush(); time.sleep(2); sys.exit(3)"], stderr=errors)
        os.set_inheritable(errors.fileno(), True)
        kept = {{"token": "token", "turns": [{{"run_id": "r", "item_id": "i", "pid": child.pid, "raw_index": 0, "lifecycle_token": "t", "stderr_fd": errors.fileno()}}], "queued": []}}
        os.execv({str(FRONT)!r}, [{str(FRONT)!r}, "hub", "park", json.dumps(kept), {scene.gates!r}, {str(scene.python)!r}])
        """)
    process = subprocess.Popen([sys.executable, "-c", launcher], env={**os.environ, "HOME": str(scene.home)})
    assert process.wait(timeout=60) == 0
    [ended] = scene.asks()
    assert (ended["kind"], ended["code"], ended["stderr"]) == ("ended", 3, "boom"), "asked once, when its turn ended"


def test_no_decider_stays_while_a_turn_works(scene):
    scene.hand("r")
    scene.decides("""\
        rest = turn(ask, "import time; time.sleep(600)") if nth == 1 else drained(ask.run_id)
        """)
    hub = scene.start()
    assert deciding.native(hub.pid) and not deciding.native(os.getpid())
    children = Path(f"/proc/{hub.pid}/task/{hub.pid}/children")
    try:
        until = time.time() + 30
        while not scene.asks() and time.time() < until:
            time.sleep(0.2)
        time.sleep(PLACE_RULES.hub.decider_idle_seconds + 5)
        [child] = children.read_text().split()   # the turn alone
        kept = next(line for line in Path(f"/proc/{hub.pid}/status").read_text().splitlines() if line.startswith("RssAnon"))
        assert int(kept.split()[1]) < 8 * 1024, kept
        os.kill(int(child), 15)
        assert hub.wait(timeout=60) == 0
    finally:
        hub.kill()
    assert scene.asks()[-1]["code"] == -15
