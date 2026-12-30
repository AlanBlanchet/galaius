"""The rules about runs at work and the places they take that both programs of this computer apply: this CLI, and the
native programs of `rust/front` (which build the same file in). One file, `data/place_rules.json`; the lean waiter
(`galaius.agents.spawn_wait`, standard library alone) reads its `line` part itself."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict


class LineRules(BaseModel):
    """The line runs wait in (`galaius.agents.spawn_line`): its shared states and how often each waiter looks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The shared registry states: the line itself, the head's publication, when the memory hold began.
    state: str
    ready_state: str
    memory_state: str
    #: A PC whose free memory is this many times the share its turns start again at is short of none, whatever its tasks wait for.
    roomy_shares: float
    #: How often a waiter (lean, native or full) looks whether its turn came.
    poll_seconds: float
    #: A publication older than this names nobody: its head is gone.
    ready_ttl_seconds: float
    #: How long an unchanged publication stands before its head writes it again.
    ready_refresh_seconds: float
    #: With no head publishing for this long, every waiter looks.
    stale_seconds: float
    #: A run held by a cause naming no reopening, or past one it names, is looked at this often.
    hold_recheck_seconds: float
    #: A run held by the switch rule alone (a lower reading may end it before any reset), this often.
    switch_recheck_seconds: float
    #: What a full waiter exits with when it hands its run's place back to the waiter that started it.
    yielded_exit: int
    #: The native waiter's program, beside the runtime's interpreter.
    native_program: str
    #: A native waiter whose own gates say « not yet » still has a full waiter look this often.
    native_recheck_seconds: float
    #: The longest pause of a native waiter between two looks the full waiter refused in a row.
    native_backoff_max_seconds: float


class HubRules(BaseModel):
    """This computer's dispatcher: the native one (`rust/front`, `hub serve`), or `galaius.agents.agent_queue`'s own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The shared registry state naming the dispatcher and the runs handed to it (`agent_queue.Hubs`).
    state: str
    #: How often the native one looks for a turn that ended or a run handed to it.
    poll_seconds: float
    #: How often a run at work is looked at, where the dispatcher only waits for its turn to end.
    working_seconds: float
    #: How long it waits with no run left before it ends.
    idle_seconds: float
    #: How many deciders (`galaius.agents.turns.deciding`) the native one keeps at once, how long one with nothing asked
    #: stays, and how long an ask waits for another once the one it was asked of went away (longer each time).
    deciders_max: int
    decider_idle_seconds: float
    decider_retry_seconds: float


class PlaceRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The statuses a record keeps while its process is expected to run.
    at_work: tuple[str, ...]
    #: The statuses a record ends in.
    terminal_statuses: tuple[str, ...]
    #: The word older records used for `interrupted`.
    formerly_interrupted: str
    #: How a vendor CLI names one of galaius's own tools: this, then the tool's name (`policy.TOOL_PREFIX`).
    tool_prefix: str
    #: The tools a run may be served and still take no place on this PC (none starts a process or a browser): the vendor
    #: CLIs' own by name; galaius's by name after `tool_prefix`; its connector tools by the start of that name.
    light_tools: tuple[str, ...]
    light_own_tools: tuple[str, ...]
    light_own_prefixes: tuple[str, ...]
    #: Roles that never wait for a place (`Config.agent_runs_unqueued_roles`' default).
    unqueued_roles: tuple[str, ...]
    #: Roles that give work out and read what comes back: their runs take no place, whatever their tools (`spawn_line.takes_place`); the memory
    #: holds them as it holds every run. One waiting behind builders keeps every maker it would start from being asked at all.
    direction_roles: tuple[str, ...]
    #: `Config.agent_waiting_gap_seconds`' default.
    waiting_gap_seconds: float
    #: How often `agents wait` looks, and how long it waits unless told.
    wait_interval_seconds: float
    wait_default_timeout: float
    #: The shared registry state naming the runs set aside (`SpawnLine.aside`).
    aside_state: str
    #: How long after stepping aside a run's agent may still write (the call it waits in, flushed) and stay aside.
    aside_grace_seconds: float
    #: `Config.agent_waiting_flag_minutes`' default: past it the run list names the runs waited on, at most `waited_named_max` of them.
    waiting_flag_minutes: float
    waited_named_max: int
    #: What the run list says of a run whose place is free: naming no run it waits on, waiting on its agents, only sleeping.
    its_agents: str
    aside_said: str
    resting_said: str
    #: A run whose agent wrote nothing this long while its tool shells (`rest_shells`) only run `rest_program` gives its
    #: place back.
    rest_seconds: float
    rest_shells: tuple[str, ...]
    rest_program: str
    line: LineRules
    hub: HubRules
    #: Who sends a message for galaius itself: its id, and how a reader names it (`registry.SYSTEM_SENDERS`).
    system_senders: dict[str, str]
    #: The variable the front hands the wait it turns into what it must know in (`handback.FrontWait`).
    front_wait_variable: str
    #: The settings the front knows at their defaults only: a PC setting one has its waits served here.
    settings_read_at_default: tuple[str, ...]


PLACE_RULES = PlaceRules.model_validate_json((Path(__file__).parents[1] / "data" / "place_rules.json").read_bytes())
