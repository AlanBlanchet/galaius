"""A login the walk would move to is never refused for want of a reading before it is read once: his server's (what his
PCs reported, `GET /v1/machines/subscription-usage`), else its own program asked once on this PC (owner 2026-11-28: « Before
refusing such a login, read its usage once »). A reading is kept where every reader of this PC finds it
(`Subscription.readings`); a login neither tells of is asked again after `ASK_AGAIN_SECONDS`. It is read where the walk
would otherwise refuse it, never ahead of a login that can take the turn: a start none of whose read logins can, a waiting
start, a resumed turn's dispatcher, a refusal mid-turn and a cut run's resume. A reading that fails changes nothing. A reading
taken before its login's token files were last rewritten is no reading of the account signed in there now (`_signed_at`)."""

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from typing import Self
from uuid import UUID

import httpx
from galaius_core import UsageWindow
from pydantic import BaseModel, ConfigDict, Field

from galaius.account.caller import Caller
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.agents.limits import held, login_names, quota, walk
from galaius.agents.limits.subscriptions import Subscription, SubscriptionRefused
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.providers import PROVIDERS, held_environment
from galaius.host.file_stamp import FileStamp

log = logging.getLogger(__name__)

#: A login of this PC as the walk names it: its program, its subscription (None: this PC's own login).
Login = tuple[str, UUID | None]
#: How long after a login was read once, to no avail, before it is read again.
ASK_AGAIN_SECONDS = 600
#: How long its program gets to say its usage: a start waits for it.
VENDOR_SECONDS = 15


class ServerUsage(BaseModel):
    """`GET /v1/machines/subscription-usage`: the readings the server holds for this PC's owner, of each subscription signed in
    here (`subscriptions`) and of this PC's own login of each program (`logins`). The same answer names each of them
    (`login_names.AccountNames`): one read keeps both."""

    model_config = ConfigDict(frozen=True)

    subscriptions: dict[UUID, tuple[UsageWindow, ...]] = Field(default_factory=dict)
    logins: dict[str, tuple[UsageWindow, ...]] = Field(default_factory=dict)

    @classmethod
    def asked(cls) -> Self:
        """The server's answer now; empty on a PC linked to none, a server down or one older than this route."""
        try:
            if (connection := CatalogConnection.linked()) is None:
                return cls()
            with connection.connect() as client:
                response = client.get("/v1/machines/subscription-usage", timeout=5.0)
            if response.status_code != 200:
                raise CatalogConnectionError(f"HTTP {response.status_code}")
            value = cls.model_validate_json(response.content)
        except (httpx.HTTPError, CatalogConnectionError, ValueError, OSError) as error:   # ValueError: an unreadable token, an answer not read
            log.info("his logins' usage could not be read from the server: %s", error)
            return cls()
        with suppress(ValueError, OSError):   # names that cannot be kept are asked for by whoever needs them
            login_names.AccountNames.keep(connection, response.content)
        return value

    def of(self, login: Login) -> tuple[UsageWindow, ...]:
        provider, subscription = login
        return self.logins.get(provider, ()) if subscription is None else self.subscriptions.get(subscription, ())


def _environment(login: Login, environment: Mapping[str, str]) -> dict[str, str]:
    """What `login`'s program runs with on this PC: this PC's own login, or its subscription's folder over it."""
    own = Subscription.unpinned(environment)
    return own if login[1] is None else {**own, **Subscription.of(login[1]).overlay()}


def _signed_at(login: Login, environment: Mapping[str, str]) -> float | None:
    """When the files `login` keeps its tokens in were last rewritten (`Subscription.CREDENTIALS`, its held login's): a sign-in,
    a sign-out, a token renewed; never read. None: none there. An editor can sign `~/.claude` into another
    account: the reading taken before is the other account's, and would hold the new one until that account's reset."""
    if (program := PROVIDERS.get(login[0])) is None:
        return None
    with suppress(SubscriptionRefused, ValueError, OSError):
        home = program.auth_home(_environment(login, environment))
        stamps = [stamp.mtime_ns for name in (*Subscription.CREDENTIALS, held.HELD) if (stamp := FileStamp.at(home / name)) is not None]
        return max(stamps) / 1e9 if stamps else None
    return None


def _claim(logins: Sequence[Login], source: str, environment: Mapping[str, str]) -> list[Login]:
    """Those of `logins` no process of this PC asked of `source` within `ASK_AGAIN_SECONDS` since their last sign-in, claimed by
    this one: the runner's server-only pass never takes a start's own read of the program."""
    now = time.time()
    with reg.shared_state("usage-asks") as (raw, write, _keep):
        try:
            asked = {key: at for key, at in json.loads(raw or b"{}").items() if now - at < ASK_AGAIN_SECONDS}
        except (ValueError, TypeError, AttributeError):
            asked = {}
        keys = {login: f"{source}#{login[0]}#{login[1] or ''}#{_signed_at(login, environment) or ''}" for login in logins}
        due = [login for login in logins if keys[login] not in asked]
        if due:
            write(json.dumps(asked | {keys[login]: now for login in due}).encode())
    return due


