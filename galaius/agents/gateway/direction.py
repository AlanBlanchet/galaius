"""Whom the agent heading a conversation gives work to: the directors of its project, each of whom starts its own people. Owner
2026-12-27: « by default galaius calls the backend engineers etc... on its own, whereas we should have the directors for those, for
the project, they're the ones who decide ». Asked where a run starts (`spawn_line.Spawn.reach`): said on a card alone, it held nobody."""

import logging
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar, Self
from uuid import UUID

from galaius_core import AgentRevision
from pydantic import BaseModel, ConfigDict

from galaius.agents.gateway.project_team import ProjectTeam, ProjectTeams
from galaius.agents.policy import Policy
from galaius.lazy import deferred

#: Read only by a start naming a project by its id.
peers = deferred("galaius.machine.peer.client")
logger = logging.getLogger(__name__)


class Member(BaseModel):
    """An agent as a drawing places it: `key` names it there, `under` the one it stands under (None: straight under the main agent)."""

    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    role: str | None = None
    under: str | None = None


class Drawing(BaseModel):
    """Who stands under whom, below the agent heading the conversation: the company's chart, or one project's team."""

    model_config = ConfigDict(frozen=True)

    members: tuple[Member, ...] = ()

    @classmethod
    def below(cls, head: str, members: Iterable[Member]) -> Self:
        """`members` without `head`, the role heading the conversation: whoever stands under it stands under nobody here."""
        return cls(members=tuple(member for member in members if member.role != head))

    @classmethod
    def chart(cls, policy: Policy, head: str) -> Self:
        """The company's: each agent under the one it reports to."""
        agents = policy.catalog.snapshot.agents if policy.catalog is not None else ()
        return cls.below(head, (Member(key=str(agent.id), name=agent.name, role=agent.role_key, under=str(agent.reports_to) if agent.reports_to else None) for agent in agents))

    @classmethod
    def team(cls, project: ProjectTeam, head: str) -> Self:
        """A project's: each agent under the one it names, else under the one saying it leads it."""
        led = {name: leader.name for leader in project.agents for name in leader.leads}
        return cls.below(head, (Member(key=agent.name, name=agent.name, role=agent.role_key, under=agent.under or led.get(agent.name)) for agent in project.agents))

    def holds(self, role: str) -> bool:
        return any(member.role == role for member in self.members)

    def leads(self, role: str) -> bool:
        """Whether someone stands under an agent of `role`."""
        return bool({member.key for member in self.members if member.role == role} & {member.under for member in self.members})

    def over(self, role: str) -> Iterator[tuple[Member, ...]]:
        """For each agent of `role`, those it stands under, the one nearest the head of the conversation first."""
        by_key = {member.key: member for member in self.members}
        for member in self.members:
            if member.role != role:
                continue
            above: dict[str, Member] = {}
            while (leader := by_key.get(member.under or "")) is not None and leader.key not in above and leader.role != role:
                above[leader.key] = member = leader
            yield tuple(reversed(above.values()))


def subjects(policy: Policy, head: str, teams: Sequence[ProjectTeam], but: Iterable[str] = ()) -> str:
    """What each director role `head` can start answers for, one line each: those drawn in `teams`, else every one of the company; `but` left out.
    In its own words, the first sentence of its description (its « Use when »): read there, so a director added or rewritten is right here too."""
    chart, drawn = Drawing.chart(policy, head), {agent.role_key for project in teams for agent in project.agents}
    found = {agent.role_key: _subject(agent) for agent in (policy.catalog.snapshot.agents if policy.catalog is not None else ())
             if agent.role_key and agent.role_key != head and (policy.directs(agent.role_key) or chart.leads(agent.role_key)) and policy.answers(agent.role_key, head)}
    here = {role: said for role, said in found.items() if role in drawn} or found
    return "\n".join(f"- {role}: {said}" for role, said in here.items() if role not in set(but))


#: The longest line `subjects` gives one director.
SUBJECT_MAX = 240


def _subject(agent: AgentRevision) -> str:
    said = re.sub(r"^use when\b[\s:]*", "", " ".join((agent.description or agent.summary or agent.name).split()), flags=re.I)
    return re.split(r"(?<=\w[\w)»])\.\s", said, maxsplit=1)[0].rstrip(".")[:SUBJECT_MAX]


