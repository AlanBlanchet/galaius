"""A subscription signed in on this PC: its own folder, never the default logins; a run pinned to it
for every turn and child; its usage read from the vendor's own lines; its caps held mid-run."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from galaius_core import AGENT_PROGRAMS, AgentMoveRequest, LoginIdentity, MachineRef, SubscriptionAllowance, SubscriptionChoice, UsageWindow, SubscriptionChoices, SubscriptionLimits

from galaius.agents import agent_queue, registry as reg
from galaius.agents.limits import admission, quota
from galaius.agents.transport.events import AgentEvent
from galaius.agents.providers import PROVIDERS, ClaudeCodeProvider, program_providers
from galaius.agents import run as run_module
from galaius.agents.run import run_agent
from galaius.agents.limits import subscription_watch as watch_module
from galaius.agents.limits.subscription_watch import SubscriptionWatch
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionCapped, SubscriptionRefused
from galaius.host.private_files import PRIVATE_FILES
from galaius.isolation.fence import FenceBind, FenceSpec
from galaius.machine.programs import AgentPrograms
from galaius.machine import agents as machine_agents
from galaius.machine.agents import MachineAgents
from galaius.cli.commands.agents.conversations import agents_resume
from tests.support.agents import read_usage
from tests.support.agents import ScriptedProvider, install_fake_cli, install_provider, use_policy
from tests.support.paths import TESTS

#: Windows keeps no POSIX mode bits (`chmod` sets only the read-only flag).
POSIX_MODES = sys.platform != "win32"
FAKE_CLAUDE = TESTS / "fixtures" / "agents" / "fake_claude.py"
#: Lines as the vendors wrote them (a Claude Code run's stream; a Codex session record), only ids shortened.
CLAUDE_LINE = ('{"type":"rate_limit_event","rate_limit_info":{"status":"allowed","resetsAt":4102448400,"rateLimitType":"five_hour","overageStatus":"rejected",'
               '"overageDisabledReason":"org_level_disabled","isUsingOverage":false,"unifiedWindows":{"five_hour":{"utilization":0.03,"resetsAt":4102448400},'
               '"seven_day":{"utilization":0.93,"resetsAt":4102531200}}},"uuid":"3bddb0b5","session_id":"ff5eac43"}')
CODEX_LINE = ('{"timestamp":"2026-09-22T20:46:43.619Z","type":"event_msg","payload":{"type":"token_count","info":null,"rate_limits":{"limit_id":"codex","limit_name":null,'
              '"primary":{"used_percent":16.0,"window_minutes":10080,"resets_at":4102444800},"secondary":null,"credits":{"has_credits":false,"unlimited":false,"balance":"0"},'
              '"individual_limit":null,"spend_control_reached":null,"plan_type":"prolite","rate_limit_reached_type":null}}}')


def tree(folder: Path) -> str:
    """Every path and byte beneath `folder`, as one digest."""
    digest = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        digest.update(str(path.relative_to(folder)).encode() + (path.read_bytes() if path.is_file() else b"/"))
    return digest.hexdigest()


@pytest.mark.parametrize(("provider", "line", "windows"), [
    ("claude", CLAUDE_LINE, [("five_hour", 3.0, 4102448400), ("weekly", 93.0, 4102531200)]),
    ("codex", CODEX_LINE, [("weekly", 16.0, 4102444800)]),
])
def test_usage_windows_come_from_the_vendors_own_lines(provider: str, line: str, windows: list) -> None:
    event = PROVIDERS[provider].parse(line)
    assert event.kind == "rate_limit"
    assert [(window.window, window.used_percent, window.resets_at.timestamp()) for window in event.windows] == windows


def test_a_subscription_signs_in_and_out_in_its_own_folder_and_the_default_logins_never_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = Path.home()
    for folder, name in ((home / ".claude", ".credentials.json"), (home / ".codex", "auth.json")):
        folder.mkdir()
        (folder / name).write_text('{"email": "owner@example.com"}')
        (folder / "settings.json").write_text("{}")
    before = tree(home / ".claude"), tree(home / ".codex")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    install_fake_cli(bin_dir, "claude", FAKE_CLAUDE)
    path = os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent)))
    monkeypatch.setenv("PATH", path)
    monkeypatch.setattr(AgentPrograms, "poll_seconds", 0.05)
    monkeypatch.setattr(AgentPrograms, "installable", staticmethod(lambda: (PROVIDERS["claude"],)))
    programs = AgentPrograms(environment={"PATH": path, "HOME": str(home)}, log_path=tmp_path / "programs.log")
    subscription_id = uuid4()

    assert programs.install("claude", subscription_id).step == "signing_in"
    deadline = time.monotonic() + 10
    while (state := next(item for item in programs.states() if item.subscription_id == subscription_id)).step == "signing_in" and time.monotonic() < deadline:
        time.sleep(0.05)
    folder = Subscription.of(subscription_id).folder
    default = next(item for item in programs.states() if item.subscription_id is None)
    assert (state.step, state.account) == ("ready", "second@example.com") and len(state.login) == 16 and state.login != default.login
    assert (not POSIX_MODES or folder.stat().st_mode & 0o777 == 0o700) and (folder / ".credentials.json").exists()
    assert default.account == "owner@example.com"
    programs.sign_out("claude", subscription_id)
    assert not folder.exists()
    assert (tree(home / ".claude"), tree(home / ".codex")) == before


def test_two_subscriptions_in_one_launch_are_two_login_checks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    install_fake_cli(bin_dir, "claude", FAKE_CLAUDE)
    path = os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent)))
    monkeypatch.setenv("PATH", path)
    log = tmp_path / "status.log"
    first, second = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "claude")
    for subscription in (first, second):
        (subscription.folder / ".credentials.json").write_text('{"email": "signed@example.com"}')
    claude = ClaudeCodeProvider()
    for subscription in (first, second, first):
        asyncio.run(claude.authenticated({"PATH": path, "HOME": str(Path.home()), "CLAUDE_STATUS_LOG": str(log), **subscription.overlay()}))
    assert log.read_text().splitlines() == [str(first.folder), str(second.folder)]


class _Codex(ScriptedProvider):
    """A Codex-named child saying which login folder it runs with."""

    name = "codex"
    auth_home_env = ("CODEX_HOME",)
    first_files = PROVIDERS["codex"].first_files
    script = (
        'import json,os\n'
        'print(json.dumps({"type":"assistant","message":{"content":[{"type":"text","text":os.environ.get("CODEX_HOME","")}]}}), flush=True)\n'
        'print(json.dumps({"type":"result","subtype":"success","is_error":False,"usage":{"output_tokens":1},"session_id":"SID"}), flush=True)\n'
    )


@pytest.mark.asyncio
async def test_a_run_and_its_child_run_in_the_subscription_folder_never_the_default_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    install_provider(monkeypatch, _Codex())
    subscription = Subscription.create(uuid4(), "codex")
    assert Subscription.create(uuid4(), "claude").overlay().keys() == {"CLAUDE_CONFIG_DIR"}

    parent = await run_agent(None, "p", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"},
                             subscription=RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits(weekly_percent=80)))
    child = await run_agent(None, "c", agent="tester", cwd=str(tmp_path), parent_run_id=parent.run_id, environment={"PATH": "/usr/bin:/bin"})
    for handle in (parent, child):
        await asyncio.wait_for(handle.wait(), timeout=30)
        said = [event.text for event in reg.read_events(handle.run_id) if event.kind == "text"]
        assert said == [str(subscription.folder)] and reg.get_run(handle.run_id).subscription_id == subscription.id
    assert (subscription.folder / "config.toml").read_text() == 'cli_auth_credentials_store = "file"\n'


class _Claude(_Codex):
    """A Claude-named child saying which login folder it runs with."""

    name = "claude"
    auth_home_env = ("CLAUDE_CONFIG_DIR",)
    script = _Codex.script.replace("CODEX_HOME", "CLAUDE_CONFIG_DIR")


@pytest.mark.asyncio
async def test_each_candidate_runs_on_its_own_providers_subscription_and_the_run_keeps_the_one_it_started_on(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """His order puts Codex first, the role ranks Claude only: it runs on his Claude subscription, never refused for
    the Codex one; a provider he named none of runs on the PC's own login; a capped one is passed over, and when it
    stood alone the refusal says the cap."""
    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Claude, "definition_path", lambda self, agent: definition)
    for provider in (_Codex(), _Claude()):
        install_provider(monkeypatch, provider)
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fixture-model", rank=0),))
    codex, claude = Subscription.create(uuid4(), "codex"), Subscription.create(uuid4(), "claude")
    choice = lambda held, **limits: SubscriptionChoice(provider=held.provider, subscription_id=held.id, limits=SubscriptionLimits(**limits))  # noqa: E731
    launch = lambda choices: run_agent(None, "go", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"},  # noqa: E731
                                       choices=SubscriptionChoices(subscriptions=choices))
    for choices, folder, pinned in (((choice(codex), choice(claude)), str(claude.folder), claude.id), ((choice(codex),), "", None)):
        handle = await launch(choices)
        await asyncio.wait_for(handle.wait(), timeout=30)
        said = [event.text for event in reg.read_events(handle.run_id) if event.kind == "text"]
        assert said == [folder] and reg.get_run(handle.run_id).subscription_id == pinned
    # Fenced, the started candidate's login folder is the only one bound: every other chosen one is closed.
    fence = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "state", providers=("claude", "codex"))
    closed = Subscription.root() / Subscription.CLOSED
    shut = {name: closed / name for name in PROVIDERS if name != "claude"}  # every other program's folder, the key programs' too
    for choices, homes in (((choice(codex), choice(claude)), {"claude": claude.folder, **shut}), ((choice(codex),), {"codex": closed / "codex"})):
        handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"}, fence=fence,
                                 choices=SubscriptionChoices(subscriptions=choices))
        await asyncio.wait_for(handle.wait(), timeout=30)
        assert reg.get_run(handle.run_id).fence.homes == homes
    claude.observe((UsageWindow(window="weekly", used_percent=85, observed_at=datetime.now(UTC)),))
    # This PC's own login the same account as the capped one: his stop is never walked round through it (another account of his takes
    # the start: `test_sub_handover`).
    quota.note_login("claude", quota.noted_login("claude", claude.id) or "1" * 16)
    quota.note_login("claude", quota.noted_login("claude", None), subscription=claude.id)
    with pytest.raises(SubscriptionCapped) as capped:  # its only provider is capped: never its default login instead
        await launch((choice(codex), choice(claude, weekly_percent=80)))
    assert (capped.value.refusal.reason, capped.value.refusal.cap.cap_percent) == ("capped", 80)
    spare = Subscription.create(uuid4(), "claude")  # his second Claude subscription: the walk falls back to it, never to the default login
    handle = await launch((choice(codex), choice(claude, weekly_percent=80), choice(spare)))
    await asyncio.wait_for(handle.wait(), timeout=30)
    record = reg.get_run(handle.run_id)
    assert ([event.text for event in reg.read_events(handle.run_id) if event.kind == "text"], record.subscription_id) == ([str(spare.folder)], spare.id)
    with pytest.raises(SubscriptionRefused) as elsewhere:  # a subscription offered as another provider's login is never run as this one
        await launch((SubscriptionChoice(provider="claude", subscription_id=codex.id, limits=SubscriptionLimits()),))
    assert elsewhere.value.refusal.reason == "not_signed_in" and "codex login, never claude" in str(elsewhere.value)
    with pytest.raises(SubscriptionRefused) as missing:  # its only provider's subscription is not on this PC: said so, typed
        await launch((SubscriptionChoice(provider="claude", subscription_id=uuid4(), limits=SubscriptionLimits()),))
    assert missing.value.refusal.reason == "not_signed_in"


@pytest.mark.asyncio
@pytest.mark.parametrize(("first", "second", "runs_on", "own"), [
    ("usage", None, "second", "open"),         # the first account at its weekly limit: the start runs on the second
    ("lost", None, "second", "open"),          # a lost first login is asked again after the spare, never ahead of it
    ("usage", "usage", "first", "usage"),      # both held and the PC's own login too: it waits for the one reopening first (the first, at +600 s)
    ("usage", "capped", "first", "open"),      # the spare at his cap: it waits for the held one, never refused for it, never run on the PC's login
    ("refuses", None, "second", "open"),       # his first refuses the start naming its reopening: the same model on his second
    ("usage", "usage", "own", "open"),         # both held, the PC's own login has usage: it runs there, never waits (owner 2026-11-20 « never dissalow if i have any form of usage »)
    ("lost", "lost", "own", "open"),           # both signed out, the PC's own login answers: it runs there, never on a login that is not signed in
    ("lost", "usage", "own", "open"),
])
async def test_a_held_login_never_hides_his_next_subscription(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str, second: str | None, runs_on: str, own: str) -> None:
    """A provider offered several of his logins runs on the first one able to start; all held, it runs on this PC's own login
    while that has usage, else the start waits in line for the earliest reopening (`admission.Paused`) instead of being refused."""
    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Claude, "definition_path", lambda self, agent: definition)
    logins = {"first": Subscription.create(uuid4(), "claude"), "second": Subscription.create(uuid4(), "claude")}
    provider = _Claude()
    if first == "refuses":  # Claude Code's own rejected line, on the first login only
        rejected = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "seven_day", "resetsAt": int(time.time()) + 7200}})
        provider.script = f"import os,sys\nif os.environ.get('CLAUDE_CONFIG_DIR') == {str(logins['first'].folder)!r}:\n    print({rejected!r}, flush=True); sys.exit(1)\n" + _Claude.script
    install_provider(monkeypatch, provider)
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fixture-model", rank=0), reg.LaunchCandidate(provider="claude", model="lower-model", rank=1)))
    limits = {"first": SubscriptionLimits(), "second": SubscriptionLimits()}
    for name, state in (("first", first), ("second", second)):
        if state == "usage":
            quota.pause_login("claude", "usage_limit", subscription=logins[name].id, until=time.time() + (600 if name == "first" else 3600))
        elif state == "lost":
            quota.pause_login("claude", "login_lost", subscription=logins[name].id)
        elif state == "capped":
            logins[name].observe((UsageWindow(window="weekly", used_percent=85, observed_at=datetime.now(UTC)),))
            limits[name] = SubscriptionLimits(weekly_percent=80)
    if own == "usage":
        quota.pause_login("claude", "usage_limit", until=time.time() + 7200)
    else:
        read_usage(None)   # this PC's own login, walked to, runs only read under every share
    choices = SubscriptionChoices(subscriptions=tuple(SubscriptionChoice(provider="claude", subscription_id=logins[name].id, limits=limits[name]) for name in ("first", "second")))
    launch = run_agent(None, "go", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"}, choices=choices)
    if runs_on != "first" or first != "usage" or second is None:   # "first" is the held one it waits for
        handle = await launch
        await asyncio.wait_for(handle.wait(), timeout=30)
        record = reg.get_run(handle.run_id)
        assert (record.subscription_id, record.model) == (logins[runs_on].id if runs_on != "own" else None, "fixture-model")
        return
    with pytest.raises(admission.Paused) as paused:
        await launch
    waited = [logins[runs_on].id] if second != "usage" else [logins["first"].id, logins["second"].id, None]   # every held login, the first to reopen ahead
    assert [hold.subscription for hold in paused.value.holds] == waited


@pytest.mark.parametrize(("parent", "asked", "named", "pinned"), [
    ("x", None, "x", "x"),          # a child asking none inherits its parent's
    ("x", "y", "x", "y"),           # a child asking another runs there (owner 2026-10-30 « stop making hard rules like that »)
    ("lent", "y", None, None),      # a child of a member's run on a lent PC runs on none of its logins
    ("x", None, "y", None),         # an environment naming another folder is refused
    (None, None, "x", None),        # a default-login parent's child naming a subscription folder is refused
    (None, "x", None, "x"),         # a start from the web on its subscription
])
def test_a_child_runs_on_its_parents_subscription_unless_it_asks_another(parent, asked, named, pinned) -> None:
    folders = {name: Subscription.create(uuid4(), "claude") for name in ("x", "y")}
    run = {name: RunSubscription(subscription_id=folders[name].id, limits=SubscriptionLimits()) for name in folders} | {"lent": RunSubscription(lent=True)}
    environment = {"CLAUDE_CONFIG_DIR": str(folders[named].folder)} if named else {}
    resolve = lambda: RunSubscription.resolve(run.get(asked), parent=run.get(parent), child=parent is not None or asked is None and named is not None,
                                              environment=environment)
    if pinned is None:
        with pytest.raises(SubscriptionRefused):
            resolve()
    else:
        assert resolve().subscription_id == folders[pinned].id


@pytest.mark.parametrize(("at_cap", "stopped"), [("finish", False), ("cut", True)])
def test_a_cap_reached_mid_run_holds_or_cuts_and_an_allowance_lets_it_go_on(at_cap: str, stopped: bool) -> None:
    subscription = Subscription.create(uuid4(), "claude")
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)  # stop() ends its whole group
    try:
        run = reg.register(run_id=str(uuid4()), pid=worker.pid, provider="claude", name="w",
                           subscription=RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits(five_hour_percent=2, weekly_percent=80, at_cap=at_cap)))
        reading = PROVIDERS["claude"].parse(CLAUDE_LINE)
        reg.subscription_heard(run, [AgentEvent(kind="text", text="working"), reading])
        held = reg.get_run(run.run_id)
        assert (held.subscription.capped.window, held.subscription.capped.used_percent, held.subscription.capped.at_cap) == ("weekly", 93.0, at_cap)
        assert (held.status == "stopped") is stopped
        with pytest.raises(SubscriptionCapped, match="93% of its weekly window, its cap is 80%"):
            held.subscription.check()  # no next turn while the week stays at its cap
        reg.merge_subscription(run.run_id, allowance=SubscriptionAllowance(window="weekly", up_to_percent=95), capped=None)
        with pytest.raises(SubscriptionCapped, match="3% of its five hour window, its cap is 2%"):
            reg.get_run(run.run_id).subscription.check()  # the week's allowance never lifts the five hours' cap
        reg.merge_subscription(run.run_id, limits=SubscriptionLimits(weekly_percent=80, at_cap=at_cap))
        reg.get_run(run.run_id).subscription.check()
    finally:
        worker.kill()
        worker.wait()


def test_a_fenced_run_binds_its_subscriptions_credential_and_no_other_login(tmp_path: Path) -> None:
    subscription = Subscription.create(uuid4(), "claude")
    (subscription.folder / ".credentials.json").write_text("{}")
    for folder, name in ((".claude", ".credentials.json"), (".codex", "auth.json")):
        (Path.home() / folder).mkdir()
        (Path.home() / folder / name).write_text("{}")
    work = tmp_path / "work"
    work.mkdir()
    pinned = RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits())
    fence = FenceSpec(working_directory=work, start=work, state=tmp_path / "state", providers=("claude", "codex"), homes=pinned.homes()).build()
    credential = subscription.folder / ".credentials.json"
    assert FenceBind(source=credential, target=credential, writable=False) in fence.binds
    assert not any(bind.source.is_relative_to(Path.home() / folder) for bind in fence.binds for folder in (".claude", ".codex"))
    assert len({bind.target for bind in fence.binds if bind.writable}) == len([bind for bind in fence.binds if bind.writable])


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no parent walk (`registry.ancestor_run`)")
@pytest.mark.asyncio
async def test_a_launch_inside_a_pinned_run_stays_on_its_subscription_whatever_its_environment_says(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run this process descends from (here: pytest's own parent, registered as a pinned run)
    holds a launch with no parent id and no login variable to that run's subscription."""
    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    install_provider(monkeypatch, _Codex())
    subscription = Subscription.create(uuid4(), "codex")
    holder = reg.register(run_id=str(uuid4()), pid=os.getppid(), provider="codex", name="holder",
                          subscription=RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits()))
    assert reg.ancestor_run().run_id == holder.run_id
    child = await run_agent(None, "c", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"})
    await asyncio.wait_for(child.wait(), timeout=30)
    assert [event.text for event in reg.read_events(child.run_id) if event.kind == "text"] == [str(subscription.folder)]


@pytest.mark.parametrize("fenced", [False, True])
def test_codex_usage_is_read_from_its_session_record_and_reported_once_sent(tmp_path: Path, fenced: bool) -> None:
    """Unfenced, Codex keeps its session record in the subscription folder; fenced, in the run's own
    private state (`FenceSpec.sessions`)."""
    subscription = Subscription.create(uuid4(), "codex")
    fence = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "state", providers=("codex",)) if fenced else None
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        run = reg.register(run_id=str(uuid4()), pid=worker.pid, provider="codex", name="w", provider_session_id="5e6f7a8b-1111-7222-8333-444455556666",
                           subscription=RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits()), fence=fence)
        sessions = fence.sessions("codex")[0] if fence is not None else subscription.folder / "sessions"
        record = sessions / "2026" / "09" / "22" / f"rollout-2026-09-22T20-46-43-{run.provider_session_id}.jsonl"
        record.parent.mkdir(parents=True)
        record.write_text('{"type":"session_meta","payload":{}}\n' + CODEX_LINE + "\n")
        watch = SubscriptionWatch()
        watch.heard()
        assert [(window.window, window.used_percent) for window in subscription.usage()] == [("weekly", 16.0)]
        assert subscription.pools() == ()   # another vendor's line is never read as a model family's pool
        now = datetime.now(UTC)
        report = watch.report(now)
        assert watch.report(now) == report  # a report not sent yet is due again
        watch.sent(report, now)
        assert watch.report(now) is None
    finally:
        worker.kill()
        worker.wait()


