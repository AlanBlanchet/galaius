"""Syncing the agent catalog, its policy hook and community agents."""

import json
import sys
from pathlib import Path
from typing import Annotated
from uuid import UUID

from cyclopts import Parameter
from galaius_core import CommunityKind
from pydantic import ValidationError

from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.agents.catalog.entries import AgentCatalog
from galaius.cli.commands.agents.app import agents_app


@agents_app.command(name="sync")
def agents_sync(
    endpoint: Annotated[str | None, Parameter(name="--endpoint")] = None,
    machine: bool = False,
    workspace: Annotated[str | None, Parameter(name="--workspace")] = None,
    token_file: Annotated[Path | None, Parameter(name="--token-file")] = None,
) -> None:
    """Refresh the server-owned role catalog; save connection settings after validation.

    First sync requires --machine (this PC's own link: its server, company and machine
    token) or --endpoint with --token-file. Later syncs reuse the saved connection.
    --workspace selects a workspace UUID; otherwise the authenticated bootstrap supplies it.
    """
    try:
        if machine:
            if endpoint is not None or workspace is not None or token_file is not None:
                raise ValueError("--machine takes the server and company from this PC's link")
            connection = CatalogConnection.linked()
            if connection is None:
                raise ValueError("this PC is not linked to a Galaius server; run `galaius login`")
        elif endpoint is None:
            if workspace is not None or token_file is not None:
                raise ValueError("connection changes require an explicit --endpoint")
            connection = CatalogConnection.load()
            if connection is None:
                raise ValueError("first sync requires --machine, or --endpoint with --token-file")
        else:
            if token_file is None:
                raise ValueError("--endpoint requires --token-file")
            connection = CatalogConnection(
                endpoint=endpoint.rstrip("/"), workspace_id=workspace,
                auth_mode="token", token_file=token_file.absolute(),
            )
        catalog = AgentCatalog.refresh(connection)
        catalog.connection.save()
    except ValidationError:
        print("ERROR: invalid catalog connection; check endpoint, workspace UUID and auth mode", file=sys.stderr)
        raise SystemExit(2) from None
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    print(json.dumps({
        "status": "current", "workspace": str(catalog.connection.workspace_id),
        "agents": len(catalog.snapshot.agents), "paradigms": len(catalog.snapshot.paradigms),
        "cursor": catalog.snapshot.cursor, "fetched_at": catalog.fetched_at.isoformat(),
    }))


@agents_app.command(name="policy-hook")
def agents_policy_hook() -> None:
    """Apply the shared agent policy to Codex lifecycle events on stdin; no model call."""
    from galaius.hooks.codex_policy import main

    raise SystemExit(main())


@agents_app.command(name="community")
def agents_community(need: str, kind: CommunityKind | None = None, *,
                     subtask: Annotated[tuple[str, ...], Parameter(name="--subtask")] = (),
                     entry: Annotated[tuple[str, ...], Parameter(name="--entry")] = ()) -> None:
    """Search the community library for an agent, skill or prompt made for NEED, each judged for it (fit, quality,
    correctness, size, stars; a refused one cannot start); start one with `galaius agents spawn --community <id> "<task>"`.

    Parameters
    ----------
    subtask
        NEED split into 3-5 sub-tasks, the central one first, written before reading any entry (repeat it); else a
        judge splits NEED.
    entry
        A community entry id, or one of our own skills as ``skill:<name>`` or roles as ``role:<name>``, judged beside what
        NEED finds (repeat it).
    """
    try:
        print(CommunityAgent.search(need, kind, subtask, entry))
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    except CatalogConnectionError as error:
        print(f"ERROR: the community library could not be read: {error}", file=sys.stderr)
        raise SystemExit(2) from None


