"""One try of a login of an agent program here (`AgentTryRequest`): the fixed prompt (`TRY_PROMPT`) sent through the program's own
one-shot command (`AgentProvider.command`, the one every launch runs) on its cheapest model, with the fewest tools it runs with
(`AgentProvider.fewest_tools`: none, where it can), in a folder of its own, its session removed after. What came of it is read by
the launch walk's own readers: its pre-start check (`run._unavailable`: program switched off, login signed out) and the vendor-refusal readers every run's stream goes through (`quota.classify`,
`AgentProvider.cut_of`) — one classifier, two callers — and what they read is remembered as a launch remembers it."""

import asyncio
import contextlib
import logging
import shutil
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from galaius_core import TRY_DETAIL_MAX, TRY_PROMPT, SubscriptionLimits, SubscriptionTried

from galaius.agents.limits import quota
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionRefused
from galaius.agents.policy import Policy
from galaius.agents.providers import PROVIDERS, AgentProvider, UnsupportedToolPolicy
from galaius.agents.transport.events import RunCut, UsageLedger
from galaius.host.processes import process_group_options, spawnable, stop_process_tree

logger = logging.getLogger(__name__)

#: How many of a program's cheapest models a try asks before its own default: one its vendor refuses to this login
#: (`model_capability_unsupported`) passes to the next.
MODELS_TRIED = 3
#: The shared intent a try runs under: no file it may change (the prompt asks for no tool).
TRY_TOUCH = "read_only"
#: The role a try runs as, defined inline (every program takes a role so: a tool list is held to a named role), and its prompt.
TRY_ROLE, TRY_ROLE_PROMPT = "try", "Answer the message in as few words as it asks for. Use no tool."


def _line(text: str) -> str:
    """The last line of `text` that says something, cut to `TRY_DETAIL_MAX`."""
    return next((line.strip() for line in reversed(text.splitlines()) if line.strip()), "")[:TRY_DETAIL_MAX]


def cheapest_models(provider: AgentProvider, environment: dict[str, str]) -> tuple[str | None, ...]:
    """`provider`'s models a launch here would run, the cheapest first (`MODELS_TRIED` of them), then None: its program's own
    default, which its login always takes. The launch walk's own ranking (`rank_candidates`) and its own cut to what the login
    is served (`AgentProvider.served_models`): each model its vendor refuses costs a start of the program, out of the try's time."""
    from galaius.agents.run import rank_candidates   # noqa: PLC0415 — the launcher module is heavy; a try alone loads it
    from galaius.machine.agents import MODEL_RANKING   # noqa: PLC0415
    from galaius.models.registry import Model   # noqa: PLC0415

    try:
        ranked = rank_candidates(MODEL_RANKING, environment, providers=[provider])
    except (ValueError, RuntimeError, OSError) as error:   # `ModelUnavailable` is a ValueError: no ranking here, its default runs
        logger.info("try of %s: no ranked model (%s); its default runs", provider.name, error)
        ranked = ()
    rows = {candidate.model: Model.named(candidate.catalog_id) if candidate.catalog_id else None for candidate in ranked}
    served = provider.served_models(environment)
    priced = sorted((model for model, row in rows.items() if row is not None and (served is None or model.rsplit("/", 1)[-1] in served)),
                    key=lambda model: rows[model].thrift)
    return (*priced[:MODELS_TRIED], None)


def try_environment(provider: AgentProvider, subscription_id: UUID | None, environment: dict[str, str], folder: Path) -> dict[str, str]:
    """The environment a try of `provider` runs with: `subscription_id`'s login folder bound as a launch binds it (no cap of his:
    a try is one tiny prompt), else this PC's own login; its own run id, so a program writing a per-run folder writes its own."""
    bound = (RunSubscription(subscription_id=subscription_id, limits=SubscriptionLimits()).bound(environment, provider.name)
             if subscription_id is not None else Subscription.unpinned(environment))
    return {**provider.subscription_env(bound, temp_dir=folder), "GALAIUS_RUN_ID": folder.name}