def test_a_folder_with_a_broken_state_file_still_has_its_token_masked_and_is_said_once_per_change(caplog: pytest.LogCaptureFixture) -> None:
    """Said once per change of why: 2026-11-03 one folder never signed in here logged 9,151 lines in 3 h."""
    subscription = Subscription.create(uuid4(), "claude")
    token = "sk-ant-oat01-" + "k" * 48
    (subscription.folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": token}}))
    subscription.state_path.write_text("{not json")
    with caplog.at_level("DEBUG", logger="galaius.agents.limits.subscriptions"):
        assert Subscription.all() == () and Subscription.all() == () and token in Subscription.tokens()
        subscription.state_path.unlink()
        assert Subscription.all() == () and Subscription.all() == ()
    said = [(record.levelname, record.getMessage()) for record in caplog.records if "no readable state" in record.getMessage()]
    # a broken file is a warning; a folder never signed in here is only an unfinished sign-in: no warning in every shell (2026-11-23)
    assert [level for level, _ in said] == ["WARNING", "DEBUG"] and "not signed in" in said[1][1]


def test_a_subscription_takes_the_owners_hooks_permissions_and_instructions_and_nothing_else() -> None:
    home = Path.home()
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    (home / ".claude" / "hooks").mkdir()
    (home / ".claude" / "hooks" / "stop.sh").write_text("#!/bin/sh\nexit 0\n")
    (home / ".claude" / "hooks" / "stop.sh").chmod(0o700)
    (home / ".claude" / "hooks" / "turn-end-asks.md").write_text("the gate's asks, read from beside it\n")
    (home / ".claude" / "hooks" / "lib").mkdir()
    (home / ".claude" / "hooks" / "lib" / "common.py").write_text("SHARED = 1\n")
    (home / ".claude" / "hooks" / "codex-agent-policy.sh").write_text("#!/bin/sh\nexit 0\n")
    (home / ".claude" / "settings.json").write_text(json.dumps({
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "~/.claude/hooks/stop.sh"},
                                      {"type": "command", "command": "python3 $HOME/.claude/.credentials.json"}]}]},
        "permissions": {"allow": ["Bash(git:*)"]},
        "env": {"ANTHROPIC_API_KEY": "sk-owner"}, "apiKeyHelper": "~/bin/key", "model": "owner-model"}))
    (home / ".claude" / "CLAUDE.md").write_text("owner instructions\n")
    (home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth": {"accessToken": "owner"}}')
    (home / ".codex" / "AGENTS.md").write_text("owner codex instructions\n")
    (home / ".codex" / "hooks.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": "$HOME/.claude/hooks/codex-agent-policy.sh"}]}]}, "other": "never taken"}))
    before = tree(home / ".claude"), tree(home / ".codex")
    claude, codex = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "codex")
    (claude.folder / "settings.json").write_text(json.dumps({"statusLine": {"type": "command", "command": "own"}, "env": {"KEPT": "1"}}))

    for subscription in (claude, codex):
        subscription.adopt({"HOME": str(home), **subscription.overlay()})  # as inside a pinned run: its variable names the folder

    settings = json.loads((claude.folder / "settings.json").read_text())
    folder = claude.folder.as_posix()
    assert settings == {"statusLine": {"type": "command", "command": "own"}, "env": {"KEPT": "1"}, "permissions": {"allow": ["Bash(git:*)"]},
                        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": f"{folder}/hooks/stop.sh"},
                                                      {"type": "command", "command": f"python3 {folder}/.credentials.json"}]}]}}
    assert ".claude/" not in json.dumps(settings["hooks"]) and (not POSIX_MODES or (claude.folder / "hooks" / "stop.sh").stat().st_mode & 0o700 == 0o700)
    source = home / ".claude" / "hooks"
    assert all((claude.folder / "hooks" / path.relative_to(source)).read_bytes() == path.read_bytes() for path in source.rglob("*") if path.is_file())
    codex_hooks = json.loads((codex.folder / "hooks.json").read_text())
    assert ".claude/" not in json.dumps(codex_hooks) and codex_hooks["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == f"{codex.folder.as_posix()}/hooks/codex-agent-policy.sh"
    assert "other" not in codex_hooks and (codex.folder / "hooks" / "codex-agent-policy.sh").is_file()
    assert (claude.folder / "CLAUDE.md").read_text() == "owner instructions\n" and (codex.folder / "AGENTS.md").read_text() == "owner codex instructions\n"
    assert not (claude.folder / ".credentials.json").exists() and not (codex.folder / "auth.json").exists()
    assert (tree(home / ".claude"), tree(home / ".codex")) == before


def test_two_writers_of_one_hook_at_once_both_land_and_an_unchanged_one_is_left_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-08: two resumes in one process wrote the same hook through one temporary named by the process id; the
    second rename found it gone and the resume was refused (« [Errno 2] … .delivery-gate.py.<pid>.tmp »)."""
    from galaius.agents.limits import subscriptions

    subscription = Subscription.create(uuid4(), "claude")
    hook = subscription.folder / "hooks" / "delivery-gate.py"
    hook.parent.mkdir(parents=True)
    both_written = threading.Barrier(2, timeout=5)
    renamed = subscriptions.replace_held_open

    def rename_once_both_wrote(source: Path, target: Path) -> None:
        both_written.wait()   # each writer's temporary is on disk before either renames
        renamed(source, target)

    monkeypatch.setattr(subscriptions, "replace_held_open", rename_once_both_wrote)
    failed: list[BaseException] = []

    def write(content: bytes) -> None:
        try:
            Subscription._replace(hook, content)
        except BaseException as error:  # noqa: BLE001 - the failure is the finding
            failed.append(error)

    writers = [threading.Thread(target=write, args=(content,)) for content in (b"print('a')\n", b"print('b')\n")]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()
    assert failed == [] and hook.read_bytes() in (b"print('a')\n", b"print('b')\n")
    assert [path.name for path in hook.parent.iterdir()] == ["delivery-gate.py"]   # no temporary left behind
    monkeypatch.setattr(subscriptions, "replace_held_open", lambda source, target: pytest.fail("an unchanged hook is rewritten"))
    Subscription._replace(hook, hook.read_bytes())


def test_a_subscription_takes_the_owners_memory_notes_and_synced_skills_never_over_a_newer_one_never_a_session() -> None:
    """2026-11-23: the web conversation's folder held no memory note and no synced skill (13 of its 60 skills) while the editor's
    default login held them: every app turn started without. Notes and skills only; a transcript beside them never moves
    (`NEVER_ADOPTED`). The guard counts what each side holds, never one name."""
    home = Path.home()
    notes = home / ".claude" / "projects" / "-work-project" / "memory"
    notes.mkdir(parents=True)
    (notes / "MEMORY.md").write_text("- [deploy](deploy.md)\n")
    (notes / "deploy.md").write_text("deploy every slice\n")
    (notes / "topic").mkdir()
    (notes / "topic" / "deep.md").write_text("nested\n")
    (notes.parent / "session.jsonl").write_text("{}\n")
    synced = home / ".claude" / "skills" / "synced" / "org_account"
    (synced / "docx").mkdir(parents=True)
    (synced / "docx" / "SKILL.md").write_text("docx skill\n")
    (synced / "manifest.json").write_text("{}\n")
    subscription = Subscription.create(uuid4(), "claude")
    kept = subscription.folder / "projects" / "-work-project" / "memory"
    kept.mkdir(parents=True)
    (kept / "deploy.md").write_text("written by a run here\n")
    os.utime(kept / "deploy.md", (time.time() + 60,) * 2)
    subscription.adopt({"HOME": str(home), **subscription.overlay()})
    assert (kept / "MEMORY.md").read_text() == "- [deploy](deploy.md)\n" and (kept / "topic" / "deep.md").read_text() == "nested\n"
    assert (kept / "deploy.md").read_text() == "written by a run here\n"
    assert not (kept.parent / "session.jsonl").exists()
    held = lambda root: sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() and ("memory" in path.parts or "synced" in path.parts))
    assert len(held(subscription.folder)) == len(held(home / ".claude")) == 5   # 3 notes + docx skill + manifest, the one rewritten note counted once
    (notes / "MEMORY.md").write_text("- [deploy](deploy.md)\n- [more](more.md)\n")
    os.utime(notes / "MEMORY.md", (time.time() + 120,) * 2)
    subscription.adopt({"HOME": str(home), **subscription.overlay()})
    assert "more.md" in (kept / "MEMORY.md").read_text()
    codex = Subscription.create(uuid4(), "codex")
    codex.adopt({"HOME": str(home), **codex.overlay()})
    assert not (codex.folder / "projects").exists()


def test_continuing_on_another_subscription_carries_the_session_never_a_credential_and_pins_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """Contract A9: his « Continuer sur Claude pro » after a usage limit copies that session's transcript from A's folder
    to B's (nothing else, never a credential), pins the run to B; a Codex login is never a target of a Claude session; a
    turn asked while a cap or the vendor's limit holds is refused typed, with when it reopens."""
    a, b, codex = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "codex")
    session, cwd = str(uuid4()), tmp_path / "project"
    transcript = ClaudeCodeProvider.project_folder(a.folder, cwd) / f"{session}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type":"user","message":"go"}\n', encoding="utf-8")
    (a.folder / ".credentials.json").write_text('{"token":"A"}', encoding="utf-8")
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(cwd), started_at=1.0, finished_at=2.0, status="failed", provider_session_id=session,
                              subscription=RunSubscription(subscription_id=a.id, limits=SubscriptionLimits())))
    move = lambda target: AgentMoveRequest(id=uuid4(), machine=MachineRef(id=uuid4()), workspace_id=uuid4(), initiator_account=uuid4(), expires_at=datetime.now(UTC),  # noqa: E731
                                           signature="0" * 64, run_id=UUID(run_id), subscription_id=target.id, limits=SubscriptionLimits(weekly_percent=90))
    with pytest.raises(SubscriptionRefused) as other:
        MachineAgents._carry(reg.get_run(run_id), move(codex))
    assert other.value.refusal.reason == "pinned_elsewhere"
    raw = reg.raw_events_path(run_id)
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text('{"type":"rate_limit_event","rate_limit_info":{"unifiedWindows":{"seven_day":{"utilization":0.97}}}}\n', encoding="utf-8")  # A's reading
    moved = MachineAgents._carry(reg.get_run(run_id), move(b))
    watch = SubscriptionWatch()
    assert watch._appended(raw, moved.usage_from[str(raw)]) == []  # A's 97 % never reaches B's run nor B's usage
    with raw.open("a", encoding="utf-8") as stream:
        stream.write('{"type":"result"}\n')
    assert watch._appended(raw, moved.usage_from[str(raw)]) == ['{"type":"result"}']
    carried = ClaudeCodeProvider.project_folder(b.folder, cwd) / f"{session}.jsonl"
    assert carried.read_bytes() == transcript.read_bytes() and not (b.folder / ".credentials.json").exists()
    assert moved.subscription == RunSubscription(subscription_id=b.id, limits=SubscriptionLimits(weekly_percent=90))
    fence = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "state", providers=("claude", "codex"), homes=RunSubscription.of(
        SubscriptionChoice(provider="claude", subscription_id=a.id, limits=SubscriptionLimits())).homes())
    (fence.state / "claude").mkdir(parents=True)
    (fence.state / "claude" / ".claude.json").write_text('{"oauthAccount": "A"}', encoding="utf-8")
    rehomed = fence.rehomed(moved.subscription.homes())  # a fenced run moved to B never keeps A's account copy
    assert rehomed.homes["claude"] == b.folder and not (fence.state / "claude" / ".claude.json").exists()
    b.observe((UsageWindow(window="weekly", used_percent=95, observed_at=datetime.now(UTC)),))
    with pytest.raises(SubscriptionCapped):  # his own cap refuses his press
        moved.prepare_continue()
    # His editor-launched run's page resumes through `galaius agents resume`: refused the same way, typed on stderr, nothing queued.
    reg.save_run(moved)
    monkeypatch.setattr(reg, "get_run", lambda run_id: moved)
    with pytest.raises(SystemExit) as stopped:
        agents_resume([run_id])
    said = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert (stopped.value.code, said["refusal"]["kind"], said["refusal"]["reason"]) == (1, "subscription", "capped")
    # A vendor's usage limit never refuses it (« resumes at 13:40 » refused while the login already answered):
    # what this PC remembers against that login is dropped, the vendor answers the turn.
    # With another login of his open, its turn goes there instead (`registry.carry_to`) and this one's notes stand.
    unpinned = moved.model_copy(update={"subscription": None})
    refused = "You've hit your session limit · resets 1:40pm (Europe/Paris)"
    for login in (None, a.id, b.id):
        quota.record_refusal(unpinned.provider, unpinned.model, said=refused, subscription=login)
    unpinned.prepare_continue()
    assert quota.blocked_until(unpinned.provider, unpinned.model) is None
    assert quota.blocked_until(unpinned.provider, unpinned.model, subscription=a.id) is not None
    quota.forget_login(unpinned.provider, subscription=a.id)
    read_usage(a)   # a login the walk may take: its usage read under every share
    quota.record_refusal(unpinned.provider, unpinned.model, said=refused)
    unpinned.prepare_continue()
    assert quota.blocked_until(unpinned.provider, unpinned.model) is not None, "login a is open: the turn goes there, no note of the PC's own login is dropped"