@agents_app.command(name="assess")
def agents_assess(*name: str, need: str = "", own: bool = False) -> None:
    """Judge entries an agent may load or start, by NAME: a community entry id (agent, skill or prompt), one of our own skills
    as ``skill:<name>``, one of our own roles as ``role:<name>``. Each gets its form (quality, 6 items) and its correctness
    (its concrete claims checked against the sources that govern them, a claim contradicted with its source fails it); its
    fit when NEED is given. Ours below threshold for a need they cover are listed for librarian, never refused (one NEED does
    not fit is « not for this need »). Exit 1 when one of ours is listed.

    Parameters
    ----------
    need
        The need its fit is judged for; none: fit not judged.
    own
        Every skill and role of this PC's agent catalog, beside those named.
    """
    from galaius.agents.catalog.community import own_entries

    try:
        text, below = CommunityAgent.assess([*name, *(own_entries() if own else ())], need)
    except ValueError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    except CatalogConnectionError as error:
        print(f"ERROR: the community library could not be read: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    print(text)
    if below:
        raise SystemExit(1)


@agents_app.command(name="pilot")
def agents_pilot(domain: str, need: str = "", *,
                 entry: Annotated[tuple[str, ...], Parameter(name="--entry")] = (),
                 top: int = 2, role: str = "", at_once: int = 4, max_arms: int = 10, max_usd: float = 20.0) -> None:
    """Pilot community entries in DOMAIN against our own ROLE on the domain's 3 tasks (`galaius.agents.catalog.pilot`):
    review tasks set the entry against our role, build tasks our role with the entry against it alone. Each call starts
    the arms not started and grades what ended: run it again until it prints every verdict (exit 0; 2: arms still at
    work). The arms are fenced children of the run calling it, on its model. An entry refused for the domain's task is
    passed over, said so; the others go on.

    Parameters
    ----------
    need
        The need whose cheap pass picks the entries (its TOP passing agents and skills fit for the domain's task), when
        no --entry is named.
    entry
        A community entry id to pilot (repeat it).
    top
        How many entries the cheap pass of NEED picks.
    role
        Our role arm A runs (its own text, in the same fence as the entry); default by the tasks' kind: visual-critic
        for a review, app-engineer for a build.
    at_once
        Arms at work at once, at most.
    max_arms
        Arms started in DOMAIN, at most.
    max_usd
        No arm starts once the arms started in DOMAIN cost this much, as their runs record it (the spend cap).
    """
    from galaius_core import CommunityQuery

    from galaius.account.workspace import ServerWorkspace
    from galaius.agents.catalog.assessment import Assessor, Judges
    from galaius.agents.catalog.community import candidate
    from galaius.agents.catalog.pilot import TASKS, Pilot, file_of

    try:
        workspace = ServerWorkspace.configured()
        judges = Judges.reachable()
        if not judges.judges:
            raise ValueError("no judge of another family than Claude reachable on this PC: a pilot is graded by two")
        pilot = Pilot(domain, role, judges)
        tasks = pilot.tasks()
        kind = pilot.kind(tasks)
        pilot.role = role or {"review": "visual-critic", "build": "app-engineer"}[kind]
        if entry:
            found = [workspace.community_entry(UUID(one)) for one in entry]
        elif need:
            found = [one for one in CommunityAgent.shown(workspace.community(CommunityQuery(q=need, listed=True)).entries, None) if one.kind in ("agent", "skill") and not one.listed]
            judged = CommunityAgent.assessed(need, found, (), ())
            found = sorted((one for one in found if str(one.id) in judged and not judged[str(one.id)].refused and judged[str(one.id)].fit is not None),
                           key=lambda one: judged[str(one.id)].rank())
        else:
            raise ValueError("name --entry, or a NEED whose cheap pass picks them")
        # Fit for the task the arms are started on, entry by entry (NEED only ranked them): one refused is passed over,
        # the next taken. One copy of a file: the same text, or the same file pinned at two commits, is one entry.
        assessor, files, chosen, passed_over = Assessor(judges, pilot.store), set(), [], []
        for one in found:
            same = {candidate(one).digest, file_of(one.origin_url) or str(one.id)}
            if same & files or len(chosen) >= (len(entry) or top):
                continue
            fit = assessor.assess(tasks[0].task, [candidate(one)], closed=True)[0]
            if fit.refused:
                passed_over.append(f"{one.title} ({one.id}): refused for the {domain} task: {fit.refusal()}")
                continue
            files |= same
            chosen.append(one)
        entries = [(str(one.id), candidate(one).digest, file_of(one.origin_url)) for one in chosen]
        needed = pilot.plan(entries, tasks)
        spent = _arms_cost(pilot.started_runs())
        each = f"; the {spent[1]} arms ended so far cost {spent[0]:.2f} USD, {spent[0] / spent[1]:.2f} each" if spent else ""
        print(f"Pilot {domain} ({kind}): {', '.join(f'{one.title} ({one.id})' for one in chosen) or 'no entry fit'} against {pilot.role}; {TASKS} tasks; "
              f"{len(needed)} arms planned ({sum(1 for one in needed if one[1] == 'a')} of {pilot.role}, the rest "
              f"{'with ' if kind == 'build' else ''}the entries'), at most {max_arms} started, {at_once} at once, none past {max_usd:.2f} USD{each}; "
              f"judged by {judges.said()}.")
        for line in passed_over:
            print(f"- passed over: {line}")
        verdicts, notes = pilot.step(entries, at_once=at_once, max_arms=max_arms, spent=lambda runs: (_arms_cost(runs) or (0.0, 0))[0], max_usd=max_usd)
    except (ValueError, RuntimeError, CatalogConnectionError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    for note in notes:
        print(f"- {note}")
    for verdict in verdicts:
        grades = "; ".join(f"{grade.task} {grade.recall_b}/{grade.of} vs {grade.recall_a}/{grade.of}" + (f", judged {grade.pairwise}" if verdict.kind == "review" else "")
                           for grade in verdict.grades)
        print(f"{verdict.entry}: {verdict.said()} — {grades}; two runs of {verdict.role} differed by {verdict.noise}"
              f"{' (pairwise votes noise here)' if verdict.noisy else ''}" + "".join(f"\n    {reason}" for reason in verdict.reasons))
    spent = _arms_cost(run for verdict in verdicts for run in verdict.arms.values())
    if spent:
        print(f"Arms' cost as their runs record it: {spent[0]:.2f} USD over {spent[1]} runs (on the login each ran on).")
    if len(verdicts) < len(entries):
        raise SystemExit(2)


def _arms_cost(runs) -> tuple[float, int] | None:
    """What the pilot's arm runs cost, as their records say (each run once); None when none says."""
    from galaius.agents import registry as reg

    seen = {run: reg.get_run(run) for run in dict.fromkeys(runs)}
    costs = [record.cost_usd for record in seen.values() if record is not None and record.cost_usd is not None]
    return (sum(costs), len(costs)) if costs else None
