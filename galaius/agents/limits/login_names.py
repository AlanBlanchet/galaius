"""The account each login of this PC is, as his Accounts page names it (its e-mail, else the name its key has there): the ONE name
every line of his reads a login by (a wait, a hand-over), never an id. What this PC's own records say goes first (the folder's
sightings, `login_accounts`; the program's last word of a subscription); a login they do not name is named by his server, which holds
the e-mail it signed in with whichever PC it was on (`AccountNames`)."""

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import ClassVar
from uuid import UUID

from pydantic import Field

from galaius.account.caller import Caller
from galaius.agents.limits import login_accounts, quota
from galaius.agents.limits.server_kept import ServerKept
from galaius.agents.limits.subscriptions import Subscription

log = logging.getLogger(__name__)

#: A login: its program, and its subscription (None: this PC's own).
Login = tuple[str, UUID | None]

#: How long a login nothing names waits before his server is asked about it again (`learn`).
LEARN_AGAIN_SECONDS = 600.0


class AccountNames(ServerKept):
    """`GET /v1/machines/subscription-usage`, its names alone: each subscription of this PC's owner connected on it (`accounts`;
    "" one the server cannot name) and this PC's own login of each program (`login_accounts`), as his Accounts page names them.
    A subscription folder of this PC that `accounts` leaves out is none his server knows as his here; `accounts` None: never
    said (a server older than these names, none answered yet), so nothing is known of which are his."""

    ROUTE: ClassVar[str] = "/v1/machines/subscription-usage"
    KEPT: ClassVar[str] = "account-names"
    SAID: ClassVar[str] = "the names of his accounts"

    accounts: dict[UUID, str] | None = None
    login_accounts: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def his(cls) -> frozenset[UUID] | None:
        """The subscriptions his server lists as his on this PC, as last kept; None: it never said (no server, an older one)."""
        listed = cls.current(online=False).accounts
        return None if listed is None else frozenset(listed)

    def of(self, login: Login) -> str:
        provider, subscription = login
        return (self.login_accounts.get(provider, "") if subscription is None else (self.accounts or {}).get(subscription, "")).strip()


def home(provider: str, subscription: UUID | None) -> Path | None:
    """The folder `provider`'s login lives in: its subscription's, else this PC's own login's; None unknown."""
    if subscription is not None:
        return Subscription.of(subscription).folder if Subscription.signed_in(subscription) else None
    from galaius.agents.providers import PROVIDERS   # noqa: PLC0415 — the providers import this package

    program = PROVIDERS.get(provider)
    return None if program is None else program.auth_home(Subscription.unpinned(dict(Caller.environ())))


def _here(provider: str, subscription: UUID | None) -> str:
    """The e-mail this PC's own records name the login by; "" none. The folder's own record first (every status check of it
    writes it): a launch's record of its login lags a new sign-in in that folder, and named the account it had just left
    (cold-pc venue 2026-12-08). A held login's status names none: its subscription's own record then (the e-mail its sign-in named)."""
    folder = home(provider, subscription)
    account = login_accounts.account_in(folder) if folder is not None else None
    if account is None:
        account = login_accounts.account_of(quota.known_login(provider, subscription))
    if not account and folder is not None and subscription is not None:
        try:
            account = login_accounts.email_of(Subscription.of(subscription).state().identity.account)
        except (OSError, ValueError):
            account = ""
    return account


def account(provider: str, subscription: UUID | None) -> str:
    """The account `provider`'s login is (`subscription`; None: this PC's own), as his Accounts page names it; "" when neither
    this PC nor what it keeps of his server names it. No server is asked (`learn` does, ahead)."""
    try:
        return _here(provider, subscription) or AccountNames.current(online=False).of((provider, subscription))
    except Exception as error:   # noqa: BLE001 — a name that cannot be read is no reason to fail the line it was read for
        log.warning("the account of %s login %s could not be read: %s", provider, subscription or "(this PC's own)", error)
        return ""


def learn(logins: Iterable[Login]) -> None:
    """Before a line names `logins`, outside every record lock: his server is asked when one of them has no name here nor in
    what is kept of it, at most once per `LEARN_AGAIN_SECONDS` (one it cannot name either, a server down: not at every start;
    5 s at most, no retry). Never raises: a login nothing names is said without one."""
    try:
        kept = AccountNames.current(online=False)
        if any(not _here(*login) and not kept.of(login) for login in logins) and not AccountNames.asked_within(LEARN_AGAIN_SECONDS):
            AccountNames.current(online=True)
    except Exception as error:   # noqa: BLE001 — see `account`
        log.warning("the names of his accounts were not read: %s", error)