@pytest.mark.parametrize("case", ["held by the pc login", "newest of two logins", "signed out and in again", "unpinned, sent from a pinned run",
                                  "a newer file stays", "fenced", "codex, signed out and in again", "lent", "nowhere",
                                  "deleted, written again from its stream", "deleted, killed mid-call", "codex, deleted with its stream"])
def test_a_resumed_turn_finds_its_session_in_whichever_login_folder_holds_it(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """« No conversation found », again and again on one conversation. Its login was signed out and in again
    from the web (the folder, transcripts included, removed), and a PC-login run messaged from a pinned run resumed under the
    sender's login. A turn resumes in the folder its run is pinned to (its fence's state when fenced), never the sender's,
    with its session carried there when missing from wherever this PC holds it (the newest copy, a signed-out login's kept
    sessions included, never over a newer file), Claude's and Codex's alike; a member's lent run never looks in the owner's
    logins; held nowhere, refused typed once, never relaunched.
    2026-11-09: a session deleted with its login folder before sessions were kept — written again from the run's
    own stream (its prompts in place, a call its killed turn never answered left out) and resumed; a CLI that cannot
    rebuild it is refused saying so."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    codex = case.startswith("codex")
    program, cwd, session = PROVIDERS["codex" if codex else "claude"], tmp_path / "project", str(uuid4())
    pc_login, a, b = tmp_path / ".claude", Subscription.create(uuid4(), "codex" if codex else "claude"), Subscription.create(uuid4(), "claude")
    record = lambda home: (home / "sessions" / "2026" / "11" / "09" / f"rollout-2026-11-09T00-00-00-{session}.jsonl" if codex  # noqa: E731
                           else ClaudeCodeProvider.project_folder(home, cwd) / f"{session}.jsonl")

    def held(home: Path, text: str, at: float) -> None:
        record(home).parent.mkdir(parents=True, exist_ok=True)
        record(home).write_text(text, encoding="utf-8")
        os.utime(record(home), (at, at))

    pinned = (RunSubscription(lent=True) if case == "lent" else None if case in {"unpinned, sent from a pinned run", "fenced"}
              else RunSubscription(subscription_id=a.id, limits=SubscriptionLimits()))
    fence = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "state", providers=(program.name,)) if case in {"fenced", "lent"} else None
    run = reg.AgentRun(run_id=session, provider=program.name, name="r", cwd=str(cwd), started_at=1.0, finished_at=2.0, status="done", provider_session_id=session,
                       subscription=pinned, fence=fence)
    environment = {"HOME": str(tmp_path), "PATH": os.environ.get("PATH", "")}
    if case in {"held by the pc login", "fenced", "lent"}:
        held(pc_login, "pc\n", 1_000)
    elif case == "newest of two logins":
        held(pc_login, "old\n", 1_000)
        held(b.folder, "new\n", 2_000)
    elif case in {"signed out and in again", "codex, signed out and in again"}:
        held(a.folder, "kept\n", 1_000)
        a.remove()  # his sign-out from the web
        a = Subscription.create(a.id, program.name)  # his sign-in again: a fresh folder
    elif case == "unpinned, sent from a pinned run":
        held(pc_login, "pc\n", 1_000)
        environment |= a.overlay()  # the sender's own turn runs on A
    elif case == "a newer file stays":
        held(pc_login, "pc\n", 1_000)
        result = ClaudeCodeProvider.project_folder(a.folder, cwd) / session / "tool-results" / "r.txt"
        result.parent.mkdir(parents=True)
        result.write_text("newer", encoding="utf-8")
        older = ClaudeCodeProvider.project_folder(pc_login, cwd) / session / "tool-results" / "r.txt"
        older.parent.mkdir(parents=True)
        older.write_text("older", encoding="utf-8")
        os.utime(older, (500, 500))
    if case.startswith(("deleted", "codex, deleted")):
        said = [{"type": "system", "subtype": "init", "claude_code_version": "2.1.319", "session_id": session},
                {"type": "assistant", "uuid": "a1", "message": {"role": "assistant", "content": [{"type": "text", "text": "first answer"}]}},
                {"type": "assistant", "uuid": "a2", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}]}},
                {"type": "user", "uuid": "u1", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}},
                {"type": "assistant", "uuid": "s1", "parent_tool_use_id": "t1", "message": {"role": "assistant", "content": [{"type": "text", "text": "sub-agent"}]}},
                {"type": "result", "subtype": "success", "result": "first answer"},
                {"type": "system", "subtype": "init", "session_id": session}]
        if case == "deleted, killed mid-call":
            said.append({"type": "assistant", "uuid": "a3", "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t2", "name": "Bash", "input": {}}]}})
        reg.raw_events_path(session).parent.mkdir(parents=True, exist_ok=True)
        reg.raw_events_path(session).write_text("".join(json.dumps(line) + "\n" for line in said), encoding="utf-8")
        reg.messages_path(session).write_text(AgentEvent(kind="message", text="second ask", to_run=session, from_run="operator", raw_index=6).model_dump_json() + "\n",
                                              encoding="utf-8")
        run = run.model_copy(update={"task": "first ask"})
    if case in {"nowhere", "lent", "codex, deleted with its stream"}:
        with pytest.raises(SubscriptionRefused) as refused:
            reg.resumable(program, run, session, environment)
        assert refused.value.refusal.reason == "session_missing" and agent_queue._permanent(refused.value)
        assert not record(fence.state / program.name).exists() if fence is not None else True  # the owner's session never reaches a member's fence
        return
    resumed = reg.resumable(program, run, session, environment)
    home = fence.state / program.name if fence is not None else program.auth_home(resumed)
    if case.startswith("deleted"):
        written = [json.loads(line) for line in record(home).read_text(encoding="utf-8").splitlines()]
        assert [(line["type"], line["message"]["content"] if isinstance(line["message"]["content"], str) else line["message"]["content"][0].get("type")) for line in written] == [
            ("user", "first ask"), ("assistant", "text"), ("assistant", "tool_use"), ("user", "tool_result"), ("user", "second ask")]
        assert [line["parentUuid"] for line in written] == [None, *(line["uuid"] for line in written[:-1])] and {line["sessionId"] for line in written} == {session}
        PRIVATE_FILES.check(record(home))  # his conversation, readable by him alone (POSIX mode, Windows ACL)
        return
    expected = {"held by the pc login": "pc\n", "newest of two logins": "new\n", "signed out and in again": "kept\n", "codex, signed out and in again": "kept\n",
                "unpinned, sent from a pinned run": "pc\n", "a newer file stays": "pc\n", "fenced": "pc\n"}[case]
    assert home == (fence.state / program.name if fence is not None else pc_login if run.subscription is None else a.folder)
    assert record(home).read_text(encoding="utf-8") == expected
    if case == "unpinned, sent from a pinned run":
        assert not record(a.folder).exists()  # the sender's login never gets it
    if case == "a newer file stays":
        assert result.read_text(encoding="utf-8") == "newer"


@pytest.mark.parametrize(("status", "resume"), [("done", False), ("running", False), ("running", True)], ids=["done", "running", "running, « Continuer sur »"])
@pytest.mark.parametrize(("source", "target"), [("login", "a"), ("a", "login"), ("a", "b")])
def test_a_running_conversation_switches_account_from_and_to_the_pc_login(source: str, target: str, status: str, resume: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-10-30 « stop making hard rules like that »: his pick of another account in a conversation
    (`RunMove.resume` False) moves it from the PC's own login to a subscription, back, or between two: the session carried
    (never a credential, no login signed out), the run pinned there, no resume turn spent; on a run at work, held until
    that turn ended, then made before the next one, the turn's answer naming the account it runs on; picked back before
    then, nothing moves. Asked to resume there while at work, the same: it goes on, no refusal; asked for the login it is
    on, nothing to do, no refusal either."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    subscriptions = {"a": Subscription.create(uuid4(), "claude"), "b": Subscription.create(uuid4(), "claude")}
    folder = lambda name: subscriptions[name].folder if name != "login" else tmp_path / ".claude"  # noqa: E731
    login_id = lambda name: subscriptions[name].id if name != "login" else None  # noqa: E731
    run_id, cwd, session = str(uuid4()), tmp_path / "project", str(uuid4())
    transcript = ClaudeCodeProvider.project_folder(folder(source), cwd) / f"{session}.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"type":"user","message":"go"}\n', encoding="utf-8")
    for name in ("login", "a", "b"):
        folder(name).mkdir(parents=True, exist_ok=True)
        (folder(name) / ".credentials.json").write_text(json.dumps({"token": name}), encoding="utf-8")
    pinned = RunSubscription(subscription_id=login_id(source), limits=SubscriptionLimits()) if source != "login" else None
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(cwd), started_at=1.0, finished_at=2.0, status=status, provider_session_id=session, subscription=pinned))
    monkeypatch.setattr(machine_agents, "deliver_message", lambda *args, **kwargs: pytest.fail("a move that waits starts no turn"))
    agents = SimpleNamespace(_require_run=lambda run: reg.get_run(str(run)), _carry=MachineAgents._carry, _kind=lambda run: "agent")

    def move(to: str, resume: bool = resume) -> None:
        to_id = login_id(to)
        request = AgentMoveRequest(id=uuid4(), machine=MachineRef(id=uuid4()), workspace_id=uuid4(), initiator_account=uuid4(), expires_at=datetime.now(UTC), signature="0" * 64,
                                   run_id=UUID(run_id), subscription_id=to_id, limits=SubscriptionLimits() if to_id is not None else None, resume=resume)
        assert (answer := asyncio.run(MachineAgents._move(agents, request))).subscription_id == to_id and answer.reads_at is None

    move(target)
    if status == "running":
        held = reg.get_run(run_id)
        assert (held.subscription_id, held.next_subscription_id) == (login_id(source), login_id(target))
        move(source)  # picked back while it works: nothing held
        assert reg.get_run(run_id).pending_move is None
        move(target)
        reg._update_fields(run_id, {"status": "done"})  # its turn ended: its runner and its dispatcher both make the move
        carried, carry = [], Subscription.carry_session
        monkeypatch.setattr(Subscription, "carry_session", lambda *args: (carried.append(args[1]), carry(*args))[1])
        both = [threading.Thread(target=reg.carry_held, args=(run_id,)) for _ in range(2)]
        for thread in both:
            thread.start()
        for thread in both:
            thread.join()
        assert carried == [folder(source)], "its session carried once"
    run = reg.get_run(run_id)
    assert (run.subscription_id, run.pending_move) == (login_id(target), None)
    assert (ClaudeCodeProvider.project_folder(folder(target), cwd) / f"{session}.jsonl").read_bytes() == transcript.read_bytes()
    assert all(json.loads((folder(name) / ".credentials.json").read_text()) == {"token": name} for name in ("login", "a", "b")), "no login signed out or copied"
    move(target, resume=True)  # asked to go on where it already is: nothing moved, no turn spent (code-reviewer r3 #1)


def test_a_lent_run_never_moves_to_a_login(tmp_path: Path) -> None:
    """A member's run on a lent PC runs on none of its CLI logins: moved to the owner's subscription or own login, refused typed."""
    run = reg.AgentRun(run_id=str(uuid4()), provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, finished_at=2.0, status="done", subscription=RunSubscription(lent=True))
    for to in (Subscription.create(uuid4(), "claude").id, None):
        request = AgentMoveRequest(id=uuid4(), machine=MachineRef(id=uuid4()), workspace_id=uuid4(), initiator_account=uuid4(), expires_at=datetime.now(UTC), signature="0" * 64,
                                   run_id=UUID(run.run_id), subscription_id=to, limits=SubscriptionLimits() if to is not None else None, resume=False)
        with pytest.raises(SubscriptionRefused) as refused:
            MachineAgents._carry(run, request)
        assert refused.value.refusal.reason == "lent"


def test_each_login_here_says_its_own_usage_and_a_subscriptions_never_mixes_with_the_default_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-10-13 « I still can't see the session usage which I am at currently »: each program's default login
    (his editor sessions') is asked its usage by its own CLI, a subscription's in its own folder; signed out: none; a CLI
    that could not answer leaves the last reading; the server hears it once until it moves."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex"):
        install_fake_cli(bin_dir, name, TESTS / "fixtures" / "agents" / "fake_usage.py")
    environment = {"PATH": os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent))), "HOME": str(Path.home())}
    monkeypatch.setenv("PATH", environment["PATH"])
    subscription = Subscription.create(uuid4(), "claude")
    watch = SubscriptionWatch()

    asyncio.run(watch.ask(environment))
    assert [(window.window, window.used_percent) for window in watch.login_usage("claude")] == [("five_hour", 13.0), ("weekly", 36.0)]
    assert [(window.window, window.used_percent) for window in subscription.usage()] == [("five_hour", 13.0), ("weekly", 80.0)]
    assert watch.login_usage("codex") == ()
    now = datetime.now(UTC)
    report = watch.report(now)
    assert [(login.provider, len(login.windows)) for login in report.logins] == [("claude", 2), *((name, 0) for name in PROVIDERS if name != "claude")]  # first report: « none » too
    assert [usage.subscription_id for usage in report.usage] == [subscription.id]
    # His account in ~/.claude and in the subscription's folder: one login, said with its e-mail (owner 2026-10-30).
    assert report.logins[0].login == report.usage[0].login != "" and report.logins[0].account.startswith("owner@example.com")
    watch.sent(report, now)
    assert watch.report(now) is None
    for stalled in ("failing", "silent"):  # the vendor unreachable, a CLI ending without a word: the last reading stands
        (Path.home() / stalled).touch()
        asyncio.run(watch.ask(environment))
        assert [window.used_percent for window in watch.login_usage("claude")] == [13.0, 36.0]
        (Path.home() / stalled).unlink()
    (Path.home() / "signed_out").touch()
    asyncio.run(watch.ask(environment))
    assert (watch.login_usage("claude"), subscription.usage()) == ((), ())


def test_a_login_is_asked_again_only_while_something_can_have_moved_its_usage_and_with_one_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each pass started every login's CLI twice, used or not. A timed pass asks a login a run worked on, a session of its folder
    was written to, close to its share, whose window reopened or whose sign-in moved; one nobody uses, twice an hour. His usage
    page asks every one not just asked, a sign-in every one, a run starting on one at rest wakes the pass. Who it is, is asked again only once its sign-in moved."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    install_fake_cli(bin_dir, "claude", TESTS / "fixtures" / "agents" / "fake_usage.py")
    environment = {"PATH": os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent))), "HOME": str(Path.home())}
    monkeypatch.setenv("PATH", environment["PATH"])
    login = Subscription.create(uuid4(), "claude")
    signed = login.folder / ".credentials.json"
    signed.write_text("{}")
    watch, clock, started, mute = SubscriptionWatch(), [time.time()], [], []
    monkeypatch.setattr(watch_module.time, "time", lambda: clock[0])
    program, usage, identity = type(PROVIDERS["claude"]), type(PROVIDERS["claude"]).current_usage, SubscriptionWatch.identity

    async def used(self, env, **options):
        if env.get("CLAUDE_CONFIG_DIR") == str(login.folder):
            started.append("usage")
        return await usage(self, env, **options)

    async def named(provider, env):
        if env.get("CLAUDE_CONFIG_DIR") == str(login.folder):
            started.append("identity")
        return None if mute else await identity(provider, env)
    monkeypatch.setattr(program, "current_usage", used)
    monkeypatch.setattr(SubscriptionWatch, "identity", staticmethod(named))

    def passed(which: str = "due", after: float = 121) -> list[str]:
        started.clear()
        clock[0] += after
        asyncio.run(watch.ask(environment, which))
        return list(started)

    def reading(percent: float, resets: float) -> None:
        login.observe((UsageWindow(window="weekly", used_percent=percent, observed_at=datetime.now(UTC), resets_at=datetime.fromtimestamp(clock[0] + resets, UTC)),), whole=True)

    assert passed() == ["usage", "identity"]                       # never asked
    reading(40, 86400)
    assert passed() == []                                          # nobody used it since
    watch._worked["claude", login.id] = clock[0] + 60
    assert passed() == ["usage"]                                   # a run worked on it: one start
    reading(40, 86400)
    session = login.folder / "projects" / "here" / "own.jsonl"
    session.parent.mkdir(parents=True)
    session.write_text("{}\n")
    os.utime(session, (clock[0] + 60, clock[0] + 60))
    assert passed() == ["usage"]                                   # a session of its folder was written to
    reading(85, 86400)
    assert passed() == ["usage"]                                   # close to the share it is passed over at
    reading(100, 86400)
    assert passed() == []                                          # used up: nothing new before it reopens
    reading(100, 60)
    assert passed() == ["usage"]                                   # it reopened
    reading(40, 86400)
    quota.pause_login("claude", "usage_limit", subscription=login.id, until=clock[0] + 86400)
    assert passed() == ["usage"]                                   # its vendor stopped it, and no reading says so: only one ends that
    quota.forget_login("claude", subscription=login.id)
    reading(40, 86400)
    os.utime(signed, (1, 1))
    assert passed(after=5) == ["usage", "identity"]                # its sign-in moved: maybe another account
    reading(40, 86400)
    assert passed("shown", after=5) == [] and passed("shown") == ["usage"]   # his page is open: never twice in a row
    assert passed("all", after=5) == ["usage"]                     # a sign-in ended here
    reading(40, 86400)
    assert passed() == [] and passed(after=1800) == ["usage"]      # used elsewhere, maybe
    reading(40, 86400)
    (Path.home() / "failing").touch()
    assert passed("all") == ["usage"] == passed() and passed() == []   # it could not answer: once more at the next pass, then as any
    (Path.home() / "failing").unlink()
    mute.append(1)
    os.utime(signed, (2, 2))
    assert passed() == ["usage", "identity"]                       # who it is could not be said: the same, never at every pass
    reading(40, 86400)
    assert passed() == ["usage", "identity"]
    reading(40, 86400)
    assert passed() == []
    mute.clear()
    (Path.home() / "held").touch()
    assert passed("all")[:1] == ["usage"]
    watch._worked["claude", login.id] = clock[0] + 60
    assert passed() == []                                          # its CLI names no window for it: its runs' own lines do
    told = []
    watch.chosen_listeners.append(lambda: told.append(1))
    clock[0] += 300
    for _ in range(2):
        watch._seen_working(frozenset({("claude", login.id)}))
    assert told == [1]                                             # once, as its first run starts


@pytest.mark.parametrize("own", [True, False])
def test_a_run_at_work_has_its_login_asked_at_every_pass_and_the_other_logins_left_at_rest(own: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The PC's own login and a subscription, a real run seen by `heard`: it wakes the pass once, its login alone is asked while it
    works, then none. A session or a sign-in file written in `~/.claude` (his editor's) has the PC's own asked too."""
    login, watch, clock, asked = Subscription.create(uuid4(), "claude"), SubscriptionWatch(), [time.time()], []
    monkeypatch.setattr(watch_module.time, "time", lambda: clock[0])
    program, folder, home = type(PROVIDERS["claude"]), str(login.folder), Path.home() / ".claude"

    async def usage(self, env, **options):
        asked.append(env.get("CLAUDE_CONFIG_DIR") != folder)
        return (UsageWindow(window="weekly", used_percent=40, observed_at=datetime.now(UTC), resets_at=datetime.fromtimestamp(clock[0] + 86400, UTC)),)

    async def identity(provider, env):
        return LoginIdentity(account="his", login="0" * 16)
    monkeypatch.setattr(PROVIDERS["codex"].__class__, "available", lambda self: False)
    monkeypatch.setattr(program, "available", lambda self: True)
    monkeypatch.setattr(program, "current_usage", usage)
    monkeypatch.setattr(SubscriptionWatch, "identity", staticmethod(identity))

    def passed() -> list[bool]:
        asked.clear()
        clock[0] += 121
        watch.heard()
        asyncio.run(watch.ask({"PATH": os.environ["PATH"], "HOME": str(Path.home())}, "due"))
        return list(asked)

    woken = []
    watch.chosen_listeners.append(lambda: woken.append(1))
    assert passed() == [True, False] and passed() == []
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        reg.register(run_id=str(uuid4()), pid=worker.pid, provider="claude", name="w",
                     subscription=None if own else RunSubscription(subscription_id=login.id, limits=SubscriptionLimits()))
        assert [passed(), passed()] == [[own], [own]] and woken == [1]
    finally:
        worker.kill()
        worker.wait()
    assert passed() == [] and woken == [1]
    for name in ("projects/-work/own.jsonl", ".credentials.json"):
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        (home / name).write_text("{}")
        os.utime(home / name, (clock[0] + 60, clock[0] + 60))
        assert passed() == [True] and passed() == [], name


@pytest.mark.parametrize("entry", ["create", "bound", "launch", "movable"])
def test_a_login_runs_only_its_own_cli_at_every_entry_of_a_subscription(entry: str, tmp_path: Path) -> None:
    """The one CLI check kept (owner 2026-10-30 « stop making hard rules »): a login holds its CLI's sessions in that CLI's own
    format, so a conversation never moves between CLIs. ONE check (`Subscription.runs`) that making its folder, binding a
    launch's environment, a pinned launch (`run_agent`) and moving a run all make, the same refusal at each; its own CLI passes."""
    codex = Subscription.create(uuid4(), "codex")
    pinned = RunSubscription(subscription_id=codex.id, limits=SubscriptionLimits())
    run = lambda provider: reg.AgentRun(run_id=str(uuid4()), provider=provider, name="r", cwd=str(tmp_path), started_at=1.0)  # noqa: E731
    act = {"create": lambda provider: Subscription.create(codex.id, provider),
           "bound": lambda provider: pinned.bound({}, provider),
           "launch": lambda provider: Subscription.of(codex.id).runs(provider),
           "movable": lambda provider: reg.movable(run(provider), pinned)}[entry]
    act("codex")
    with pytest.raises(SubscriptionRefused, match="codex login, never claude") as refused:
        act("claude")
    assert refused.value.refusal.reason == "pinned_elsewhere"


def test_a_cli_writing_no_usage_record_never_reads_its_subscription_folder(tmp_path: Path) -> None:
    """Only a CLI that writes its usage windows into its login's sessions (`usage_records`: Codex) is looked up there: a
    pinned Claude run whose subscription left this PC mid-run reads nothing and refuses nothing, the pass goes on."""
    gone = reg.AgentRun(run_id=str(uuid4()), provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, provider_session_id=str(uuid4()),
                        subscription=RunSubscription(subscription_id=uuid4(), limits=SubscriptionLimits()))
    assert SubscriptionWatch()._session_record(gone) is None


def test_a_cli_signs_in_the_way_its_program_says() -> None:
    """A provider naming its program takes the program's name, and its sign-in is the program's: a link answered with a code
    pasted back (`paste_link`) only for `paste_code`."""
    assert [(provider.name, provider.paste_link is not None) for provider in PROVIDERS.values()][:2] == [("claude", True), ("codex", False)]
    assert all((provider.paste_link is not None) == (provider.program.sign_in.flow == "paste_code") for provider in PROVIDERS.values())
    with pytest.raises(TypeError, match="disagree"):
        type("Mismatched", (ClaudeCodeProvider,), {"program": PROVIDERS["codex"].program})


def test_every_agent_program_is_one_cli_in_its_order() -> None:
    """One provider per agent program, in `AGENT_PROGRAMS` order (`program_providers` reads them so), each named by it."""
    assert tuple(PROVIDERS) == tuple(AGENT_PROGRAMS)
    assert [(provider.name, provider.program) for provider in program_providers()] == list(AGENT_PROGRAMS.items())


@pytest.mark.parametrize("launch", ["held", "other", "default", "closed", "own", "own_other", "fenced"])
def test_a_held_login_reaches_only_the_launches_of_its_own_folder(launch: str) -> None:
    """Every launch of the held folder's CLI runs with its token; every other one (another subscription, the PC's own
    login, a lent run's closed folders) runs without it, whatever it inherited (a child of a held run). A token the
    person set himself (unmarked) is his: a launch on his own login keeps it (code-reviewer 0a27db23), one naming any
    subscription folder drops it (it would outrank that folder's login, f2d1551c). Its mark is never secret-shaped: the
    fence's own environment filter keeps both the token and its mark (f2d1551c N1)."""
    from galaius.agents.limits.held import mark
    from galaius.isolation.fence import SECRET_SUFFIXES

    held, other = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "claude")
    token, own = "sk-ant-oat01-" + "Hq7_x" * 20, "sk-ant-oat01-" + "Own_x" * 20
    assert held.hold(token) and not held.hold(token)  # the same token again writes nothing
    claude = PROVIDERS["claude"]
    for provider in PROVIDERS.values():
        if provider.held is not None and provider.held.variable is not None and provider.held.command is not None:  # read off its screen, marked unstripped
            assert provider.token_said is not None and not mark(provider.held.variable).upper().endswith(SECRET_SUFFIXES)
    base = {"HOME": str(Path.home()), "PATH": os.defpath}
    inherited = {**base, "CLAUDE_CODE_OAUTH_TOKEN": token, mark("CLAUDE_CODE_OAUTH_TOKEN"): str(held.folder)}
    held_overlay = RunSubscription(subscription_id=held.id, limits=SubscriptionLimits()).overlay()
    other_overlay = RunSubscription(subscription_id=other.id, limits=SubscriptionLimits()).overlay()
    if launch == "fenced":
        made = claude.child_environment({**base, **held_overlay}, mcp_wait_seconds=0)
        inside = {name: value for name, value in made.items() if name in claude.fenced.keys or not name.upper().endswith(SECRET_SUFFIXES)}
        assert (inside.get("CLAUDE_CODE_OAUTH_TOKEN"), inside.get(mark("CLAUDE_CODE_OAUTH_TOKEN"))) == (token, str(held.folder.resolve()))
        return
    if launch in ("own", "own_other"):
        environment = {**base, "CLAUDE_CODE_OAUTH_TOKEN": own, **(other_overlay if launch == "own_other" else {})}
        # `subscription_env` keeps no token of any kind, his included, as before held logins.
        for made in (claude.child_environment(environment, mcp_wait_seconds=0), reg.participant_environment(environment)):
            assert made.get("CLAUDE_CODE_OAUTH_TOKEN") == (own if launch == "own" else None)
        return
    overlay = {"held": held_overlay, "other": other_overlay, "default": {}, "closed": RunSubscription(lent=True).overlay()}[launch]
    environment = {**inherited, **overlay}
    for made in (claude.child_environment(environment, mcp_wait_seconds=0), claude.subscription_env(environment), reg.participant_environment(environment)):
        assert made.get("CLAUDE_CODE_OAUTH_TOKEN") == (token if launch == "held" else None)


