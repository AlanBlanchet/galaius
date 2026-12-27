"""The team of the project a conversation is in, as its server names it (`GET /v1/machines/runs/{run}/team`): what a
coordinator's card says of whom to give work to first, and the connectors each has there, by name; and what any other
agent's card says of the agents he placed under it there."""

from typing import ClassVar, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.agents.catalog.connection import CatalogConnection


class TeamAgent(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    #: What it is started by here; None: it has none, so no run can be started as it on a PC.
    role_key: str | None = None
    #: The person's connectors it was given on that project.
    connectors: tuple[str, ...] = ()
    #: The agents working under it: it starts them itself.
    leads: tuple[str, ...] = ()
    #: The agent it stands under in this project's team, by name; None: straight under the main agent, or a server that says none.
    under: str | None = None

    def said(self) -> str:
        role = f"role: {self.role_key}" if self.role_key else "no role: it cannot be started on a PC"
        lists = (f"; {verb} {', '.join(map(ProjectTeam.one_line, names))}" for verb, names in (("has", self.connectors), ("leads", self.leads)) if names)
        return f"{ProjectTeam.one_line(self.name)} ({role}{''.join(lists)})"


class ProjectTeam(BaseModel):
    """One project of the conversation: the team put on it (None: none), and every agent there, the team's and those added."""

    model_config = ConfigDict(frozen=True)

    #: How much of a name one card shows: people write them.
    NAME_MAX: ClassVar[int] = 80
    #: Whom the agent heading the conversation starts there (`direction.Direction`, which refuses the others).
    TO_DIRECTORS: ClassVar[str] = "Give the work to its directors, drawn here or not: each starts its own people, and starting one of those yourself is refused, naming its director"

    name: str
    team: str | None = None
    agents: tuple[TeamAgent, ...] = ()

    @classmethod
    def one_line(cls, name: str) -> str:
        return " ".join(name.split())[:cls.NAME_MAX]

    def said(self) -> str:
        """Its line; "" for a project with no team and no agent of its own."""
        if self.team is None and not self.agents:
            return ""
        people = ", ".join(agent.said() for agent in self.agents) or "no agent in it"
        team = f"its team « {self.one_line(self.team)} »" if self.team is not None else "no team, but agents of its own"
        return f"Project « {self.one_line(self.name)} » has {team}: {people}. {self.TO_DIRECTORS}."

    def said_to(self, role: str) -> str:
        """Its line for the agent of role `role`: those standing under it in this team; "" when nobody does."""
        own = {agent.name for agent in self.agents if agent.role_key == role}
        people = ", ".join(agent.said() for agent in self.agents if agent.under in own)
        return f"On project « {self.one_line(self.name)} » you lead: {people}. Give them the work first." if people else ""


class ProjectTeams(BaseModel):
    model_config = ConfigDict(frozen=True)

    projects: tuple[ProjectTeam, ...] = ()

    @classmethod
    def read(cls, run_id: str, project: UUID | None = None) -> Self:
        """Those of run `run_id`, read now on this PC's token. `project`: the one its start named, for a run the server cannot know
        yet (its brief is written before the start is answered). Empty on a PC linked to no server, or one without teams.
        ValueError says why it was not read."""
        connection = CatalogConnection.linked()
        if connection is None:
            return cls()
        try:
            with connection.connect() as client:
                response = client.get(f"/v1/machines/runs/{run_id}/team", params={} if project is None else {"project": str(project)})
        except httpx.HTTPError as error:
            raise ValueError(f"the server cannot be reached ({type(error).__name__})") from error
        if response.status_code == 404:
            if cls._code(response) == "not_found":
                raise ValueError("the server does not know this conversation yet")
            return cls()
        if response.status_code != 200:
            raise ValueError(f"the server refused (HTTP {response.status_code})")
        try:
            return cls.model_validate_json(response.content)
        except ValidationError as error:
            raise ValueError("the server's answer is not one this galaius reads") from error

    @staticmethod
    def _code(response: httpx.Response) -> object:
        try:
            answer = response.json()
        except ValueError:
            return None
        return answer.get("code") if isinstance(answer, dict) else None

    def said(self, role: str | None = None) -> str:
        """What a card says of them: whole to a coordinator (`role` None), to any other role whom it leads there."""
        return "\n".join(line for project in self.projects if (line := project.said() if role is None else project.said_to(role)))