def _unread(logins: Sequence[Login], rule: SwitchPolicy, environment: Mapping[str, str]) -> list[Login]:
    """Those of `logins` with nothing to judge them by: never read, or at a share by a reading naming no reset (nothing but
    another reading ends it) older than `ASK_AGAIN_SECONDS`, or by one taken before its login was last signed in (`_signed_at`)."""
    def stale(login: Login) -> bool:
        usage = Subscription.readings(*login)
        if not rule.read(usage):
            return True
        if (past := rule.reached(usage)) is None:
            return False
        if past.resets_at is None and time.time() - past.observed_at.timestamp() > ASK_AGAIN_SECONDS:
            return True
        return (signed := _signed_at(login, environment)) is not None and signed > past.observed_at.timestamp()

    return [login for login in dict.fromkeys(logins) if stale(login)]


async def _vendor(login: Login, environment: Mapping[str, str]) -> None:
    """`login`'s own program asked its usage once, on that login alone. Never raises: asked beside the others, an error here
    would cancel them while their programs start, and the loop never returns from that (2026-11-28)."""
    provider, subscription = login
    if (program := PROVIDERS.get(provider)) is None:
        return
    try:
        asked = time.time()
        usage = await program.current_usage(held_environment(_environment(login, environment)), timeout=VENDOR_SECONDS)
        if usage:
            if subscription is not None:
                Subscription.of(subscription).observe(usage)
            quota.usage_heard(provider, usage, asked=asked, subscription=subscription)
    except Exception as error:   # noqa: BLE001 — see above; the login stays unread, said here
        log.warning("the usage of %s login %s could not be read: %s", provider, subscription or "(this PC's own)", error)


async def read_unread(logins: Sequence[Login], environment: Mapping[str, str], rule: SwitchPolicy, *, vendor: bool = True) -> None:
    """Each of `logins` never read here is read once: the server's reading, else (`vendor`) its program's, the programs asked
    side by side (`VENDOR_SECONDS` at most in all). Never raises: one that cannot be read stays unread, and says so in the log."""
    try:
        if not (due := _claim(_unread(logins, rule, environment), "program" if vendor else "server", environment)):
            # What waits on them names each by its account (`admission.Hold.said`); the server's reading below carries the names too.
            await asyncio.to_thread(login_names.learn, logins)
            return
        server = await asyncio.to_thread(ServerUsage.asked)
        for provider, subscription in due:
            # Kept as readings only: an older reading of the server's never lifts a pause this PC heard since (`quota.usage_heard`).
            if windows := server.of((provider, subscription)):
                if subscription is None:
                    quota.keep_own_readings(provider, windows)
                elif Subscription.signed_in(subscription):   # one whose folder no longer reads keeps nothing, the others still do
                    Subscription.of(subscription).observe(windows)
        if vendor:
            await asyncio.gather(*(_vendor(login, environment) for login in _unread(due, rule, environment)))
    except Exception as error:   # noqa: BLE001 — a reading that fails never fails the start or the turn it was read for
        log.warning("the usage of %d logins was not read: %s", len(logins), error)


def read_now(logins: Sequence[Login], environment: Mapping[str, str], rule: SwitchPolicy) -> None:
    """`read_unread` for a caller that is not a coroutine, whether or not a loop runs in its thread."""
    if not logins:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(read_unread(logins, environment, rule))
        return
    with ThreadPoolExecutor(max_workers=1) as aside:
        aside.submit(asyncio.run, read_unread(logins, environment, rule)).result()


def _walked_from(run: "reg.AgentRun", *, programs: bool) -> list[Login]:
    """The logins stopped `run`'s next turn could walk to (`walk.logins_of`), its own left out; `programs`: on the other
    programs a conversation can move to as well."""
    names = [run.provider, *(name for name, program in PROVIDERS.items()
                             if programs and name != run.provider and program.auth_home_env and not walk.keyed(program) and program.available())]
    return [(name, login) for name in names for login in walk.logins_of(run, name) if (name, login) != (run.provider, run.subscription_id)]


def unread_for_resume(run: "reg.AgentRun") -> bool:
    """Whether another login of `run`'s program its vendor has not shut was never read: its next turn's dispatcher has something
    to learn before what this PC remembers of its own login is dropped (`AgentRun.prepare_continue`)."""
    try:
        open_ones = [login for login in _walked_from(run, programs=False) if quota.shut(login[0], run.model, subscription=login[1]) is None]
        return bool(_unread(open_ones, SwitchPolicy.current(online=False), dict(Caller.environ())))
    except Exception as error:   # noqa: BLE001 — see `read_unread`
        log.warning("run %s: which logins it could move to were never read is unknown: %s", run.run_id[:8], error)
        return False


def read_for_resume(run: "reg.AgentRun", *, refused: bool = False) -> None:
    """Before stopped `run`'s next turn is walked, outside every record lock: its login shut or at a share of his (`refused`:
    its vendor just said so), the logins it could walk to that were never read here are read once. Never raises."""
    try:
        rule = SwitchPolicy.current(online=False)
        shut = refused or quota.shut(run.provider, run.model, subscription=run.subscription_id) is not None
        if shut or rule.reached(Subscription.readings(run.provider, run.subscription_id)) is not None:
            # A conversation of his at a share goes to another login of its program alone (`walk.of_run`): no other program is asked.
            read_now(_walked_from(run, programs=shut or run.origin == "pc"), dict(Caller.environ()), rule)
            # The turn may go on on another login: one his server lists as his here (`walk.of_run`), both named by their account in
            # the line saying so (`walk.handover_line`). The reading above, when one was asked, is this answer too: nothing asked twice.
            login_names.AccountNames.current(online=True)
    except Exception as error:   # noqa: BLE001 — see `read_unread`
        log.warning("run %s: the usage of the logins it could move to was not read: %s", run.run_id[:8], error)