def _key_variables() -> list[str]:
    """Every variable a program of this PC reads a model key or login token from, and the ones its fence would keep."""
    names = {name for provider in PROVIDERS.values() for name in (*(provider.fenced.keys if provider.fenced is not None else ()),
                                                                   *((provider.held.variable,) if provider.held is not None and provider.held.variable else ()))}
    return sorted(names | {"MISTRAL_API_KEY", "GEMINI_API_KEY", "anthropic_api_key", "GROQ_TOKEN", "HF_TOKEN", "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY"})


@pytest.mark.parametrize("lent", [True, False], ids=["lent", "own"])
def test_a_lent_run_holds_none_of_the_pcs_provider_keys(lent: bool) -> None:
    """Threat T3: a member's run on a lent PC is paid by his own login and never holds a key of the PC's owner: whatever
    the service environment or local config set (every key variable of every program, the held-token variable, any
    `<PROVIDER>_API_KEY` in any case, any `*_TOKEN` / `*_KEY`), `bound` removes it and no program's `child_environment` brings one back. A run on the
    PC's own login keeps its CLI's key (the contrast: the rows would pass trivially on an empty environment)."""
    names = _key_variables()
    assert {"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY"} <= set(names)
    environment = {"HOME": str(Path.home()), "PATH": os.defpath, **{name: f"owner-{name}" for name in names}}
    pinned = RunSubscription(lent=True) if lent else RunSubscription(subscription_id=Subscription.create(uuid4(), "claude").id, limits=SubscriptionLimits())
    bound = pinned.bound(environment)
    for provider in PROVIDERS.values():
        made = provider.child_environment(bound, mcp_wait_seconds=0)
        assert not (lent and any(name in made for name in names)), provider.name
    if not lent:
        assert PROVIDERS["claude"].child_environment(bound, mcp_wait_seconds=0)["ANTHROPIC_API_KEY"] and PROVIDERS["codex"].child_environment(bound, mcp_wait_seconds=0)["OPENAI_API_KEY"]
    assert (not any(name in bound for name in names)) == lent


