"""How agents run here: profiles, toolsets, paradigms, and which providers are switched on.

    ~/.galaius/agents.json
    {
      "profiles":  {"eyes": "cap.vlm and gui.screenspot > 0.85 and price.in < 10"},
      "agents":    {"visual-critic": "@eyes", "ux-critic": "@eyes"},
      "toolsets":  {"vision": ["screenshot", "review_ui"], "browse": ["navigate", "@vision"]},
      "agent_tools": {"visual-critic": ["@browse"]},
      "paradigms": {"tester": [{"paradigm": "coding", "as": "system_prompt"}]},
      "providers": {"claude": true, "codex": false}
    }

Four asks, one shape. A PROFILE is a model rule written once, worn by many agents; a TOOLSET is a
set of tools named once instead of spelling `mcp__galaius__…` at every call site; a PARADIGM
assignment is instruction content written once and PROJECTED per agent, choosing whether that
agent carries it always (`system_prompt`) or loads it on demand (`skill`) — same content,
different altitude per agent; a PROVIDER switch says whether galaius drives agents through that
vendor at all. Each is a NAME standing for something you'd otherwise repeat, so they share one
file and one grammar instead of four conventions to remember.

Everything is validated when the file is READ — unknown profile, toolset cycle, unknown
projection kind — because the alternative is discovering it at 3am when that agent spawns.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Callable, Mapping
from typing import Any, Literal, get_args
from galaius_core import AgentRelation, AgentRevisionRef, ReasoningLevel, tier_of

from galaius.agents.catalog.entries import AgentCatalog
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.agents.gateway.tool_gateway import SPAWN_TOOL, AgentToolList, ToolGateway
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.catalog.vocabulary import TouchScope
from galaius.config.place_rules import PLACE_RULES
from galaius.host.atomic_file import replace_held_open
from galaius.host.file_lock import exclusive
from galaius.host.paths import UserPaths
from galaius.config.user import UserConfig
from galaius_core import ModelRelation

#: The two altitudes a paradigm can be projected at for one agent. Closed on purpose: a third
#: spelling ("prompt", "sticky-note") is a typo, silent until spawn.
ParadigmProjection = Literal["skill", "system_prompt"]
_PROJECTIONS: tuple[ParadigmProjection, ...] = ("skill", "system_prompt")


@dataclass(frozen=True)
class ParadigmAssignment:
    """One paradigm, worn by one agent, at one altitude."""

    paradigm: str
    projection: ParadigmProjection


class PolicyError(ValueError):
    """A policy file that cannot be honoured. Raised at LOAD, naming what to fix."""


#: How vendor CLIs address an MCP server's tools. galaius's own tools are the ones named here,
#: so the prefix is added rather than typed forty times.
TOOL_PREFIX = PLACE_RULES.tool_prefix

#: What a catalog-connected PC still reads from ~/.galaius/agents.json's `defaults`: the permission its agents start with,
#: a ceiling the web never raises (`MachineAgentSettings`). Every rule choosing a model or a program is the catalog's.
LOCAL_DEFAULTS = frozenset({"touch"})
#: The key of ~/.galaius/agents.json naming the roles paused on this PC (`Policy.paused_roles`).
PAUSED_ROLES = "paused_roles"
#: Beside the agent registry: the ignored keys of ~/.galaius/agents.json this PC already named once (`Policy.ignored_notice`).
IGNORED_SAID = "ignored-local-rules.json"


def policy_path() -> Path:
    """Where the policy lives: beside `config.env`, the one store every front end shares.

    NOT under the debug dir: a box that relocates its dumps (`GALAIUS_DEBUG_DIR`) would drag the
    policy along — the CLI once looked for `<repo>/out/agents.json` while the panel wrote
    `~/.galaius/agents.json`: one fact in two files, and a choice that never bit. The extension
    computes the same path on its own (`agentModels.ts`); `tests/config/test_paths.py` holds the two together.
    """
    return UserConfig.PATH.parent / "agents.json"


def _paused_roles(raw: Mapping[str, object], path: Path) -> tuple[str, ...]:
    """The roles `raw` (the policy file at `path`) pauses on this PC (`PAUSED_ROLES`): a list of role names, none when absent."""
    paused = raw.get(PAUSED_ROLES) or []
    if not isinstance(paused, list) or not all(isinstance(role, str) for role in paused):
        raise PolicyError(f"{path}: `{PAUSED_ROLES}` must be a list of role names")
    return tuple(paused)


@dataclass
class Policy:
    profiles: dict[str, str] = field(default_factory=dict)
    agents: dict[str, str] = field(default_factory=dict)
    toolsets: dict[str, list[str]] = field(default_factory=dict)
    #: Each role's tools; a role absent from it has every tool, one listed with none has no tool at all.
    agent_tools: dict[str, list[str]] = field(default_factory=dict)
    paradigms: dict[str, list[ParadigmAssignment]] = field(default_factory=dict)
    providers: dict[str, bool] = field(default_factory=dict)
    defaults: dict[str, str] = field(default_factory=dict)
    reasoning: dict[str, str] = field(default_factory=dict)
    #: Optional model-specific effort override. Keys use the standard `provider/model` id; this
    #: is applied after candidate selection, so one role can keep a cheaper model shallow and a
    #: stronger model deep without teaching the caller a vendor flag.
    reasoning_models: dict[str, str] = field(default_factory=dict)
    #: Each role's `AgentRevision.relations` (`relation`): who may call it, how many of its runs answer.
    relations: dict[str, tuple[AgentRelation, ...]] = field(default_factory=dict)
    #: Each role's department as the workspace holds it (`AgentRevision.department`): never read from this PC's file.
    departments: dict[str, str] = field(default_factory=dict)
    #: The departments whose roles are checks any role may ask for: on a role of one of them, `*` among its callers names
    #: every caller for a start (`open_to_all`). On every other role `*` only says how many of its runs answer whoever
    #: may call it: a maker or a lead is started by a declared delegate's holder or a caller its relations name.
    open_departments: tuple[str, ...] = ("quality", "research")
    #: The department whose roles direct: the agent heading a conversation gives them the work, each starts its own people (`directs`).
    direction: str = "direction"
    #: The department whose roles are checks (`is_check`), and the role that orders one nobody leads.
    checks: str = "quality"
    checks_director: str = "production-manager"
    #: The roles no agent starts on this PC, whatever names them (`paused_roles` in ~/.galaius/agents.json; none by
    #: default): the person's own terminal still starts them. Removing the key lifts it.
    paused_roles: tuple[str, ...] = ()
    #: Per-agent providers explicitly ALLOWED to run it under COARSE (sandbox-scope, not per-tool)
    #: enforcement — a machine-local acceptance, same footing as `providers` (a role's own
    #: allowed/denied tool list stays catalog- or file-owned; this only says whether a provider
    #: that cannot express that list may run the role anyway, under its own sandbox instead).
    #: Never a default: a CLI that cannot enforce a role's tool list is refused unless the
    #: operator names this tradeoff here.
    coarse_tool_policy: dict[str, list[str]] = field(default_factory=dict)
    #: Each role's model-choice weights (`ModelRelation`), from its ONLINE record (the server catalog, its last fetched copy
    #: offline): owner 2026-11-16 « the rules should be online, not local ! ». A role without one ranks by the default.
    model_relation: dict[str, ModelRelation] = field(default_factory=dict)
    #: The keys of ~/.galaius/agents.json a catalog-connected PC does not obey (`from_catalog`), as `section` or
    #: `section.key`; reported, never applied.
    ignored: tuple[str, ...] = ()
    catalog: AgentCatalog | None = None
    #: The external tools the server connects each role to, served on this PC by galaius's MCP
    #: server (`galaius.agents.gateway.tool_gateway`): read with the catalog, added to each role's tools.
    gateway: AgentToolList = field(default_factory=AgentToolList)
    #: His switch between logins as his server holds it (`SwitchPolicy`), read with the catalog: what every start and resume
    #: that may leave a login reads.
    switch: SwitchPolicy = field(default_factory=SwitchPolicy)

    @classmethod
    def load(cls, path: Path | None = None) -> "Policy":
        """Read the policy, or an empty one. A missing file is not an error — most people never
        write one, and galaius's defaults must work with nothing configured at all."""
        if path is None:
            try:
                catalog = AgentCatalog.active()
            except CatalogConnectionError as error:
                raise PolicyError(str(error)) from error
            if catalog is not None:
                return cls.from_catalog(catalog)
        path = Path(path) if path is not None else policy_path()
        try:
            raw = json.loads(path.read_text())
        except FileNotFoundError:
            return cls()
        except (OSError, ValueError) as err:
            raise PolicyError(f"{path} is not readable policy: {err}") from err
        if not isinstance(raw, dict):
            raise PolicyError(f"{path} must hold an object")
        policy = cls(
            profiles=dict(raw.get("profiles") or {}),
            agents=dict(raw.get("agents") or {}),
            toolsets={k: list(v) for k, v in (raw.get("toolsets") or {}).items()},
            agent_tools={k: list(v) for k, v in (raw.get("agent_tools") or {}).items()},
            paradigms=_parse_paradigms(raw.get("paradigms") or {}, path),
            providers=dict(raw.get("providers") or {}),
            defaults=dict(raw.get("defaults") or {}),
            reasoning=dict(raw.get("reasoning") or {}),
            reasoning_models=dict(raw.get("reasoning_models") or {}),
            coarse_tool_policy={k: list(v) for k, v in (raw.get("coarse_tool_policy") or {}).items()},
            paused_roles=_paused_roles(raw, path),
        )
        policy.validate()
        return policy

    @classmethod
    def from_catalog(cls, catalog: AgentCatalog) -> "Policy":
        """The workspace's online rules (`catalog`, its last fetched copy offline). Of ~/.galaius/agents.json only what
        belongs to this PC is read (`LOCAL_DEFAULTS`, the coarse tool-policy acceptances, the roles paused here); every
        other key there is listed in `ignored`, never obeyed — owner 2026-11-16 « the rules should be online, not local ! »."""
        policy = cls(catalog=catalog, gateway=ToolGateway.current(online=not catalog.stale), switch=SwitchPolicy.current(online=not catalog.stale))
        try:
            raw = json.loads(policy_path().read_text())
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as error:
            raise PolicyError(f"{policy_path()} is not readable ({error})") from error
        if not isinstance(raw, dict):
            raise PolicyError(f"{policy_path()} must hold an object")
        defaults, coarse = raw.get("defaults") or {}, raw.get("coarse_tool_policy") or {}
        if not isinstance(defaults, dict) or not isinstance(coarse, dict):
            raise PolicyError(f"{policy_path()}: `defaults` and `coarse_tool_policy` must be objects")
        policy.defaults = {key: str(value) for key, value in defaults.items() if key in LOCAL_DEFAULTS}
        policy.coarse_tool_policy = {role: list(programs) for role, programs in coarse.items()}
        policy.paused_roles = _paused_roles(raw, policy_path())
        policy.ignored = tuple(sorted(
            [section for section in raw if section not in ("defaults", "coarse_tool_policy", PAUSED_ROLES)]
            + [f"defaults.{key}" for key in defaults if key not in LOCAL_DEFAULTS]))
        policy.providers = {program: False for program in catalog.snapshot.programs_off}
        # An agent the workspace now points at a tier runs under it on every start, a pinned older revision of it included:
        # instructions are what a pin holds, the model rule is today's (a conversation alive across the change would keep
        # starting its delegates under their former rule).
        tiered = {head.id: head.criteria for head in catalog.snapshot.agents if tier_of(head.criteria) is not None}
        # The workspace's tiers are its profiles: an agent's `@critical` runs under the one rule its catalog carries.
        policy.profiles = {tier.name: tier.criteria for tier in catalog.snapshot.tiers}
        for agent in catalog.launch_agents:
            if agent.role_key is None:
                continue
            if criteria := tiered.get(agent.id, agent.criteria):
                policy.agents[agent.role_key] = criteria
            elif agent.model is not None:
                policy.agents[agent.role_key] = agent.model.id
            policy.reasoning[agent.role_key] = agent.reasoning
            policy.relations[agent.role_key] = agent.relations
            if agent.department:
                policy.departments[agent.role_key] = agent.department
            policy.model_relation[agent.role_key] = agent.relation
            if agent.harness_tools is not None:
                policy.agent_tools[agent.role_key] = list(agent.harness_tools)
            policy.paradigms[agent.role_key] = [
                ParadigmAssignment(paradigm=f"{reference.key.namespace}/{reference.key.slug}", projection=projection)
                for projection, references in (("system_prompt", agent.paradigms), ("skill", agent.skill_paradigms))
                for reference in references
            ]
        policy.validate()
        return policy

    def for_launch(
        self, role: str | None, *, reference: AgentRevisionRef | None = None,
        parent: AgentRevisionRef | None = None, capability: str | None = None,
    ) -> tuple["Policy", str]:
        """Resolve a declared delegation pin (`launch_pin`) before reading any model or instructions."""
        role, _, pinned = self._launch(role, reference, parent, capability)
        return (self if pinned is None else self.from_catalog(pinned)), role

    def launch_pin(
        self, role: str | None, *, reference: AgentRevisionRef | None = None,
        parent: AgentRevisionRef | None = None, capability: str | None = None,
    ) -> tuple[str, AgentRevisionRef | None]:
        """The role and the exact revision a launch starts: the pin its parent's revision (`parent`) declares for the
        `capability` or the role named, else the catalog's own declaration of `capability`, else `reference`; no revision
        (None) when nothing pins it: the role's head. Every naming given names that one start, or it raises. The one
        reading `for_launch` builds a launch's policy from and a start is judged by before anything starts
        (`spawn_line.Spawn.reach`): what is approved is what starts."""
        role, pin, _ = self._launch(role, reference, parent, capability)
        return role, pin

    def _launch(self, role: str | None, reference: AgentRevisionRef | None, parent: AgentRevisionRef | None,
                capability: str | None) -> tuple[str, AgentRevisionRef | None, AgentCatalog | None]:
        """`launch_pin`, with the catalog read at its pin (None: no pin) for `for_launch` to build from."""
        if self.catalog is None:
            if reference is not None or parent is not None or capability is not None:
                raise PolicyError("Exact revision delegation requires a configured server catalog")
            if not role:
                raise PolicyError("Choose a named agent role; anonymous delegation bypasses role criteria")
            return role, None, None
        selected = reference
        matches: list[AgentRevisionRef] = []
        if capability is not None:
            capability = self.catalog.snapshot.delegate_name(capability)     # a role spelled any way: the parent's pin is looked up under the declared name
        if parent is not None:
            parent_agent = self.catalog.at_revision(parent).revision(parent)
            delegates = [value for value in parent_agent.capabilities if value.kind == "delegate"]
            if capability is not None:
                matches = [value.agent for value in delegates if value.name == capability]
            else:
                identity = reference.id if reference is not None else self.catalog.snapshot.role(role).id if role else None
                matches = list({value.agent for value in delegates if value.agent.id == identity})
        if capability is not None and not matches:
            # The parent's own revision declares no capability of that name: only a lead's does
            # (`reports_to`). The catalog's own declaration is the pin then (`delegated`), so a
            # builder can commission its critic and a run this computer holds no record of can
            # still delegate — the parent's pin, when there is one, still wins.
            matches = [self.catalog.snapshot.delegated(capability)]
        if len(matches) > 1:
            raise PolicyError("Parent has multiple revisions for this child; select a delegate capability")
        if matches:
            if reference is not None and reference != matches[0]:
                raise PolicyError("Requested agent revision conflicts with the parent's delegation pin")
            selected = matches[0]
        if selected is not None:
            catalog = self.catalog.at_revision(selected)
            agent = catalog.revision(selected)
            if agent.role_key is None:
                raise PolicyError("Pinned agent revision has no launch role key")
            if role is not None and role != agent.role_key:
                raise PolicyError("Requested role does not match the pinned agent revision")
            return agent.role_key, selected, catalog
        if not role:
            raise PolicyError("Choose a named role or an exact agent revision")
        self.catalog.snapshot.role(role)
        return role, None, None

    def validate(self) -> None:
        """Everything that can be wrong, found now rather than at spawn."""
        touch = self.defaults.get("touch")
        if touch is not None:
            try:
                TouchScope(touch)
            except ValueError as error:
                raise PolicyError(
                    f"default touch intent {touch!r} is unsupported; choose one of "
                    f"{', '.join(scope.value for scope in TouchScope)}"
                ) from error
        if self.defaults.get("model"):
            self.rule(self.defaults["model"], wearer="default")
        efforts = get_args(ReasoningLevel)
        for agent, effort in {"default": self.defaults.get("reasoning", "medium"),
                              **self.reasoning}.items():
            if effort not in efforts:
                raise PolicyError(f"agent {agent!r} has unsupported reasoning {effort!r}")
        for model, effort in self.reasoning_models.items():
            if effort not in efforts:
                raise PolicyError(f"model {model!r} has unsupported reasoning {effort!r}")
        for agent, rule in self.agents.items():
            self.rule(rule, wearer=agent)  # raises on a profile that does not exist
        for name in self.toolsets:
            self.expand_toolset(name)  # raises on a cycle or an unknown reference
        # The projection kind is validated by `_parse_paradigms` at load, ahead of here — content
        # existence is a separate, offline-unavailable check (`agents.paradigms.plan_projections`).

    def default_touch_intent(self) -> str | None:
        """The machine-local touch intent applied when a caller leaves autonomy unspecified."""
        value = self.defaults.get("touch")
        if value is None:
            return None
        return TouchScope(value).value

    @staticmethod
    def _looks_like_profile(rule: str) -> bool:
        """`@name` references a profile — the same sigil a toolset uses to reference another.

        A sigil, not a heuristic: `ghost-profile` and `claude-sonnet-5` are the same SHAPE, so
        guessing would either mistake a typo'd profile for a model id (discovering it at 3am) or
        refuse a legitimate id. One character removes the whole question.
        """
        return rule.startswith("@")

    def relation_for(self, agent: str | None) -> ModelRelation:
        """`agent`'s model-choice weights, as its online record holds them; the default for a role without one."""
        return self.model_relation.get(agent or "", ModelRelation())

    def criterion_for(self, agent: str) -> str | None:
        """What model rule this agent runs under: its profile's criterion, its own inline
        criterion, or a plain model id — whichever the file says. None when unmentioned."""
        if self.catalog is not None:
            self.catalog.role(agent)
        rule = self.agents.get(agent, self.defaults.get("model"))
        return None if rule is None else self.rule(rule, wearer=agent)

    def weights_for(self, agent: str) -> str:
        return "" if self.catalog is None else self.catalog.role(agent).criteria_weights

    def relation(self, agent: str, caller: str | None, *, person: bool = False) -> AgentRelation | None:
        """The relation a call of role `agent` runs under, from a run of role `caller` (None: a run of no role) or the
        `person` (`AgentRelation.answering`); a role the catalog does not set takes every call, a run per task."""
        return AgentRelation.answering(self.relations.get(agent, (AgentRelation(),)), caller, person=person)

    def reasoning_for(self, agent: str, model: str | None = None) -> str:
        """Explicit role effort, independent of the parent session's effort."""
        if model is not None:
            model_keys = [model]
            if "/" in model:
                model_keys.append(model.split("/", 1)[1])
            for key in model_keys:
                if key in self.reasoning_models:
                    return self.reasoning_models[key]
        if self.catalog is not None:
            return self.catalog.role(agent).reasoning
        return self.reasoning.get(agent, self.defaults.get("reasoning", "medium"))

    def effort_for(self, agent: str, model: str | None = None, *, chosen: ReasoningLevel | None = None) -> str:
        """The effort a run of `agent` works at: the one a person set on its conversation (`chosen`,
        `AgentRun.reasoning_set`), else its role's for `model` (`reasoning_for`)."""
        return chosen or self.reasoning_for(agent, model)

    def rule(self, text: str, *, wearer: str | None = None) -> str:
        """`@name` → that profile's criterion; anything else is returned as written.

        A profile is a NAME for a model rule, so it is honoured wherever a model may be named —
        the `agents` map here, `--model @eyes` on the CLI, the panel's picker. An unknown one is
        refused naming the typo and what exists; `wearer` is the agent wearing it, when there is one.
        """
        if not self._looks_like_profile(text):
            return text
        if text[1:] in self.profiles:
            return self.profiles[text[1:]]
        known = ", ".join(sorted(self.profiles)) or "none defined"
        if wearer:
            raise PolicyError(f"agent {wearer!r} wears profile {text!r}, which does not exist (have: {known})")
        raise PolicyError(f"profile {text!r} does not exist (have: {known})")

    def expand_toolset(self, name: str, _seen: tuple[str, ...] = ()) -> list[str]:
        """A toolset's tools, fully prefixed, with `@other-set` references expanded in place."""
        if name in _seen:
            raise PolicyError(f"toolset cycle: {' -> '.join([*_seen, name])}")
        members = self.toolsets.get(name)
        if members is None:
            raise PolicyError(f"toolset {name!r} does not exist")
        out: list[str] = []
        for member in members:
            out.extend(self._expand_member(member, (*_seen, name)))
        return _dedupe(out)

    def _expand_member(self, member: str, seen: tuple[str, ...]) -> list[str]:
        if member.startswith("@"):
            return self.expand_toolset(member[1:], seen)
        # Already addressed in full (another server's tool, or somebody being explicit) — left as
        # written: guessing a prefix for somebody else's server is worse.
        if member.startswith("mcp__") or "__" in member:
            return [member]
        return [f"{TOOL_PREFIX}{member}"]

    def tools_for(self, agent: str) -> list[str] | None:
        """The tools this agent may use: None when the policy does not restrict it, [] when it may use none."""
        if self.catalog is not None:
            return self.gateway.granted(agent, self.catalog.role(agent).harness_tools, TOOL_PREFIX)
        return self._own_tools(agent)

    def _own_tools(self, agent: str, pinned: AgentRevisionRef | None = None) -> list[str] | None:
        """The tools `agent`'s own list names, nothing granted to every role added (`AgentToolList.granted`): its `pinned`
        revision's when the catalog still holds it, else its head's."""
        if self.catalog is not None:
            try:
                listed = self.catalog.revision(pinned).harness_tools if pinned is not None else self.catalog.role(agent).harness_tools
            except CatalogConnectionError:
                listed = self.catalog.role(agent).harness_tools
            return None if listed is None else list(listed)
        members = self.agent_tools.get(agent)
        if not members:
            return None if members is None else []
        out: list[str] = []
        for member in members:
            out.extend(self._expand_member(member, ()))
        return _dedupe(out)

    def spawns_freely(self, agent: str | None, pinned: AgentRevisionRef | None = None) -> bool:
        """Whether a run of `agent` (at its `pinned` revision) may start any agent with `agent_spawn`: a plain run, an
        unrestricted role, or one whose own list names it. Every other role holds `agent_spawn` for its own delegates
        (`own_delegates`) and for community agents and skills (`COMMUNITY_TOOLS`); a role the catalog no longer holds starts
        none but the latter."""
        if agent is None:
            return True
        try:
            own = self._own_tools(agent, pinned)
        except CatalogConnectionError:
            return False
        return own is None or f"{TOOL_PREFIX}{SPAWN_TOOL}" in own

    def own_delegates(self, agent: str | None, pinned: AgentRevisionRef | None = None) -> dict[str, AgentRevisionRef]:
        """The delegate capabilities a run of `agent` declares itself, each name with the revision it pins: those of its
        `pinned` revision (the exact one, as `for_launch` reads its parent's), of its role's head while it runs unpinned.
        None without a catalog; a role or a revision the catalog cannot answer for raises (`CatalogConnectionError`: never
        the head in a pin's place, and never read as « declares none »)."""
        if self.catalog is None or agent is None:
            return {}
        own = self.catalog.at_revision(pinned).revision(pinned) if pinned is not None else self.catalog.role(agent)
        return {capability.name: capability.agent for capability in own.capabilities if capability.kind == "delegate"}

    def at_head(self, role: str, pin: AgentRevisionRef | None) -> bool:
        """Whether a launch of `role` at `pin` (`launch_pin`; None: nothing pins it) starts the role's head: the revision
        whose relations and tool list the catalog holds now."""
        if pin is None or self.catalog is None:
            return pin is None
        try:
            head = self.catalog.snapshot.role(role)
        except CatalogConnectionError:
            return False
        return (head.id, head.revision) == (pin.id, pin.revision)

    def among_delegates(self, own: Mapping[str, AgentRevisionRef], role: str, pin: AgentRevisionRef | None, *,
                        by_name: bool = False) -> bool:
        """Whether a launch of `role` at `pin` (`launch_pin`) starts one of `own` (`own_delegates`): that exact revision,
        the role's head when nothing pins it. `by_name`: it is started by the role's name alone (another PC, which starts
        its own head of it): unpinned, a delegate of that role passes at whatever revision `own` pins it."""
        if pin is not None:
            return pin in own.values()
        if self.catalog is None:
            return False
        try:
            head = self.catalog.snapshot.role(role)
        except CatalogConnectionError:
            return False
        return any(each.id == head.id and (by_name or each.revision == head.revision) for each in own.values())

    def callable_by(self, caller: str | None) -> list[str]:
        """The roles whose own relations hold role `caller` among their callers BY NAME (`AgentRelation.caller`): the roles a
        run of `caller` may start besides its delegates (another lead, a role its charter names). `*` names nobody here: it
        names every caller only on a check (`open_roles`); elsewhere it says how many runs answer whoever may call."""
        if caller is None:
            return []
        return sorted(role for role, relations in self.relations.items() if any(relation.caller == caller for relation in relations))

    def open_roles(self) -> list[str]:
        """The checks any role may ask for: the roles of an open department (`open_departments`) whose own relations hold
        `*` among their callers (`AgentRelation.EVERY`), those paused here aside (`paused_roles`). 2026-12-22: read as
        « anyone » on every role, `*` let any maker start any maker, every maker holding it alone; read as « nobody », no
        maker could ask for the review its charter names."""
        return sorted(role for role, relations in self.relations.items()
                      if self.departments.get(role) in self.open_departments and role not in self.paused_roles
                      and any(relation.caller == AgentRelation.EVERY for relation in relations))

    def open_to_all(self, role: str, pin: AgentRevisionRef | None) -> bool:
        """Whether a launch of `role` at `pin` (`launch_pin`) starts a check any role may ask for (`open_roles`) at its
        head, the revision whose relations and department are read (as `named_caller`: never an earlier one)."""
        return role in self.open_roles() and self.at_head(role, pin)

    def named_caller(self, caller: str | None, role: str, pin: AgentRevisionRef | None) -> bool:
        """Whether a launch of `role` at `pin` (`launch_pin`) starts a role naming `caller` by name (`callable_by`) at its
        head, the revision whose relations are read: never an earlier one, which may have named other callers and held
        other tools, whoever pins it (the asking run names its parent)."""
        return role in self.callable_by(caller) and self.at_head(role, pin)

    def directs(self, role: str) -> bool:
        return self.departments.get(role) == self.direction

    def is_check(self, role: str) -> bool:
        return self.departments.get(role) == self.checks

    def answers(self, role: str, caller: str) -> bool:
        """Whether an agent of role `caller` can start `role` here: a role the catalog holds, not paused on this PC, whose relations take that caller."""
        return role in self.relations and role not in self.paused_roles and self.relation(role, caller) is not None

    def starts(self, caller: str, role: str) -> bool:
        """Whether an agent of role `caller` started now may start `role`, by the company alone: what a start by its name is judged by
        (`spawn_line.Spawn.reach`, then its relation), both at their heads. Its project's team may add some (`HolderAsks`)."""
        if not self.answers(role, caller):
            return False
        try:
            own = self.own_delegates(caller)
        except CatalogConnectionError:
            own = {}
        return (self.among_delegates(own, role, None, by_name=True) or self.open_to_all(role, None) or self.named_caller(caller, role, None)
                or self.spawns_freely(caller))

    def paused(self, role: str | None) -> str | None:
        """Why no agent on this PC starts `role` (`paused_roles`), only the person himself; None when it is not paused."""
        if role is None or role not in self.paused_roles:
            return None
        return (f"{role} is paused on this PC (`{PAUSED_ROLES}` in {policy_path()}): no agent starts it, only the person himself; "
                "go on without it and say in your report what you would have asked of it")

    def provider_active(self, provider: str) -> bool:
        """Whether galaius drives agents through this vendor.

        Unmentioned means ON: a provider whose CLI is installed and whose key is set is one the
        person meant to use, and a policy file nobody wrote must never silently disable anything.
        """
        return bool(self.providers.get(provider, True))

    def accepts_coarse_tool_policy(self, agent: str, provider: str) -> bool:
        """Whether THIS role explicitly accepted running on a provider that can only enforce a
        SANDBOX (not this role's specific allowed/denied tool names) — named once per role, per
        provider, in `coarse_tool_policy`. Unmentioned means NO: the opposite default of
        `provider_active`, because here silence must never widen what a role can reach."""
        return provider in self.coarse_tool_policy.get(agent, [])

    def ignored_notice(self) -> str | None:
        """The line naming what ~/.galaius/agents.json holds that this PC does not obey (`ignored`), the first time that
        list is seen on this PC (kept in `IGNORED_SAID`); None when nothing is ignored or it was said already."""
        if not self.ignored:
            return None
        said = UserPaths.agents() / IGNORED_SAID
        try:
            if json.loads(said.read_text()) == list(self.ignored):
                return None
        except (OSError, ValueError):
            pass
        said.parent.mkdir(parents=True, exist_ok=True)
        said.write_text(json.dumps(list(self.ignored)))
        return (f"{policy_path()}: {', '.join(self.ignored)} not obeyed here: the workspace's rules decide, changed on the web "
                f"({self.catalog.connection.endpoint if self.catalog is not None else 'its agents page'}); remove them from the file.")

    def switch_place(self) -> str:
        """Where a program is switched on or off for this PC: the workspace's switch on the web (`programs_off`), or this
        PC's own file when it is connected to no workspace."""
        if self.catalog is not None:
            return f"for every PC of the workspace, on the web ({self.catalog.connection.endpoint}): a PC's page, Settings"
        return f"in {policy_path()} (`galaius agents providers NAME on`)"

    def off_sentence(self, provider: str) -> str:
        """What every refusal of a switched-off program says: which one, and where to switch it back on."""
        return f"{provider} is switched off; switch it on {self.switch_place()}"

    def set_provider_active(self, provider: str, active: bool, path: Path | None = None) -> None:
        """Flip a provider on or off and write it back, so the CLI and the panel's toggle are
        reading and writing the same one fact. A catalog-connected PC writes nothing: the switch is the workspace's
        (`AgentCatalogSnapshot.programs_off`), changed on the web."""
        if self.catalog is not None:
            raise PolicyError(f"Programs are switched on and off {self.switch_place()}")
        self.providers = self._write("providers", lambda switches: {**switches, provider: bool(active)}, path)

    def _write(self, section: str, change: Callable[[dict[str, Any]], dict[str, Any]], path: Path | None) -> dict[str, Any]:
        """Read-modify-write ONE switch section of the policy file, every other key kept as written; returns the section.
        Under the file's lock, written whole beside it then renamed over it: two clicks at once both land, and a reader (the
        launcher, the shell guard) never sees it half written (tester 5c3d677e: one click lost, an empty file read)."""
        path = Path(path) if path is not None else policy_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with exclusive(os.open(path.with_name(f".{path.name}.lock"), os.O_RDWR | os.O_CREAT, 0o600)):
            try:
                raw = json.loads(path.read_text())
            except FileNotFoundError:
                raw = {}
            except (OSError, ValueError) as err:
                # The file holds profiles and toolsets somebody typed. One missing comma must not let
                # a provider switch flatten it: refuse, name the file, write nothing.
                raise PolicyError(f"{path} is not readable policy ({err}); fix it — nothing was written") from err
            if not isinstance(raw, dict) or not isinstance(raw.setdefault(section, {}), dict):
                raise PolicyError(f"{path} must hold an object with `{section}` an object — nothing was written")
            raw[section] = change(raw[section])
            temporary = path.with_name(f".{path.name}.tmp")
            temporary.write_text(json.dumps(raw, indent=2) + "\n")
            replace_held_open(temporary, path)
        return dict(raw[section])

    def assign_paradigm(
        self, agent: str, paradigm: str, projection: ParadigmProjection, path: Path | None = None,
    ) -> None:
        """Give `agent` a paradigm at one altitude — SAME read-modify-write shape as
        `set_provider_active`, so a choice made anywhere reads back identically everywhere.

        Re-assigning a paradigm already on this agent REPLACES its projection in place rather
        than appending a second, contradictory entry; a new paradigm is appended, order kept —
        assignment order is the order a system prompt's fragments are concatenated in.
        """
        if self.catalog is not None:
            raise PolicyError("Server catalog is configured; edit the agent's paradigms on the server, then sync")
        if projection not in _PROJECTIONS:
            raise PolicyError(
                f"{projection!r} is not a paradigm projection — write one of {_PROJECTIONS}"
            )
        path = Path(path) if path is not None else policy_path()
        try:
            raw = json.loads(path.read_text())
        except FileNotFoundError:
            raw = {}
        except (OSError, ValueError) as err:
            raise PolicyError(f"{path} is not readable policy ({err}); fix it — nothing was written") from err
        if not isinstance(raw, dict):
            raise PolicyError(f"{path} must hold an object — nothing was written")
        entries = raw.setdefault("paradigms", {}).setdefault(agent, [])
        entry = {"paradigm": paradigm, "as": projection}
        for existing in entries:
            if existing.get("paradigm") == paradigm:
                existing["as"] = projection
                break
        else:
            entries.append(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(raw, indent=2) + "\n")
        self.paradigms[agent] = [
            ParadigmAssignment(paradigm=e["paradigm"], projection=e["as"]) for e in entries
        ]



def _parse_paradigms(
    raw: dict[str, list[dict[str, str]]], path: Path,
) -> dict[str, list[ParadigmAssignment]]:
    """Turn the raw `paradigms` object into typed assignments, refusing an unknown projection
    kind HERE — at load — rather than at the spawn that silently gets no instructions at all."""
    out: dict[str, list[ParadigmAssignment]] = {}
    for agent, entries in raw.items():
        assignments = []
        for entry in entries:
            projection = entry.get("as")
            if projection not in _PROJECTIONS:
                raise PolicyError(
                    f"{path}: {agent!r} is assigned paradigm {entry.get('paradigm')!r} "
                    f"as {projection!r} — write one of {_PROJECTIONS}"
                )
            assignments.append(ParadigmAssignment(paradigm=entry["paradigm"], projection=projection))
        out[agent] = assignments
    return out


def _dedupe(names: list[str]) -> list[str]:
    """Order preserved — the file's order is the reader's order, and a set would scramble it."""
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out
