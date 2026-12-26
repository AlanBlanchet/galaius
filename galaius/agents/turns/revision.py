"""Whether an idle run takes its role's current revision when a person writes to it, or keeps the one it runs on, and why.

A run keeps its instructions, tools and model rule from `AgentRun.agent_ref`, set at its launch. Kept for good, a conversation of
several days never read a rule changed since. It moves once its vendor no longer holds its prompt cached
(`AgentProvider.prompt_cache_seconds`): that turn sends the whole conversation again whatever its instructions, so a move adds
nothing to it, where a move before that would pay for all of it.

`decide` is the one reading: the queue moves a turn by it (`agent_queue.QueueItem.begin_locked`), `galaius run` says it.
"""

import time
from typing import Literal

from galaius_core import AgentRevisionRef
from pydantic import BaseModel, ConfigDict, Field

from galaius.agents import registry as reg
from galaius.agents.catalog.entries import AgentCatalog
from galaius.agents.policy import Policy
from galaius.agents.providers import provider_for

#: Why it moves (`lapsed`), or stays: it runs on its role's head or on none (`current`), its CLI takes no new instructions in a
#: conversation (`program`), it was started on an older revision while a newer one existed (`chosen`), its parent's revision names
#: its own (`parent`), the head would take a tool from it, change its model rule or its effort, a revision is not kept here or could not be launched, a turn
#: of it runs, its prompt is still cached (`warm`).
MoveReason = Literal["lapsed", "current", "program", "chosen", "parent", "tools", "model", "effort", "unreadable", "working", "warm"]


class RevisionMove(BaseModel):
    """What a person's message does to the revision of an idle run: `moves` to `head`, or why not."""

    model_config = ConfigDict(frozen=True)

    reason: MoveReason
    own: AgentRevisionRef | None = None
    #: Its role's revision now; None when it could not be read.
    head: AgentRevisionRef | None = None
    #: What `reason` names: the tools, the two rules, the two efforts, the parent run, the error.
    detail: str = ""
    #: When its prompt cache lapses (`warm`).
    lapses_at: float | None = None
    #: The turn of the run this was decided after (`AgentRun.lifecycle_token`): once another began, it says nothing.
    after: str | None = Field(default=None, exclude=True)

    @property
    def moves(self) -> bool:
        return self.reason == "lapsed"

    @property
    def behind(self) -> bool:
        """A newer revision of its role exists than the one it runs on, as far as this could read."""
        return self.reason != "current"

    def lands(self, run: reg.AgentRun) -> AgentRevisionRef | None:
        """The revision `run`'s next turn runs on by this decision: its own when it stays, or began a turn since."""
        return self.head if self.moves and (run.agent_ref, run.lifecycle_token) == (self.own, self.after) else run.agent_ref

    def sentence(self) -> str:
        """Why it does not run on its role's head, and when it will."""
        match self.reason:
            case "lapsed":
                return "moves at the next message a person sends"
            case "warm":
                return "its prompt is still cached: moves at the first message a person sends after " + (
                    time.strftime("%d/%m %H:%M", time.localtime(self.lapses_at)) if self.lapses_at else "its next turn's cache lapses")
            case "working":
                return "a turn of it is running, which keeps its instructions"
            case "program":
                return f"stays: {self.detail} takes no new instructions in a conversation already begun"
            case "chosen":
                return "stays: it was started on this revision while a newer one existed"
            case "parent":
                return f"stays: its parent run {self.detail} names this revision"
            case "tools":
                return f"stays: the newer one takes from it {self.detail}"
            case "model" | "effort":
                return f"stays: the newer one changes its {self.reason} ({self.detail})"
            case "unreadable":
                return f"stays while its role cannot be read: {self.detail}"
        return "runs on its role's current revision"