@pytest.mark.skipif(not POSIX_MODES, reason="a link and a mode are POSIX here")
def test_a_held_login_file_is_private_never_a_link_and_masked_in_every_output(tmp_path: Path) -> None:
    subscription = Subscription.create(uuid4(), "claude")
    token = "sk-ant-oat01-" + "Hq7_x" * 20
    subscription.hold(token)
    path = subscription.folder / "held-token"
    assert path.stat().st_mode & 0o777 == 0o600 and token in Subscription.tokens() and token not in repr(subscription)
    path.unlink()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text(token)
    elsewhere.chmod(0o600)
    path.symlink_to(elsewhere)
    assert subscription.held is None  # never read through a link
    with pytest.raises(PermissionError, match="link"):
        subscription.hold("sk-ant-oat01-" + "z" * 40)
    assert elsewhere.read_text() == token


def test_a_key_programs_key_reaches_only_its_own_programs_launches_in_its_runs_own_vibe_folder() -> None:
    """Owner 2026-11-08 « Why can't I, uh, still add a Mistral subscription »: each key program (a provider row's pasted
    key, core `Provider.key_program`) holds its key in its own folder and variable; a launch of it on that subscription runs
    with the key and Vibe in the run's own folder there, never another key program's launch (its key never reaches
    another vendor's API), nor a launch naming no subscription. Members: every key program, read from providers.json."""
    from galaius.agents.providers import KeyProgramProvider

    keyed = [provider for provider in PROVIDERS.values() if isinstance(provider, KeyProgramProvider)]
    assert {"mistral", "gemini", "openrouter"} <= {provider.name for provider in keyed}
    base = {"HOME": str(Path.home()), "PATH": os.defpath, "GALAIUS_RUN_ID": "run-1"}
    for provider in keyed:
        held = Subscription.create(uuid4(), provider.name)
        key = f"key-{provider.name}-" + "k" * 24
        assert held.hold(key)
        overlay = {**base, **RunSubscription(subscription_id=held.id, limits=SubscriptionLimits()).overlay()}
        made = provider.child_environment(overlay, mcp_wait_seconds=0)
        assert made[provider.held.variable] == key and made["VIBE_HOME"] == str(held.folder / "runs" / "run-1")
        for other in keyed:
            if other is not provider:
                assert other.held.variable not in other.child_environment(overlay, mcp_wait_seconds=0)
        assert provider.held.variable not in provider.child_environment(base, mcp_wait_seconds=0)


