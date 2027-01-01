"""Every line naming a login of his names its account as his Accounts page does (its e-mail, else the name its key has there), never an
id: what this PC's own records say first (the folder's, the program's), else what his server holds for that PC, read with the PC's own
token and kept; a login nothing names is « un autre abonnement » (a conversation's line read « suite sur Claude (1a2b3c4d) »)."""

import time
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from galaius_core import LoginIdentity

from galaius.agents import agent_queue, messaging, registry as reg
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.limits import login_accounts, login_names, quota, walk
from galaius.agents.limits.admission import Hold
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.providers import PROVIDERS
from tests.agents.limits.test_resume_swap import _stopped_run
from tests.support.agents import read_usage

ID = r"[0-9a-f]{8}\b"


def _server(monkeypatch: pytest.MonkeyPatch, names: dict[UUID, str], own: dict[str, str] | None = None, status: int = 200) -> list[str]:
    """His server, answering this PC's own token with the names it holds; the paths asked."""
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(status, json={"subscriptions": {}, "logins": {}, "accounts": {str(key): name for key, name in names.items()}, "login_accounts": own or {}})

    connection = CatalogConnection(endpoint="https://server.test", workspace_id=uuid4(), auth_mode="machine")
    monkeypatch.setattr(CatalogConnection, "linked", classmethod(lambda cls: connection))
    monkeypatch.setattr(CatalogConnection, "load", classmethod(lambda cls, path=None: connection))
    monkeypatch.setattr(CatalogConnection, "connect", lambda self, **_: httpx.Client(base_url="https://server.test", transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(CatalogConnection, "REUSE_SECONDS", 0.0)
    return asked


def _held(subscription: UUID | None = None, hours: float = 2) -> Hold:
    return Hold(cause=quota.Pause(reason="usage_limit", at=time.time(), until=time.time() + hours * 3600), provider="claude", subscription=subscription)


#: Where a login's name comes from: the folder's own record, its program's last word, his server's; none.
SOURCES = ["folder", "program", "server", "server-down", "nowhere"]


@pytest.mark.parametrize("source", SOURCES)
def test_a_login_is_named_by_its_account_whichever_record_holds_it_and_never_by_an_id(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    held = Subscription.create(uuid4(), "claude")
    (held.folder / ".credentials.json").write_text("{}", encoding="utf-8")
    if source == "folder":
        login_accounts.note("claude", held.folder, "cccc000000000003", "mine@example.org · Org")
    elif source == "program":
        held.identify(LoginIdentity(account="mine@example.org · Org", login="cccc000000000003"))
    asked = _server(monkeypatch, {held.id: "mine@example.org"} if source.startswith("server") else {}, status=503 if source == "server-down" else 200)
    for _ in range(2):   # one nothing names, a server down: not asked again at the next start
        login_names.learn([("claude", held.id)])
    known = source in {"folder", "program", "server"}
    assert login_names.account("claude", held.id) == ("mine@example.org" if known else "")
    assert len(asked) == (source in {"server", "server-down", "nowhere"}), "his server is asked once, only for a login this PC cannot name"
    # Which are his on this PC: what his server last listed; never said (not asked, down, older than these names) is no list at all.
    assert login_names.AccountNames.his() == {"server": frozenset({held.id}), "nowhere": frozenset()}.get(source)
    label = walk.login_label("claude", held.id)
    said = Hold.said((_held(), _held(held.id, hours=31)), promise=False)
    assert label == ("Claude (mine@example.org)" if known else "Claude (un autre abonnement)")
    assert ("(mine@example.org)" if known else "(un autre abonnement)") in said, said
    for line in (label, said):
        assert str(held.id)[:8] not in line, line


def test_a_name_his_server_gave_is_kept_for_the_next_reader_with_the_server_away(monkeypatch: pytest.MonkeyPatch) -> None:
    held = Subscription.create(uuid4(), "claude")
    asked = _server(monkeypatch, {held.id: "mine@example.org"}, own={"claude": "own@example.org"})
    login_names.learn([("claude", held.id), ("claude", None)])
    monkeypatch.setattr(CatalogConnection, "connect", lambda self, **_: pytest.fail("asked again"))
    login_names.learn([("claude", held.id)])
    assert login_names.account("claude", held.id) == "mine@example.org" and login_names.account("claude", None) == "own@example.org"
    assert asked == ["/v1/machines/subscription-usage"]


def test_a_members_line_on_a_lent_pc_names_no_account_of_its_owner_and_no_id(monkeypatch: pytest.MonkeyPatch) -> None:
    held = Subscription.create(uuid4(), "claude")
    held.identify(LoginIdentity(account="owner@example.org", login="cccc000000000003"))
    said = Hold.said((_held(held.id),), promise=False)
    assert "@" not in said and str(held.id)[:8] not in said, said


@pytest.mark.parametrize(("own", "line"), [
    pytest.param("own@example.org", "Claude (own@example.org) à 96\u00a0% de la semaine, votre seuil est de 95\u00a0% — suite sur Claude (b@example.org)", id="its own login named"),
    pytest.param("", "Claude (ce PC) à 96\u00a0% de la semaine, votre seuil est de 95\u00a0% — suite sur Claude (b@example.org)", id="its own login never named"),
    pytest.param("b@example.org", "Claude (ce PC) à 96\u00a0% de la semaine, votre seuil est de 95\u00a0% — suite sur Claude (b@example.org)", id="the same account on both"),
])
def test_the_line_of_a_conversation_leaving_an_account_names_both_as_his_accounts_page_does(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, own: str, line: str) -> None:
    """As read: « Claude (ce PC) à 98 % de la semaine, votre seuil est de 95 % — suite sur Claude (1a2b3c4d) », the PC's record of
    that subscription holding no e-mail."""
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    home = PROVIDERS["claude"].auth_home({"HOME": str(tmp_path)})
    home.mkdir(parents=True, exist_ok=True)
    if own:
        login_accounts.note("claude", home, "aaaa000000000001", own)
    asked = _server(monkeypatch, {logins["b"].id: "b@example.org"})
    for one in logins.values():
        read_usage(one, 96)
    read_usage(logins["b"], 2)
    run = reg.get_run("r1")
    reg.save_run(run.model_copy(update={"subscription": None, "origin": "web"}))
    (home / "vendor.jsonl").write_text('{"type":"user","message":"go"}\n', encoding="utf-8")
    read_usage(None, 96)
    messaging.deliver_message("r1", "the report", sender="operator")
    agent_queue.dispatch("r1")
    assert reg.get_run("r1").subscription_id == logins["b"].id
    assert [event.text for event in reg.read_events("r1") if event.kind == "message" and event.from_run == reg.HANDOVER_SENDER] == [line]
    assert asked, "read from his server before the turn, outside its record's lock"


@pytest.mark.parametrize(("listed", "moves"), [pytest.param(True, True, id="his server lists it as his here"),
                                               pytest.param(False, False, id="a folder his server does not list"),
                                               pytest.param(None, True, id="a server that never said which are his")])
def test_a_conversation_leaves_an_account_at_his_share_only_for_one_his_server_lists_as_his_on_this_pc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                                    listed: bool | None, moves: bool) -> None:
    """A conversation moved at his share to a subscription folder of this computer that its server does not know as its owner's
    there: every message after was refused (« this task's subscription is not yours or was removed »)."""
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    _server(monkeypatch, {logins["b"].id: "b@example.org"} if listed else {}, status=200 if listed is not None else 503)
    read_usage(logins["a"], 96)
    read_usage(None, 96)
    reg.save_run(reg.get_run("r1").model_copy(update={"origin": "web"}))
    messaging.deliver_message("r1", "the report", sender="operator")
    agent_queue.dispatch("r1")
    assert reg.get_run("r1").subscription_id == logins["b" if moves else "a"].id