def decide(run: reg.AgentRun, *, now: float | None = None) -> RevisionMove:
    """What a person's message does to `run`'s revision at `now`, from what this computer keeps alone: no server is asked, so a
    message never waits on it here and no refusal of it costs this computer its access. Never raises: what is not kept, or
    could not be launched, leaves the run where it is."""
    own = run.agent_ref
    if own is None or not run.agent or run.community is not None:
        return RevisionMove(reason="current", own=own)
    try:
        if (catalog := AgentCatalog.on_disk()) is None:
            return RevisionMove(reason="current", own=own)
        listed = catalog.role(run.agent)
        head = AgentRevisionRef(id=listed.id, revision=listed.revision)
        kept = catalog.kept_at(own)
        if head == own or (kept is not None and head.id == own.id and not kept.superseded(run.agent)):
            return RevisionMove(reason="current", own=own, head=head)
        if head.id != own.id:
            return RevisionMove(reason="unreadable", own=own, detail=f"another agent plays {run.agent} now")
        latest = catalog.kept_at(head)   # raises on instructions no launch could run on
        reason, detail = _hold(run, None if kept is None else Policy.from_catalog(kept), Policy.from_catalog(latest))
    except (ValueError, OSError) as error:   # a catalog or policy error is a ValueError
        return RevisionMove(reason="unreadable", own=own, detail=str(error))
    ended, lapses_at = run.last_turn_end or run.finished_at, None
    if reason == "lapsed" and run.working():
        reason = "working"
    elif reason == "lapsed":
        lapses_at = ended + provider_for(run.provider).prompt_cache_seconds if ended else None
        if lapses_at is None or (time.time() if now is None else now) < lapses_at:
            reason = "warm"
    return RevisionMove(reason=reason, own=own, head=head, detail=detail, lapses_at=lapses_at if reason == "warm" else None, after=run.lifecycle_token)


def _hold(run: reg.AgentRun, kept: Policy | None, latest: Policy) -> tuple[MoveReason, str]:
    """What keeps `run` on its revision whatever its cache, and what that names; `lapsed`: nothing does. `kept`: the policy of
    its revision; None when this computer no longer keeps it: the tools, rule and effort the run's record says its last turns
    had stand for it (its rule's weights are not recorded). A turn that stays reads that revision and keeps it again."""
    role = run.agent
    if not provider_for(run.provider).resumes_role_prompt:
        return "program", run.provider
    if run.revision_chosen:
        return "chosen", ""
    if (held := _parent_names(run, latest.catalog)) is not None:
        return held
    had, has = run.served_tools if kept is None else kept.tools_for(role), latest.tools_for(role)
    if has is not None and (had is None or (lost := [tool for tool in had if tool not in has])):
        return "tools", "every tool its list does not name" if had is None else ", ".join(lost)
    after = _model_rule(latest, role)
    if (before := (run.requested_criterion, *after[1:]) if kept is None else _model_rule(kept, role)) != after:
        return "model", " → ".join(str(rule[0]) for rule in (before, after)) if before[0] != after[0] else "its weights"
    was = run.reasoning if kept is None else kept.effort_for(role, chosen=run.reasoning_set)
    if was != (now := latest.effort_for(role, chosen=run.reasoning_set)):
        return "effort", f"{was} → {now}"
    return "lapsed", ""


def _parent_names(run: reg.AgentRun, catalog: AgentCatalog) -> tuple[MoveReason, str] | None:
    """The hold of a run whose parent's revision names the run's own as its delegate, or can no longer be read here; None: neither. A
    parent whose role left the catalog names nothing."""
    parent = reg.get_run(run.parent_run_id) if run.parent_run_id is not None else None
    if parent is None or parent.agent_ref is None or all(agent.id != parent.agent_ref.id for agent in catalog.snapshot.agents):
        return None
    if (its := catalog.kept_at(parent.agent_ref)) is None:
        return "unreadable", f"the revision of its parent run {parent.run_id[:8]} is not kept on this computer"
    names = any(capability.kind == "delegate" and capability.agent == run.agent_ref for capability in its.launch_agents[0].capabilities)
    return ("parent", parent.run_id[:8]) if names else None


def _model_rule(policy: Policy, role: str) -> tuple[object, ...]:
    """All that ranks the models of `role` under `policy`."""
    return policy.criterion_for(role), policy.weights_for(role), policy.relation_for(role)