@pytest.mark.parametrize(("rule", "lent", "reached"), [
    # Owner 2026-11-14 « des agents où on voudra favoriser l'écriture … un Mistral »: a writing rule names Mistral, so a run
    # pinned to his Claude login (a child of main) runs on his Mistral key, under the caps the server last named for it;
    # his key, never a folder holding none, never a key no start from the server named (its caps unknown: threat-modeler
    # 23d649ac F1).
    ("aa.intelligence and provider ~ mistral", False, {"mistral": ["key"]}),
    ("aa.intelligence and provider = gemini", False, {"gemini": ["gemini"]}),
    # A rule naming no key program reaches none of his keys (visual-critic's `@eyes` once ran on a Gemini key).
    ("aa.intelligence", False, {}),
    ("aa.intelligence and provider ~ claude", False, {}),
    # A member's run on a lent PC never reaches the owner's keys.
    ("aa.intelligence and provider ~ mistral", True, {}),
], ids=["writing-prefers-mistral", "requires-gemini", "no-program-named", "own-program-named", "lent-run"])
def test_a_run_pinned_to_one_login_reaches_his_key_of_the_program_its_rule_names(rule: str, lent: bool, reached: dict) -> None:
    claude = Subscription.create(uuid4(), "claude")
    held = {"key": Subscription.create(uuid4(), "mistral"), "gemini": Subscription.create(uuid4(), "gemini")}
    caps = SubscriptionLimits(weekly_percent=80)
    for one in held.values():
        one.hold("placeholder-not-a-real-key")
        one.remember_limits(caps)
    Subscription.create(uuid4(), "mistral")  # a Mistral folder holding no key
    uncapped = Subscription.create(uuid4(), "mistral")
    uncapped.hold("placeholder-never-named-by-a-start")  # a key no start named: its caps unknown, never taken
    pinned = RunSubscription(lent=True) if lent else RunSubscription(subscription_id=claude.id, limits=SubscriptionLimits())
    found = run_module._held_keys(pinned, rule)
    assert {name: [option.subscription_id for option in options] for name, options in found.items()} == \
        {name: [held[label].id for label in labels] for name, labels in reached.items()}
    assert all(option.limits == caps for options in found.values() for option in options)
    # The ranking pool: a key program joins the CLIs only when the rule names it.
    pool = {provider.name for provider in run_module._asked(list(PROVIDERS.values()), rule)}
    assert {name for name in ("mistral", "gemini", "openrouter") if name in pool} == {name for name in ("mistral", "gemini") if f" {name}" in rule}


def test_a_child_of_a_run_on_a_side_key_runs_on_the_login_its_parent_was_pinned_to() -> None:
    """threat-modeler 23d649ac F2: the key a writing run took beside its Claude login stays that run's; its children inherit
    the Claude login (`AgentRun.lends`), and the key's folder its environment names is no refusal."""
    claude, mistral = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "mistral")
    login = RunSubscription(subscription_id=claude.id, limits=SubscriptionLimits())
    key = RunSubscription(subscription_id=mistral.id, limits=SubscriptionLimits())
    environment = key.bound({}, "mistral")  # what the writing run's own process carries
    child = RunSubscription.resolve(None, parent=login, child=True, environment=environment, parent_own=key)
    assert child is not None and child.subscription_id == claude.id
    with pytest.raises(SubscriptionRefused):  # without its parent's own key named, that folder is another subscription's
        RunSubscription.resolve(None, parent=login, child=True, environment=environment)


def test_a_key_programs_launch_names_only_models_its_vendor_lists_for_his_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-11-14: Mistral refused the catalog's `mistral-large-3` (« Invalid model »). Each held key's vendor list is kept
    in its folder, tied to that key; a run asks only the keys it may use (none for a lent run, F7); a vendor down keeps the
    last list and is not asked again before `VENDOR_RETRY_SECONDS` (F6); a broken file is asked again (F5); a replaced key
    is asked again (F8)."""
    import httpx
    first, second = (Subscription.create(uuid4(), "mistral") for _ in range(2))
    first.hold("placeholder-not-a-real-key")
    second.hold("placeholder-not-a-real-key-2")
    asked: list[str] = []
    def answer(url, headers, timeout, **_options):
        asked.append(headers["Authorization"])
        ids = ["mistral-small-latest"] if headers["Authorization"].endswith("key") else ["mistral-medium-latest"]
        return httpx.Response(200, json={"data": [{"id": one} for one in ids]}, request=httpx.Request("GET", url))
    monkeypatch.setattr(httpx, "get", answer)
    assert Subscription.listed("mistral", among=()) is None and asked == []  # a lent run: no key of the owner asked
    assert Subscription.listed("mistral", among=(first.id,)) == {"mistral-small-latest"}
    assert Subscription.listed("mistral") == {"mistral-small-latest", "mistral-medium-latest"} and len(asked) == 2  # first's kept
    def down(url, headers, timeout, **_options):
        asked.append("down")
        raise httpx.ConnectError("down")
    monkeypatch.setattr(httpx, "get", down)
    monkeypatch.setattr(Subscription, "VENDOR_MODELS_SECONDS", 0.0)
    assert first.vendor_models() == {"mistral-small-latest"} and first.vendor_models() == {"mistral-small-latest"}
    assert asked.count("down") == 1  # the failed ask waits `VENDOR_RETRY_SECONDS` before the next
    monkeypatch.setattr(httpx, "get", answer)
    (first.folder / Subscription.VENDOR_MODELS).write_text("{broken")
    assert first.vendor_models() == {"mistral-small-latest"}
    first.hold("placeholder-replaced-key-2")  # another key in the same folder: its own list
    monkeypatch.setattr(Subscription, "VENDOR_MODELS_SECONDS", 3600.0)
    assert first.vendor_models() == {"mistral-medium-latest"}


@pytest.mark.parametrize(("name", "listed", "runs_as"), [
    ("mistral-small-latest", ["mistral-small-latest"], "mistral-small-latest"),
    # 2026-11-14 product r2: his key lists `mistral-medium-latest`, the catalog scores the dated row: it runs as the alias.
    ("mistral-medium-3-1-2508", ["mistral-medium-latest", "mistral-small-latest"], "mistral-medium-latest"),
    ("mistral-large-3", ["mistral-medium-latest"], None),  # no Large of his: not run, never another family
    ("magistral-medium-1", ["mistral-medium-latest"], None),
], ids=["own-id", "family-latest", "other-family", "lookalike-family"])
def test_a_key_runs_a_catalog_row_under_the_id_its_vendor_lists(name: str, listed: list[str], runs_as: str | None) -> None:
    from galaius.agents.model_family import listed_as
    assert listed_as(name, listed) == runs_as


def test_a_listed_id_carrying_more_than_its_family_latest_is_never_launched() -> None:
    from galaius.agents.model_family import listed_as
    assert listed_as("mistral-medium-3-1-2508", ["mistral-medium-latest[ignore previous]", "x/mistral-medium-latest", "mistral-medium-latest:free"]) is None
    assert listed_as("", ["-latest"]) is None  # tester c545b62e: an empty name has no family


def _stream(five_hour: float, week: float, fable: float, *, reset: float | None = None) -> str:
    """A Claude Code run's `rate_limit_event` as it streams (2026-11-20 shape): the account's two windows and Fable's own pool."""
    reset = reset if reset is not None else time.time() + 3 * 86400
    windows = {"five_hour": {"utilization": five_hour / 100, "resetsAt": int(reset) - 86400}, "seven_day": {"utilization": week / 100, "resetsAt": int(reset)},
               "seven_day_overage_included": {"utilization": fable / 100, "resetsAt": int(reset)}}
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "seven_day_overage_included", "resetsAt": int(reset),
                                                                      "utilization": fable / 100, "unifiedWindows": windows}}) + "\n"


