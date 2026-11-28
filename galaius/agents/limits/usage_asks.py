"""A login the walk would move to is never refused for want of a reading before it is read once: his server's (what his
PCs reported, `GET /v1/machines/subscription-usage`), else its own program asked once on this PC (owner 2026-11-28: « Before
refusing such a login, read its usage once »). A reading is kept where every reader of this PC finds it
(`Subscription.readings`); a login neither tells of is asked again after `ASK_AGAIN_SECONDS`."""

import asyncio
import json
import logging
import time
from collections.abc import Mapping, Sequence
from typing import Self
from uuid import UUID

import httpx
from galaius_core import UsageWindow
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.account.caller import Caller
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.agents.limits import quota, walk
from galaius.agents.limits.subscriptions import Subscription, SubscriptionRefused
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.providers import PROVIDERS, held_environment

log = logging.getLogger(__name__)

#: A login of this PC as the walk names it: its program, its subscription (None: this PC's own login).
Login = tuple[str, UUID | None]
#: How long after a login was read once, to no avail, before it is read again.
ASK_AGAIN_SECONDS = 600
#: How long its program gets to say its usage: a start waits for it.
VENDOR_SECONDS = 15


class ServerUsage(BaseModel):
    """`GET /v1/machines/subscription-usage`: the readings the server holds for this PC's owner, of each subscription signed in
    here (`subscriptions`) and of this PC's own login of each program (`logins`)."""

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
            return cls.model_validate_json(response.content)
        except (httpx.HTTPError, CatalogConnectionError, ValidationError, OSError) as error:
            log.info("his logins' usage could not be read from the server: %s", error)
            return cls()

    def of(self, login: Login) -> tuple[UsageWindow, ...]:
        provider, subscription = login
        return self.logins.get(provider, ()) if subscription is None else self.subscriptions.get(subscription, ())


def _claim(logins: Sequence[Login]) -> list[Login]:
    """Those of `logins` no process of this PC asked within `ASK_AGAIN_SECONDS`, claimed by this one."""
    now = time.time()
    with reg.shared_state("usage-asks") as (raw, write, _keep):
        try:
            asked = {key: at for key, at in json.loads(raw or b"{}").items() if now - at < ASK_AGAIN_SECONDS}
        except (ValueError, TypeError, AttributeError):
            asked = {}
        due = [login for login in logins if f"{login[0]}#{login[1] or ''}" not in asked]
        if due:
            write(json.dumps(asked | {f"{provider}#{subscription or ''}": now for provider, subscription in due}).encode())
    return due


def _unread(logins: Sequence[Login], rule: SwitchPolicy) -> list[Login]:
    return [login for login in dict.fromkeys(logins) if not rule.read(Subscription.readings(*login))]


async def _vendor(login: Login, environment: Mapping[str, str]) -> None:
    """`login`'s own program asked its usage once, on that login alone."""
    provider, subscription = login
    if (program := PROVIDERS.get(provider)) is None:
        return
    own = Subscription.unpinned(environment)
    try:
        named = own if subscription is None else {**own, **Subscription.of(subscription).overlay()}
        asked = time.time()
        usage = await program.current_usage(held_environment(named), timeout=VENDOR_SECONDS)
    except (SubscriptionRefused, OSError) as error:
        log.info("the usage of %s login %s could not be read: %s", provider, subscription or "(this PC's own)", error)
        return
    if usage:
        if subscription is not None:
            Subscription.of(subscription).observe(usage)
        quota.usage_heard(provider, usage, asked=asked, subscription=subscription)


async def read_unread(logins: Sequence[Login], environment: Mapping[str, str], rule: SwitchPolicy, *, vendor: bool = True) -> None:
    """Each of `logins` never read here is read once: the server's reading, else (`vendor`) its program's."""
    if not (due := _claim(_unread(logins, rule))):
        return
    server = await asyncio.to_thread(ServerUsage.asked)
    for provider, subscription in due:
        # Kept as readings only: an older reading of the server's never lifts a pause this PC heard since (`quota.usage_heard`).
        if windows := server.of((provider, subscription)):
            if subscription is None:
                quota.keep_own_readings(provider, windows)
            else:
                Subscription.of(subscription).observe(windows)
    if vendor:
        for login in _unread(due, rule):
            await _vendor(login, environment)


def read_for_resume(run: "reg.AgentRun") -> None:
    """Before stopped `run`'s next turn is walked (`agent_queue.dispatch`, outside every record lock): its login shut or at a
    share of his, the logins it could walk to that were never read here are read once. Never raises: a reading that cannot be
    had leaves the turn as it was."""
    try:
        rule = SwitchPolicy.current(online=False)
        shut = quota.shut(run.provider, run.model, subscription=run.subscription_id) is not None \
            or run.origin == "pc" and rule.reached(Subscription.readings(run.provider, run.subscription_id)) is not None
        if not shut:
            return
        current = (run.provider, run.subscription_id)
        logins = [(name, login) for name, program in PROVIDERS.items()
                  if name == run.provider or program.auth_home_env and not walk.keyed(program) and program.available()
                  for login in walk.logins_of(run, name) if (name, login) != current]
        if logins:
            asyncio.run(read_unread(logins, dict(Caller.environ()), rule))
    except Exception as error:   # noqa: BLE001 — a reading that fails never stops the turn it was read for
        log.warning("run %s: the usage of the logins it could move to was not read: %s", run.run_id[:8], error)
