"""Whom the agent heading a conversation gives work to: the directors of its project, each of whom starts its own people. Owner
2026-12-27: « by default galaius calls the backend engineers etc... on its own, whereas we should have the directors for those, for
the project, they're the ones who decide ». Asked where a run starts (`spawn_line.Spawn.reach`): said on a card alone, it held nobody."""

import logging
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from typing import ClassVar, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from galaius.agents.gateway.project_team import ProjectTeam, ProjectTeams
from galaius.agents.policy import Policy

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

    def over(self, role: str) -> Iterator[Member]:
        """Those an agent of `role` stands under, the one nearest the head of the conversation first."""
        by_key = {member.key: member for member in self.members}
        for member in self.members:
            if member.role != role:
                continue
            above: dict[str, Member] = {}
            while (leader := by_key.get(member.under or "")) is not None and leader.key not in above and leader.role != role:
                above[leader.key] = member = leader
            yield from reversed(above.values())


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
        """The conversation's projects, the one named alone when it is among them; none when they cannot be read: the company's chart
        decides then, never « anyone »."""
        if self.run_id is None:
            return ()
        try:
            named = UUID(self.project) if self.project else None
        except ValueError:
            named = None
        try:
            teams = ProjectTeams.read(self.run_id, named).projects
        except ValueError as error:
            logger.info("the team of conversation %s could not be read, the company's chart decides: %s", self.run_id[:8], error)
            return ()
        return tuple(team for team in teams if self.project and team.name.casefold() == self.project.casefold()) or teams

    def refusal(self, role: str) -> str | None:
        """Why `head` may not start `role` itself: a director is over it, who starts it, or it is not in the project's team. None: `role`
        is of the direction, is the asker's own (a hand-off, a helper), or nobody who can be started directs it. Leading people is not
        directing: an engineer with an agent under it is still its director's to start. In several projects, what one allows starts."""
        if self.policy.catalog is None or role == self.head or self.policy.directs(role):
            return None
        refusals = [self._refused(role, team) for team in self.teams or (ProjectTeam(name=""),)]
        return None if None in refusals else refusals[0]

    def _refused(self, role: str, project: ProjectTeam) -> str | None:
        team = Drawing.team(project, self.head)
        leads = team.leads(role) or self.chart.leads(role)
        where = f" on project « {project.one_line(project.name)} »" if project.name else ""
        if (director := self._director(role, team, ordered=not leads)) is not None:
            return (f"{role} is not yours to start{where}: work goes to its director, who starts its own people. Give this task to {self._said(director)} "
                    f"instead (in a terminal: --agent {director.role}), and say there what you expected of {role}")
        if leads or project.team is None or team.holds(role):
            return None
        return f"{role} is {self.NOT_IN_TEAM}{where}, and no director leads it: go on without it, or ask the person to add it to the team"

    def _director(self, role: str, team: Drawing, *, ordered: bool) -> Member | None:
        """The one who starts `role`: whoever is over it nearest the head, in the project's team, else in the chart; else, for a check
        (`ordered`: not one leading people itself), the role that orders checks. Only one the head can start: a refusal naming another would stop the work."""
        above = (member for drawing in (team, self.chart) for member in drawing.over(role))
        orders = (member for member in self.chart.members if ordered and self.policy.is_check(role) and member.role == self.policy.checks_director)
        return next((member for member in (*above, *orders) if self._startable(member)), None)

    def _startable(self, member: Member) -> bool:
        return member.role is not None and self.policy.answers(member.role, self.head)

    @staticmethod
    def _said(member: Member) -> str:
        return f"{ProjectTeam.one_line(member.name)} (agent={member.role})"

    def agent_refusal(self) -> str | None:
        """Why `head` may not start an agent of the community itself: a director starts it, under its own control. None: no director can be."""
        directors = ", ".join(self._said(member) for member in self.chart.members if member.role and self.policy.directs(member.role) and self._startable(member))
        return (f"is an agent of the community, and work goes to the directors: give the task to the one it concerns ({directors}), naming this entry; "
                "a community skill is still yours to start") if directors else None