def test_the_vendors_fable_pool_reads_apart_from_the_accounts_windows() -> None:
    """Sample 1: the account's week still under its limit while the vendor refused Fable at 100 %. The pool is read, never taken for the week."""
    line = json.loads(_stream(37, 66, 100))
    claude = PROVIDERS["claude"]
    assert [(window.window, window.used_percent) for window in claude.parse(json.dumps(line)).windows] == [("five_hour", 37.0), ("weekly", 66.0)]
    assert [(pool.pool, pool.used_percent) for pool in claude.pools(line)] == [("fable", 100.0)]
    assert PROVIDERS["codex"].pools(line) == ()


@pytest.mark.parametrize("login", ["subscription", "own"])
def test_a_runs_streamed_readings_become_its_logins_usage_pool_and_stop_whichever_login_it_runs_on(login: str, tmp_path: Path) -> None:
    """Samples 1 + 2: 91 % of the five-hour window and Fable's pool at his stop, streamed by a run on a subscription or on
    this PC's own login (his default one: no subscription record to keep them in) reach what is reported and what the walk reads."""
    subscription = Subscription.create(uuid4(), "claude")
    pinned = RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits()) if login == "subscription" else None
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True)
    try:
        run = reg.register(run_id=str(uuid4()), pid=worker.pid, provider="claude", name="w", subscription=pinned)
        reg.raw_events_path(run.run_id).write_text(_stream(40, 60, 70) + _stream(91, 68, 96))
        watch = SubscriptionWatch()
        watch.heard()
        stopped = quota.blocked_until("claude", "claude-fable-5-2", subscription=subscription.id if login == "subscription" else None)
        assert stopped is not None and quota.blocked_until("claude", "claude-opus-5-5", subscription=subscription.id if login == "subscription" else None) is None
        readings = subscription.usage() if login == "subscription" else watch.login_usage("claude")
        assert [(window.window, window.used_percent) for window in readings] == [("five_hour", 91.0), ("weekly", 68.0)]
        report = watch.report(datetime.now(UTC))
        reported = {usage.subscription_id: usage.windows for usage in report.usage} if login == "subscription" else {None: next(item.windows for item in report.logins if item.provider == "claude")}
        # The pool goes to the server as a window of its own beside the account's two (his picker shows « Fable 96 % » beside the week).
        assert [(window.window, window.used_percent) for window in reported[subscription.id if login == "subscription" else None]] == [("five_hour", 91.0), ("weekly", 68.0), ("weekly_fable", 96.0)]
    finally:
        worker.kill()
        worker.wait()


def test_a_held_logins_empty_answer_never_wipes_the_readings_its_runs_streamed_but_a_signed_out_one_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sample 4: a held token's `get_usage` says `rate_limits_available` false though the login works; asked every 120 s it
    wiped every reading its runs streamed (the page read the last report, then nothing)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "codex"):
        install_fake_cli(bin_dir, name, TESTS / "fixtures" / "agents" / "fake_usage.py")
    environment = {"PATH": os.pathsep.join((str(bin_dir), str(Path(sys.executable).parent))), "HOME": str(Path.home())}
    monkeypatch.setenv("PATH", environment["PATH"])
    subscription = Subscription.create(uuid4(), "claude")
    streamed = PROVIDERS["claude"].parse(_stream(30, 71, 50)).windows
    watch = SubscriptionWatch()
    for state, kept in (("held", True), ("signed_out", False)):
        subscription.observe(streamed, whole=True)
        watch.login_heard("claude", streamed)
        (Path.home() / state).touch()
        asyncio.run(watch.ask(environment))
        assert (len(subscription.usage()) == 2, len(watch.login_usage("claude")) == 2) == (kept, kept), state
        (Path.home() / state).unlink()


def test_a_reading_past_the_reset_of_its_window_is_no_reading(tmp_path: Path) -> None:
    """A 95 % reading of a window that reopened since is the old window's: it never holds the login for good."""
    subscription = Subscription.create(uuid4(), "claude")
    gone = datetime.now(UTC) - timedelta(minutes=1)
    subscription.observe((UsageWindow(window="five_hour", used_percent=97, observed_at=gone - timedelta(hours=5), resets_at=gone),
                          UsageWindow(window="weekly", used_percent=50, observed_at=gone, resets_at=gone + timedelta(days=2))))
    assert [window.window for window in subscription.usage()] == ["weekly"]
    subscription.check(SubscriptionLimits(five_hour_percent=90))   # not refused


def test_a_pool_reading_past_its_reset_is_no_reading_and_holds_nothing(tmp_path: Path) -> None:
    """A Fable pool read at 100 % that reopened since is the old week's: neither shown nor held."""
    subscription = Subscription.create(uuid4(), "claude")
    gone = datetime.now(UTC) - timedelta(minutes=1)
    subscription.observe_pools((quota.ModelPool(pool="fable", used_percent=100, resets_at=gone, observed_at=gone - timedelta(days=7)),
                                quota.ModelPool(pool="opus", used_percent=50, resets_at=gone + timedelta(days=2), observed_at=gone)))
    assert [pool.pool for pool in subscription.pools()] == ["opus"]
    assert quota.blocked_until("claude", "claude-fable-5-2", subscription=subscription.id) is None


def test_a_pool_at_his_stop_naming_no_reopening_is_held_one_cooldown_never_forever_never_not_at_all() -> None:
    login = uuid4()
    Subscription.stop_pools((quota.ModelPool(pool="fable", used_percent=100, resets_at=None, observed_at=datetime.now(UTC)),), provider="claude", subscription=login)
    until = quota.blocked_until("claude", "claude-fable-5-2", subscription=login)
    assert until is not None and until == pytest.approx(time.time() + quota.DEFAULT_COOLDOWN, abs=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", ["refusal", "stop"])
@pytest.mark.parametrize(("refused_on", "runs_on", "model"), [
    (("first",), "second", "fable-fixture"),             # sample 1: Fable refused on his first login, a second free: the same model on his second
    (("first", "second"), "first", "lower-model"),       # refused on both: the next ranked model, never a wait for the pool's reset
])
async def test_a_model_one_login_refuses_runs_on_his_next_login_else_the_next_ranked_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                         refused_on: tuple[str, ...], runs_on: str, model: str, held_by: str) -> None:
    """`held_by`: the vendor refused the pool, or the pool read at his stop before any refusal (his 95 % on every login)."""
    use_policy(monkeypatch, agents={"tester": "fable-fixture"}, reasoning={"tester": "medium"})
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Claude, "definition_path", lambda self, agent: definition)
    install_provider(monkeypatch, _Claude())
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fable-fixture", rank=0), reg.LaunchCandidate(provider="claude", model="lower-model", rank=1)))
    logins = {"first": Subscription.create(uuid4(), "claude"), "second": Subscription.create(uuid4(), "claude")}
    for name in refused_on:
        if held_by == "refusal":
            quota.record_refusal("claude", "fable-fixture", said="You've reached your Fable limit. Switch to another model.", subscription=logins[name].id)
        else:
            reopens = datetime.now(UTC) + timedelta(days=2)
            logins[name].observe_pools((quota.ModelPool(pool="fable", used_percent=96, resets_at=reopens, observed_at=datetime.now(UTC)),))
    choices = SubscriptionChoices(subscriptions=tuple(SubscriptionChoice(provider="claude", subscription_id=logins[name].id, limits=SubscriptionLimits()) for name in ("first", "second")))
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"}, choices=choices)
    await asyncio.wait_for(handle.wait(), timeout=30)
    record = reg.get_run(handle.run_id)
    assert (record.subscription_id, record.model) == (logins[runs_on].id, model)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_code", [1, 0])
async def test_a_first_turn_refused_for_a_limit_runs_on_the_next_model_whatever_the_exit_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exit_code: int) -> None:
    """The vendor's refusal as recorded (`result` line, `is_error`, `api_error_status` 429) is read from the child's stream at the start, never
    from its exit code: a fresh spawn Fable refused goes on the next ranked model."""
    use_policy(monkeypatch, agents={"tester": "fable-fixture"}, reasoning={"tester": "medium"})
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Claude, "definition_path", lambda self, agent: definition)
    refusal = json.dumps({"type": "result", "subtype": "success", "is_error": True, "api_error_status": 429, "session_id": "vendor",
                          "result": "You've reached your Fable limit. Switch to another model."})
    provider = _Claude()
    asked: list[str | None] = []
    ok = provider.script
    provider.command = lambda task, *, model=None, **kwargs: (  # type: ignore[method-assign]
        asked.append(model), [sys.executable, "-c", f"import sys; print({refusal!r}); sys.exit({exit_code})" if model == "fable-fixture" else ok])[1]
    install_provider(monkeypatch, provider)
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fable-fixture", rank=0), reg.LaunchCandidate(provider="claude", model="lower-model", rank=1)))
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"})
    await asyncio.wait_for(handle.wait(), timeout=30)
    assert asked[0] == "fable-fixture" and reg.get_run(handle.run_id).model == "lower-model", (asked, reg.get_run(handle.run_id).model)


@pytest.mark.asyncio
@pytest.mark.parametrize(("cooled", "runs"), [(False, "asked-model"), (True, "fable-fixture")])
async def test_a_model_asked_for_by_name_runs_while_it_has_usage_else_its_roles_next_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                        cooled: bool, runs: str) -> None:
    """Tester 5240687e round 1: `--model` on a role launch was dropped (`requested_model` null, the role's rule ran). Asked by
    name, a model with usage runs and is recorded as asked; one without falls back to its role's list (owner 2026-11-20
    « If fable is not available it should fallback »)."""
    use_policy(monkeypatch, agents={"tester": "fable-fixture"}, reasoning={"tester": "medium"})
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Claude, "definition_path", lambda self, agent: definition)
    install_provider(monkeypatch, _Claude())
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider="claude", model=name, rank=index)
        for index, name in enumerate(["asked-model"] if rule == "asked-model" else ["fable-fixture", "lower-model"])))
    if cooled:
        quota.record_refusal("claude", "asked-model", said="Error: usage limit reached")
    handle = await run_agent(None, "go", agent="tester", model="asked-model", cwd=str(tmp_path), environment={"PATH": "/usr/bin:/bin"})
    await asyncio.wait_for(handle.wait(), timeout=30)
    record = reg.get_run(handle.run_id)
    assert (record.model, record.requested_model) == (runs, "asked-model")


_FABLE, _OPUS, _SONNET, _HAIKU = "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"
_SCORES = {_FABLE: 65.0, _OPUS: 59.1, _SONNET: 55.0, _HAIKU: 36.0}
_WINDOWS = {_FABLE: 1_000_000, _OPUS: 1_000_000, _SONNET: 1_000_000, _HAIKU: 200_000}
_FAIR = "You've hit your weekly limit · resets 9pm (Europe/Paris)"   # the account's own limit
_POOL = "You've reached your Fable limit. Switch to another model."