async def _run(argv: list[str], *, cwd: Path, env: dict[str, str], provider: AgentProvider, deadline: float) -> tuple[float | None, str, str, str, int | None]:
    """`argv` run until it ends or `deadline` (loop time): when its first answer token came (s after the start; None: none), the
    session id its stream named, its stdout, its stderr and its exit code (None: stopped at the deadline)."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    process = await asyncio.create_subprocess_exec(*spawnable(argv, env), cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **process_group_options())
    first: float | None = None
    session, out, ledger = "", [], UsageLedger()

    async def read_out() -> None:
        nonlocal first, session
        assert process.stdout is not None
        async for raw in process.stdout:
            line = raw.decode(errors="replace")
            out.append(line)
            with contextlib.suppress(Exception):   # a line its parser cannot read is still kept for the classifier
                event = provider.parse(line, ledger)
                if event is not None:
                    session = session or (event.session_id or "")
                    if first is None and event.kind in ("partial", "text") and event.text.strip():
                        first = loop.time() - started

    reader = asyncio.create_task(read_out())
    errors = asyncio.create_task(process.stderr.read()) if process.stderr is not None else None
    code: int | None = None
    try:
        code = await asyncio.wait_for(process.wait(), timeout=max(deadline - loop.time(), 0.1))
    except TimeoutError:
        await stop_process_tree(process)
    finally:
        if process.returncode is None:
            await stop_process_tree(process)
    with contextlib.suppress(Exception):
        await asyncio.wait_for(reader, timeout=2)
    err = b""
    if errors is not None:
        with contextlib.suppress(Exception):
            err = await asyncio.wait_for(errors, timeout=2)
    return first, session, "".join(out), err.decode(errors="replace"), code


def _forget(provider: AgentProvider, env: dict[str, str], cwd: Path, sessions: tuple[str, ...]) -> None:
    """The session a try left in its login folder, removed: no conversation is kept of it."""
    home = provider.auth_home(env)
    for session in filter(None, sessions):
        for path in provider.session_files(home, cwd, session):
            with contextlib.suppress(OSError):
                path.unlink()
    folder = provider.session_folder(home, cwd)
    if folder != home and folder.is_relative_to(home):   # the folder its sessions of the try's own folder sat in, left empty
        with contextlib.suppress(OSError):
            folder.rmdir()
    runs = home / "runs" / env.get("GALAIUS_RUN_ID", "")
    if env.get("GALAIUS_RUN_ID") and runs.is_dir() and not runs.is_symlink():
        shutil.rmtree(runs, ignore_errors=True)


def classified(provider: AgentProvider, said: str, *, model: str | None, subscription_id: UUID | None, login: str) -> SubscriptionTried | None:
    """What a refused try said, read by the readers every run's stream goes through, and remembered as a launch remembers it
    (`quota.remember`, `quota.pause_login`); None: no refusal they know (a model its vendor refuses this login returns
    `failed` with `model_capability_unsupported` in nothing: its caller asks the next model)."""
    if provider.cut_of(said) is RunCut.login_lost:
        quota.pause_login(provider.name, "login_lost", subscription=subscription_id, said=said)
        return SubscriptionTried(outcome="login_refused", model=model, detail=_line(said))
    kind = quota.classify(said)
    if kind is None or kind == "context_exhausted":
        return None
    quota.remember(kind, provider.name, model, login=login, said=said, subscription=subscription_id)
    if kind != "quota_exceeded":
        return SubscriptionTried(outcome="failed", model=model, detail=_line(said))
    refusal = quota.Refusal.read(said, now=time.time())
    reopens = refusal.reopens_at if refusal is not None else None   # only the instant its vendor said, never a window's guess
    return SubscriptionTried(outcome="limit_reached", model=model, detail=_line(said),
                             resets_at=datetime.fromtimestamp(reopens, UTC) if reopens is not None else None)


async def try_login(provider_name: str, subscription_id: UUID | None, environment: dict[str, str], seconds: float) -> SubscriptionTried:
    """One try of `provider_name`'s login (`subscription_id`'s folder here, None: this PC's own), answered within `seconds`."""
    from galaius.agents.run import _unavailable   # noqa: PLC0415 — the launch walk's own pre-start check

    provider = PROVIDERS.get(provider_name)
    if provider is None:
        return SubscriptionTried(outcome="failed", detail=f"{provider_name} is not an agent program this Galaius knows")
    tools = list(provider.fewest_tools)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds - 2
    folder = Path(tempfile.mkdtemp(prefix=f"try-{uuid.uuid4().hex[:12]}-"))
    try:
        try:
            env = await asyncio.to_thread(try_environment, provider, subscription_id, environment, folder)
        except SubscriptionRefused as refused:
            return SubscriptionTried(outcome="login_refused" if refused.refusal.reason == "not_signed_in" else "failed", detail=str(refused)[:TRY_DETAIL_MAX])
        policy = await asyncio.to_thread(Policy.load)
        auth: dict[tuple[str, str], tuple[bool | None, str]] = {}
        skipped = await _unavailable(provider, policy, permission_mode=TRY_TOUCH, images=False, allowed_tools=tools, denied_tools=(),
                                     env=env, auth_cache=auth, route_key=str(subscription_id), coarse_accepted=True)
        login = auth.get((provider.name, str(subscription_id)), (None, ""))[1]
        if skipped is not None:
            if skipped.code == "provider_off":
                return SubscriptionTried(outcome="program_off", detail=skipped.message[:TRY_DETAIL_MAX])
            if skipped.code == "unauthenticated":
                quota.pause_login(provider.name, "login_lost", subscription=subscription_id, said=skipped.message)
                return SubscriptionTried(outcome="login_refused", detail=skipped.message[:TRY_DETAIL_MAX])
            if skipped.code != "auth_check_failed":   # its login reads neither way: the vendor is asked, as a launch asks it
                return SubscriptionTried(outcome="failed", detail=skipped.message[:TRY_DETAIL_MAX])
        last = SubscriptionTried(outcome="failed", detail="no answer")
        for model in await asyncio.to_thread(cheapest_models, provider, env):
            if loop.time() >= deadline:
                break
            run_id = str(uuid.uuid4())
            try:
                argv = provider.command(TRY_PROMPT, cwd=str(folder), model=model, mcp_config=None, run_id=run_id, permission_mode=TRY_TOUCH,
                                        agent=TRY_ROLE, agent_prompt=TRY_ROLE_PROMPT, allowed_tools=tools, coarse_accepted=True, environment=env)
            except (UnsupportedToolPolicy, ValueError) as error:
                return SubscriptionTried(outcome="failed", model=model, detail=str(error)[:TRY_DETAIL_MAX])
            first, session, out, err, code = await _run(argv, cwd=folder, env=env, provider=provider, deadline=deadline)
            await asyncio.to_thread(_forget, provider, env, folder, (run_id, session))
            said = f"{out}\n{err}"
            if first is not None and code in (0, None):
                quota.login_back(provider.name, subscription=subscription_id)
                return SubscriptionTried(outcome="works", seconds=round(first, 2), model=model)
            if (refused := classified(provider, said, model=model, subscription_id=subscription_id, login=login)) is not None:
                if quota.classify(said) == "model_capability_unsupported":
                    last = refused
                    continue
                return refused
            if code is None:
                return SubscriptionTried(outcome="failed", model=model, detail=f"no answer within {seconds:.0f} s")
            last = SubscriptionTried(outcome="failed", model=model, detail=_line(err) or _line(out) or f"exited with code {code}")
            if model is not None and first is None:
                continue   # a model this login may not take, said in words no reader knows: the next, then its default
            return last
        return last
    finally:
        shutil.rmtree(folder, ignore_errors=True)

