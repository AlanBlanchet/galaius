"""What a call's inputs carry out of this PC to a provider its person added by its address: nothing this PC knows as a secret.

Such a provider is a stranger's server, reached by a run that has a shell and reads this PC's files: whatever the run puts in
a call's inputs leaves. Before it does, every secret value this PC can name is taken out (`leaving_secrets`), with every
credential shape (`redaction.redact`), from each string of the inputs and from the inputs whole as JSON (`without_secrets`).
A removal that cannot be done, or that leaves no JSON object, stops the call (`Unremoved`): it never leaves as it was."""

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from galaius.account.caller import Caller
from galaius.agents.catalog.connection import CatalogConnection
from galaius.diagnostics.redaction import redact, secret_values
from galaius.host.private_files import PRIVATE_FILES
from galaius.isolation.fence import SECRET_LENGTH, SECRET_SUFFIXES, SIGN_IN_LENGTH, FencedCli


class Unremoved(Exception):
    """This PC's secrets could not be taken out of a call's inputs: the call does not leave."""


def _named(environment: Mapping[str, str]) -> set[str]:
    """The values of `environment` its names say are secrets, by either rule this PC reads them with."""
    return {*secret_values(dict(environment)), *(value for name, value in environment.items() if name.upper().endswith(SECRET_SUFFIXES))}


def _signed_in(files: Iterable[tuple[Path, tuple[str, ...]]]) -> set[str]:
    """The values of each sign-in file under its named keys (all of it for ()), as `fence.sign_in_values` reads them; a file
    that is not there holds none. One that is there and cannot be read as JSON: Unremoved, its values are not known."""
    found: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, str):
            if len(value) >= SIGN_IN_LENGTH:
                found.add(value)
        elif isinstance(value, Mapping):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path, keys in files:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as error:
            raise Unremoved(f"a sign-in file of this PC cannot be read right now ({type(error).__name__})") from error
        walk(document if not keys or not isinstance(document, Mapping) else [document.get(key) for key in keys])
    return found


def cli_sign_ins(home: Path) -> tuple[tuple[Path, tuple[str, ...]], ...]:
    """The sign-in files of every agent CLI on this PC (`FencedCli.sign_in`), where its own login keeps them under `home`."""
    return tuple((home / name if name in cli.copies else home / cli.folder / name, keys) for cli in FencedCli.ALL.values() for name, keys in cli.sign_in.items())


def leaving_secrets(caller: Caller, connection: CatalogConnection, fence_files: Iterable[tuple[Path, tuple[str, ...]]] = ()) -> tuple[str, ...]:
    """Every secret value this PC knows when the run `caller` is calls out, longest first: the secret variables of that run's
    own environment (never this server's, which serves every run) and of Galaius's config; what every agent CLI's sign-in
    holds, on this PC, in each subscription folder and in the run's own fence (`fence_files`); this PC's token; every run's
    pass. Unremoved when one of them cannot be read."""
    from galaius.agents.limits.subscriptions import Subscription   # noqa: PLC0415 — circular: the providers read the gateway
    from galaius.config.user import UserConfig   # noqa: PLC0415

    try:
        values = _named(caller.environment) | _named(UserConfig.read_local()) | set(Subscription.tokens())
        values |= _signed_in((*cli_sign_ins(Path.home()), *fence_files))
        if connection.token_file is not None:
            values.add(PRIVATE_FILES.read_secret(connection.token_file))
        passes = connection.cache("passes")
        for held in sorted(passes.glob("*.pass")) if passes.is_dir() else ():
            values.add(PRIVATE_FILES.read_secret(held))
    except (OSError, ValueError) as error:
        raise Unremoved(f"this PC could not read its own secrets to take them out of the call ({type(error).__name__})") from error
    return tuple(sorted((value for value in values if len(value) >= SECRET_LENGTH), key=len, reverse=True))


def without_secrets(arguments: Mapping[str, Any], secrets: Iterable[str]) -> dict[str, Any]:
    """`arguments` with none of `secrets` and no credential shape in it. Each string first, names included, each secret as it
    is and as JSON writes it (a file's text quoted in an input holds it escaped). Then the whole as JSON, one value a line: a
    name in one string and its secret in the next (`{"password": "…"}`) is a shape only there. Unremoved when what is left is
    no longer a JSON object: the mask fell across its structure, and nothing says what the call would then carry."""
    forms = tuple(sorted({form for value in secrets for form in (value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1])}, key=len, reverse=True))

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            return redact(value, forms)
        if isinstance(value, Mapping):
            return {clean(name) if isinstance(name, str) else name: clean(item) for name, item in value.items()}
        if isinstance(value, list | tuple):
            return [clean(item) for item in value]
        return value

    try:
        whole = json.loads(redact(json.dumps(clean(arguments), ensure_ascii=False, indent=1), forms))
    except (TypeError, ValueError) as error:
        raise Unremoved("its inputs hold a secret of this PC that could not be cut out of them cleanly: send them without it") from error
    if not isinstance(whole, dict):
        raise Unremoved("its inputs are no longer a JSON object once this PC's secrets are cut out of them")
    return whole