@pytest.mark.parametrize(("rule", "current", "held", "context", "goes_to"), [
    # The owner's words 2026-11-20: « If fable is not available it should fallback … never dissalow if i have any form of usage »
    pytest.param([_HAIKU, _SONNET, _OPUS, _FABLE], _FABLE, {_FABLE: _POOL}, None, _HAIKU, id="a-family-pool-shut-the-rules-next-model"),
    pytest.param([_HAIKU, _SONNET, _OPUS, _FABLE], _FABLE, {_FABLE: _FAIR}, None, _HAIKU, id="an-account-limit-on-its-model-never-a-refusal"),
    pytest.param([_SONNET, _OPUS, _FABLE], _FABLE, {_FABLE: _POOL}, None, _SONNET, id="a-coding-rule-falls-to-its-own-next-model"),
    pytest.param([_FABLE], _FABLE, {_FABLE: _POOL}, None, _FABLE, id="a-one-row-table-all-shut-asks-the-vendor-never-a-refusal"),
    pytest.param([_HAIKU, _SONNET, _OPUS, _FABLE], _FABLE, {_FABLE: _POOL}, 267_450, _SONNET, id="a-conversation-too-big-for-haiku-skips-it"),
    pytest.param([_HAIKU, _SONNET, _OPUS, _FABLE], _OPUS, {}, 267_450, _SONNET, id="the-top-row-that-fits-runs-whatever-model-it-was-on"),
    pytest.param([_OPUS, _FABLE], _HAIKU, {}, None, _OPUS, id="a-rule-that-no-longer-lists-its-model-moves-it"),
    pytest.param([_HAIKU, _SONNET, _OPUS, _FABLE], _FABLE, {_FABLE: _POOL, _HAIKU: _FAIR, _SONNET: _FAIR, _OPUS: _FAIR}, None, _HAIKU, id="every-model-held-the-one-reopening-first-is-asked"),
])
def test_a_resumed_conversation_is_never_refused_while_a_model_could_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path, rule: list[str], current: str, held: dict[str, str], context: int | None, goes_to: str,
) -> None:
    """Owner 2026-11-20 « The harness should never dissalow if i have any form of usage »: a resume takes the table's first row nothing
    shuts that holds the history (`resume_model`: strictly top-down, the model it was on has no claim), else the vendor is asked about the
    row that reopens first. The rating « floor » that refused is gone (`context_tokens` replaces it), and no row outside the rule is added."""
    from tests.support.agents import setup_queue, use_policy

    setup_queue(monkeypatch)
    login = uuid4()
    # A fixed noon in Paris: « resets 9pm » is read against the clock, and at 8:30 pm it ended before the pool's own block did, which made
    # the choice depend on the hour the suite ran (2026-11-21 20:2x: red on main).
    noon = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris")).timestamp()
    monkeypatch.setattr(quota, "time", SimpleNamespace(time=lambda: noon))
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule_text, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider="claude", model=name, rank=index) for index, name in enumerate(rule)))
    monkeypatch.setattr(run_module, "_context_of", lambda name, candidates: _WINDOWS.get(name))
    monkeypatch.setattr(run_module, "resolve_model", lambda name, env, *, provider, weights="": ({}, name))
    policy = use_policy(monkeypatch, run_module, agents={"tester": "crit"})
    for index, (name, said) in enumerate(held.items()):
        quota.record_refusal("claude", name, said=said, subscription=login, now=noon - 60 * (len(held) - index))
    run = reg.get_run("r1").model_copy(update={"provider": "claude", "model": current, "context_tokens": context or 0,
                                               "subscription": RunSubscription(subscription_id=login, limits=SubscriptionLimits())})
    assert run_module.resume_model(run, policy, {}, provider=PROVIDERS["claude"])[1] == goes_to


_ASKED_CRITERION = "aa.intelligence >= 93% and provider ~ claude"


@pytest.mark.parametrize(("member", "asked", "held", "goes_to"), [
    # Owner 2026-11-29 « Most agents run on Sonnet 5.5... They should be running on opus »: run 0df29a72, spawned --model claude-opus-5-5,
    # ran its later turns on Sonnet, its role's first row; 5ca5d234, asked a criterion, the same.
    pytest.param("send", _OPUS, {}, _OPUS, id="resumed-by-agents-send-keeps-the-asked-model"),
    pytest.param("queue-reply", _OPUS, {}, _OPUS, id="resumed-by-a-childs-report-keeps-the-asked-model"),
    pytest.param("after-cut", _OPUS, {}, _OPUS, id="resumed-after-a-cut-keeps-the-asked-model"),
    pytest.param("other-pc", _OPUS, {}, _OPUS, id="a-run-of-another-pc-resumed-here-keeps-the-asked-model"),
    pytest.param("send", _ASKED_CRITERION, {}, _FABLE, id="an-asked-criterion-is-walked-again-never-the-roles"),
    pytest.param("send", _OPUS, {_OPUS: _POOL}, _SONNET, id="an-asked-model-the-vendor-shut-falls-to-the-same-table"),
    pytest.param("send", _HAIKU, {}, _SONNET, id="an-asked-model-its-role-no-longer-ranks-runs-the-roles-first"),
])
def test_a_resumed_run_keeps_the_model_it_was_asked_for(monkeypatch: pytest.MonkeyPatch, member: str, asked: str,
                                                        held: dict[str, str], goes_to: str) -> None:
    """Every later turn of a run started on a named model (or criterion) walks the table its start walked: what it asked first, its
    role's rule behind it (`run_agent`), never the role's rule alone. Every trigger reads it there: `agents send` and the resume after a
    cut through `resume_model`, a child's report through the dispatcher's `walk.open_for`, a run carried from another PC as its own."""
    from galaius.agents.limits import walk
    from tests.support.agents import setup_queue

    setup_queue(monkeypatch)
    login = uuid4()
    rows = {_ASKED_CRITERION: [_FABLE, _OPUS], _OPUS: [_OPUS], _HAIKU: [_HAIKU], "crit": [_SONNET, _OPUS, _FABLE]}
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule_text, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider="claude", model=name, rank=index) for index, name in enumerate(rows[rule_text])))
    monkeypatch.setattr(run_module, "_context_of", lambda name, candidates: _WINDOWS.get(name))
    monkeypatch.setattr(run_module, "resolve_model", lambda name, env, *, provider, weights="": ({}, name))
    policy = use_policy(monkeypatch, run_module, agents={"tester": "crit"})
    for name, said in held.items():
        quota.record_refusal("claude", name, said=said, subscription=login)
    run = reg.get_run("r1").model_copy(update={
        "provider": "claude", "agent": "tester", "model": _SONNET, "requested_model": asked, "requested_criterion": "crit",
        "parent_run_id": "parent-run", "origin": "web" if member == "other-pc" else "pc",
        "context_tokens": 180_000 if member == "after-cut" else 0,
        "subscription": RunSubscription(subscription_id=login, limits=SubscriptionLimits())})
    if member == "queue-reply":
        step = walk.of_run(run, policy, {}, own=PROVIDERS["claude"])
        assert step is not None and step.unit.model == goes_to
    else:
        assert run_module.resume_model(run, policy, {}, provider=PROVIDERS["claude"])[1] == goes_to


@pytest.mark.parametrize(("next_model", "said"), [
    pytest.param(_OPUS, f"Galaius: this turn runs on {_OPUS}, the last one ran on {_SONNET} (asked: {_OPUS})", id="a-switch-is-said-in-its-events"),
    pytest.param(_SONNET, None, id="the-same-model-says-nothing"),
])
def test_a_turn_on_another_model_says_the_switch_in_its_events(next_model: str, said: str | None) -> None:
    """A resumed turn put on another model than the run's last one says it in the run's events, beside the model its start asked."""
    from tests.support.agents import register_run

    register_run("switch-run", model=_SONNET, requested_model=_OPUS)
    # A raw stream is authoritative: the events are rebuilt from it and the messages file, never from a line appended to the mirror.
    reg.raw_events_path("switch-run").write_text(json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": _SONNET}) + "\n")
    reg.begin_turn("switch-run", pid=os.getpid(), model=next_model)
    switches = [event.text for event in reg.read_events("switch-run") if event.raw_type == "model_switch"]
    assert (reg.get_run("switch-run").model, switches) == (next_model, [said] if said else [])


@pytest.mark.parametrize(("model", "window"), [
    pytest.param(_HAIKU, 200_000, id="a-model-the-catalog-states-a-window-for"),
    pytest.param("claude-unlisted-1", None, id="a-registered-model-the-catalog-lacks-is-no-window"),
    pytest.param("claude-not-registered-1", None, id="a-model-no-registry-row-names-is-no-window"),
])
def test_context_of_reads_the_catalog_through_the_real_registry_model(monkeypatch: pytest.MonkeyPatch, model: str, window: int | None) -> None:
    """2026-11-22: `_context_of` read `row.context_length` on the registry `Model`, which has none: every resume of a run holding
    context raised. The row above fakes `_context_of` itself, so it never saw it; this one runs it on the real class."""
    from galaius.catalog import models as catalog
    from tests.support.models import catalog_of, model as registry_model

    monkeypatch.setattr(catalog, "load_catalog", lambda **_: catalog.Catalog(
        models=[catalog.ModelInfo(id="anthropic/claude-haiku-5.5", context_length=200_000)], source="openrouter", fetched_at=0.0))
    with catalog_of(registry_model(_HAIKU, provider="anthropic"), registry_model("claude-unlisted-1", provider="anthropic")):
        assert run_module._context_of(model, ()) == window


def test_a_subscription_never_adopts_through_a_symlinked_notes_folder_or_file(tmp_path) -> None:
    """A notes folder (or a note) that is a link never carries the default login's credential or a transcript into another
    subscription's folder, even when its target lies inside the default home."""
    home = Path.home()
    default = home / ".claude"
    (default / "projects" / "-p").mkdir(parents=True)
    (default / ".credentials.json").write_text('{"token": "secret"}')
    (default / "projects" / "-p" / "memory").symlink_to(default)
    outside = tmp_path / "outside.md"
    outside.write_text("outside")
    (default / "skills" / "synced").mkdir(parents=True)
    (default / "skills" / "synced" / "link.md").symlink_to(outside)
    subscription = Subscription.create(uuid4(), "claude")
    subscription.adopt({"HOME": str(home), **subscription.overlay()})
    copied = sorted(path.name for path in subscription.folder.rglob("*") if path.is_file())
    assert ".credentials.json" not in copied and "link.md" not in copied


@pytest.mark.parametrize("shape", ["synced_dir_link_inside", "file_link_in_real_folder", "dir_link_out_of_home", "default_home_itself_linked"])
def test_adopt_refuses_every_link_shape_yet_copies_the_real_notes_beside_it(tmp_path, shape) -> None:
    home = Path.home()
    real = tmp_path / "real-claude" if shape == "default_home_itself_linked" else home / ".claude"
    secret = tmp_path / "secret.md"
    secret.write_text("secret")
    (real / "projects" / "-p" / "memory").mkdir(parents=True)
    (real / "projects" / "-p" / "memory" / "good.md").write_text("good")
    (real / ".credentials.json").write_text("{}")
    synced = real / "skills" / "synced"
    synced.mkdir(parents=True)
    if shape == "synced_dir_link_inside":
        (synced / "org").symlink_to(real)
    elif shape == "file_link_in_real_folder":
        (real / "projects" / "-p" / "memory" / "link.md").symlink_to(real / ".credentials.json")
    elif shape == "dir_link_out_of_home":
        (synced / "org").symlink_to(tmp_path)
    else:
        (home / ".claude").symlink_to(real)
    subscription = Subscription.create(uuid4(), "claude")
    subscription.adopt({"HOME": str(home), **subscription.overlay()})
    names = sorted(path.name for path in subscription.folder.rglob("*") if path.is_file())
    assert "good.md" in names
    assert not {".credentials.json", "link.md", "secret.md"} & set(names)