@dataclass(frozen=True)
class Direction:
    """The directors a start asked by role `head`, heading a conversation, goes through. `run_id`: that conversation's top run, whose
    projects the server names (None: a conversation it does not hold); `project`: the one the start names, by name or id."""

    NOT_IN_TEAM: ClassVar[str] = "not in this project's team"

    policy: Policy
    head: str
    run_id: str | None = None
    project: str | None = None

    @cached_property
    def chart(self) -> Drawing:
        return Drawing.chart(self.policy, self.head)

    @cached_property
    def teams(self) -> tuple[ProjectTeam, ...]:
        """The conversation's projects, of which the one the start names alone; none when it names another project, whose team no
        conversation of it says here, or when they cannot be read: the company's chart decides then, never « anyone »."""
        if self.run_id is None:
            return ()
        try:
            teams = ProjectTeams.read(self.run_id).projects
        except ValueError as error:
            logger.info("the team of conversation %s could not be read, the company's chart decides: %s", self.run_id[:8], error)
            return ()
        if not self.project:
            return teams
        named = self._project_name(self.project)
        return tuple(team for team in teams if named is not None and team.name.casefold() == named.casefold())

    @staticmethod
    def _project_name(project: str) -> str | None:
        """The name of the project a start names by name or id (`peer.words.project_of`); None: an id that cannot be read, or nobody's here."""
        try:
            UUID(project)
        except ValueError:
            return project
        try:
            return next((each.name for each in peers.PeerClient().projects().projects if str(each.id) == project.casefold()), None)
        except (peers.PeerError, peers.PeerUnavailable) as error:
            logger.info("the name of project %s could not be read, the company's chart decides: %s", project[:8], error)
            return None

    @cached_property
    def drawn(self) -> tuple[tuple[ProjectTeam, Drawing], ...]:
        return tuple((project, Drawing.team(project, self.head)) for project in self.teams or (ProjectTeam(name=""),))

    def refusal(self, role: str) -> str | None:
        """Why `head` may not start `role` itself: a director is over it, who starts it, or it is not in the project's team. None: `role`
        is of the direction, is the asker's own (a hand-off, a helper), or no director `head` can start is able to have it started: work is
        never left with nobody. Leading people is not directing: an engineer with an agent under it is still its director's to start.
        In several projects, what one allows starts. A role paused here stays refused, whoever is over it."""
        if self.policy.catalog is None:
            return None
        if (paused := self.policy.paused(role)) is not None:
            return paused
        if role == self.head or self.policy.directs(role) or role in self._startable:
            return None
        refusals = [self._refused(role, project, team) for project, team in self.drawn]
        return None if None in refusals else refusals[0]

    def _refused(self, role: str, project: ProjectTeam, team: Drawing) -> str | None:
        where = f" on project « {project.one_line(project.name)} »" if project.name else ""
        if (director := next((member for member in self._directors(role, team) if member.role in self._startable), None)) is not None:
            return (f"{role} is not yours to start{where}: work goes to its director, who starts its own people. Give this task to {self._said(director)} "
                    f"instead (in a terminal: --agent {director.role}), and say there what you expected of {role}. If that director, already at work, "
                    f"refuses it, its turn began before {role} was its own: start {director.role} again once that turn ends")
        if not self._outside(role, project, team):
            return None
        return f"{role} is {self.NOT_IN_TEAM}{where}, and no director can start it for you: go on without it, or ask the person to add it to the team"

    def _outside(self, role: str, project: ProjectTeam, team: Drawing) -> bool:
        """Whether `role` is nobody's in a project that has a team: neither in it nor leading anyone."""
        return project.team is not None and not team.holds(role) and not self._leads(role, team)

    def _leads(self, role: str, team: Drawing) -> bool:
        return team.leads(role) or self.chart.leads(role)

    def _directors(self, role: str, team: Drawing) -> tuple[Member, ...]:
        """Those able to have `role` started, whom `head` may call: whoever is over it, the one nearest `head` first, in the project's team,
        else in the chart; else, for a check that leads nobody, the role that orders checks. One is able when it starts `role` itself, or
        a leader between them who is."""
        found: list[Member] = []
        for path in (*team.over(role), *self.chart.over(role)):
            able = [role]
            for member in reversed(path):
                if member.role is not None and any(self._starts(member.role, below, team) for below in able):
                    able.append(member.role)
            found += [member for member in path if member.role in able]
        if self.policy.is_check(role) and not self._leads(role, team):
            found += [member for member in self.chart.members if member.role == self.policy.checks_director and self._starts(member.role, role, team)]
        return tuple(member for member in found if member.role is not None and self.policy.answers(member.role, self.head))

    def _starts(self, leader: str, role: str, team: Drawing) -> bool:
        """Whether a run of `leader` may start `role`: by the company (`Policy.starts`), or as the one right under it in this project's
        team, whom its server names to it (`HolderAsks`)."""
        led = {member.key for member in team.members if member.role == leader}
        return self.policy.starts(leader, role) or (role not in self.policy.paused_roles and any(member.role == role and member.under in led for member in team.members))

    @cached_property
    def _startable(self) -> frozenset[str]:
        """The roles `head` starts itself, so the only ones a refusal names. Settled outward from the directors: a role is its director's
        once one of its own is known to be `head`'s, and `head`'s once none of them is. Whoever is left stands in a circle (the team drawing
        one over the other, the chart the reverse) that no outside answer settles: `head`'s, else each would be refused naming the other."""
        roles = {member.role for drawing in (self.chart, *(team for _, team in self.drawn)) for member in drawing.members if member.role is not None}
        mine = {role for role in roles if self.policy.directs(role)}
        theirs: set[str] = set()
        ways = {role: [({member.role for member in self._directors(role, team)}, self._outside(role, project, team)) for project, team in self.drawn]
                for role in roles - mine}
        while True:
            freed = {role for role, each in ways.items() if any(directors <= theirs and not outside for directors, outside in each)}
            held = {role for role, each in ways.items() if all(directors & mine or (outside and directors <= theirs) for directors, outside in each)}
            if freed <= mine and held <= theirs:
                return frozenset(roles - theirs)
            mine, theirs = mine | freed, theirs | held

    @staticmethod
    def _said(member: Member) -> str:
        return f"{ProjectTeam.one_line(member.name)} (agent={member.role})"

    def agent_refusal(self) -> str | None:
        """Why `head` may not start an agent of the community itself: a director starts it, under its own control. None: no director can be."""
        directors = ", ".join(self._said(member) for member in self.chart.members
                              if member.role and self.policy.directs(member.role) and self.policy.answers(member.role, self.head))
        return (f"is an agent of the community, and work goes to the directors: give the task to the one it concerns ({directors}), naming this entry; "
                "a community skill is still yours to start") if directors else None
