"""Adapters for the agent CLIs galaius can supervise.

**The legal boundary lives here.** galaius builds an argv, spawns the vendor's own binary, and
reads its stdout. It never reads, stores, forwards or proxies a credential — the CLI
authenticates itself with the user's own login, on the user's own machine. Anthropic's terms
forbid third parties *routing requests through* Free/Pro/Max credentials, and an enforcement wave
in early 2026 hit tools that did; running the documented headless mode (`claude -p`, which
Anthropic markets for scripts and CI) is a different act entirely. Never add a "sign in with
Claude" flow, never read a credentials file, never expose an endpoint backed by a subscription.

Cross-provider work needs no bespoke protocol: every one of these CLIs is an MCP *client*, and
galaius is an MCP *server*. Handing a spawned agent galaius's own server config (``mcp_config``)
is what lets a Claude agent spawn a Codex agent — they meet on MCP, which is vendor-neutral.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from abc import ABC, abstractmethod
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Callable, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import TYPE_CHECKING, Annotated, ClassVar, Literal, Protocol, get_args
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, model_validator

from galaius.account.caller import Caller
from galaius_core import AGENT_PROGRAMS, KEY_HARNESS, AgentMedia, AgentProgram, ContextGauge, HeldLoginForm, LoginIdentity, Provider, TokenCounts, UsageWindow, UsageWindowName

from galaius import installed_version
from galaius.agents.catalog.entries import AgentCatalog
from galaius.agents.transport.codex_items import ItemStep, kept_item
from galaius.agents.transport.events import HARNESS_INPUT, MODEL_ITEM, AgentEvent, CompactionTrigger, RunCut, UsageLedger, instant, stream_lines
from galaius.usage_dialects import UsageDialect
from galaius.agents.limits import held, login_accounts
from galaius.agents.limits.quota import OVERLOADED as _OVERLOADED, POOLS, REFUSAL, ModelPool
from galaius.agents.catalog.profiles import overlay_for
from galaius.agents.catalog.vocabulary import CLAUDE_VOCABULARY, CODEX_VOCABULARY, VIBE_VOCABULARY, ApprovalIntent, HarnessVocabulary, TouchScope, ThinkingLevel
from galaius.brief_hook import NOTE as BRIEF_NOTE
from galaius.close_hook import TIMEOUT as CLOSE_TIMEOUT, WAITS_CHECK, WAITS_SECONDS
from galaius.isolation.fence import BROWSERS, COMPAT_KEY, EGL_VENDOR, RELAY, FencedCli, RELAY_PORT, Confinement, RelayedServer, SignIn, confinement_refusal, userns_refusal
from galaius.hooks import folder_guard, guard_argv
from galaius.inbox_hook import NOTE as INBOX_NOTE
from galaius.host.processes import ask_process, run_isolated_process, shell_entries
from galaius.host.windowless import console_python
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius.host.uploads import without_relay
from galaius.mcp.announcement import GatewayServed

if TYPE_CHECKING:  # the model registry stays out of every CLI start
    from galaius.models.registry import Model

#: Set (to anything) in the environment of an agent working in a folder whose own agent settings
#: must not load - a workspace cloned from the web: its hooks and permission rules are code and
#: policy its owner never read. Children inherit it, so a subagent there obeys it too.
PROJECT_SETTINGS_OFF = "GALAIUS_PROJECT_SETTINGS_OFF"
#: The folders put on this PC from the web (clones, copies), joined by `os.pathsep`: code its owner never read,
#: where galaius runs no git of its own (`run_folder.restore`). Set by the PC runner for every child it starts.
UNTRUSTED_FOLDERS = "GALAIUS_UNTRUSTED_FOLDERS"

#: The most text one command-line argument carries: Linux refuses an argument past 131,072 bytes (E2BIG; macOS's whole
#: line is far larger), Windows a whole command line past 32,767 characters — room left for the CLI's own options. A
#: turn's text past it goes on the child's stdin (`AgentProvider.on_stdin`, `task_message`).
ARGV_TEXT_BYTES = 16_000 if sys.platform == "win32" else 100_000

#: The most a role's definition carries as one command-line argument; past it the CLI reads it from a file
#: (`ClaudeCodeProvider.agents_argument`). Nothing on Windows: its whole line is shared by the turn's text
#: (`ARGV_TEXT_BYTES`) and every option, and one definition alone passes it (2026-11-09: role `main`'s, 49,750
#: characters, refused every start on a Windows PC with « Nom de fichier ou extension trop long », WinError 206).
DEFINITION_ARGV_BYTES = 0 if sys.platform == "win32" else ARGV_TEXT_BYTES


def fits_argv(text: str) -> bool:
    """Whether `text` can be one command-line argument here (`ARGV_TEXT_BYTES`; Windows counts UTF-16 units, a byte
    count bounds them)."""
    return len(text.encode()) <= ARGV_TEXT_BYTES


#: A transcript is read by a human, and a 50k-char tool result is not read — it is scrolled past,
#: while bloating every refresh that parses the file. Keep the head, say what was cut.
_CLIP = 2000
#: The end of a clipped text kept when it is what the text concludes with: a tool's output (its error, its last lines), a Stop-hook verdict.
_CLIP_TAIL = _CLIP // 2
def _safe_process_detail(value: str) -> str:
    """One redacted diagnostic line; child output must never become a credential log."""
    value = re.sub(
        r"(?i)(api[_-]?key|auth[_-]?token|authorization|bearer)\s*[:=]\s*\S+",
        r"\1=[redacted]",
        value,
    )
    value = re.sub(
        r"(?:[A-Za-z]:)?[/\\][^\s:]*media-jobs[/\\]job-[^\s:/\\]+(?:[/\\][^\s:]*)?",
        "[media-stage]",
        value,
    )
    return _clip(value.replace("\x00", ""), 500)


def _powershell_quoted(text: str) -> str:
    """`text` as one PowerShell literal."""
    return "'" + text.replace("'", "''") + "'"


def _clip(text: str, limit: int = _CLIP, tail: int = 0) -> str:
    """At most `limit` characters kept: the opening, and the last `tail` of them when the end is
    what the text concludes with (a Stop-hook block closes on its verdict)."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit - tail
    return f"{text[:head]}… (+{len(text) - limit} chars) …{text[len(text) - tail:]}" if tail else f"{text[:limit]}… (+{len(text) - limit} chars)"


#: What `_clip` writes where it left characters out.
_CLIP_MARK = re.compile(r"… \(\+\d+ chars\)")


def clipped(text: str) -> bool:
    """Whether `text` is a short form `_clip` cut."""
    return bool(_CLIP_MARK.search(text))


def said_text(content: object) -> str:
    """What a tool answered, as text: its words, or its blocks' (each text on its own line, an image named, a block that
    holds neither left out: a tool search answers references alone, which read as nothing, never as blank lines)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = (block if isinstance(block, str) else None if not isinstance(block, dict) else str(block.get("text") or "") if block.get("type") == "text"
                 else "[image]" if block.get("type") == "image" else None for block in content)
        return "\n".join(part for part in parts if part is not None)
    return "" if content is None else json.dumps(content, ensure_ascii=False)


def summarise_input(value) -> str:
    """The tool's arguments as one readable line. A dict is rendered key=value with its most
    telling field first — the command, the path, the pattern — because that is what identifies
    the call at a glance."""
    if value is None:
        return ""
    if not isinstance(value, dict):
        return _clip(str(value), 300)
    lead = ("command", "file_path", "path", "pattern", "url", "query", "prompt")
    keys = [k for k in lead if k in value] + [k for k in value if k not in lead]
    line = " ".join(f"{k}={value[k]!r}" for k in keys[:4])
    # The sentence its agent wrote for the call is what a person reads of it: a long command never cuts it off.
    if len(line) > 300 and value.get("description"):
        line = " ".join(f"{k}={value[k]!r}" for k in ["description", *(k for k in keys if k != "description")][:4])
    return _clip(line, 300)


@dataclass(frozen=True)
class PermissionMode:
    """One answer to "how much may this agent do on its own?".

    Supervising a team is largely this decision, made per member: the researcher may read, the
    one refactoring may write, the one you have not watched yet plans and touches nothing. It is
    a per-run choice rather than a global setting because a team is heterogeneous by design.
    """

    id: str
    label: str
    detail: str
    #: True for a mode that acts without asking. Offered — refusing to expose it only pushes
    #: people to a terminal where the choice is invisible to the panel — but never rendered as an
    #: unremarkable option beside the others.
    unrestricted: bool = False
    #: Provider spelling for this shared intent. Never compare this value across providers.
    provider_mode: str | None = None
    #: Provider-independent axes. Native modes may combine these axes; adapters must preserve
    #: the caller's intent or safely narrow it, never infer it from a vendor spelling.
    touch: TouchScope | None = None
    approval: ApprovalIntent | None = None


@dataclass(frozen=True)
class _MediaResult:
    text: str
    usage: TokenCounts
    reported_cost_usd: float | None


@dataclass
class _MediaProcessFailure(Exception):
    message: str
    events: tuple[AgentEvent, ...] = ()
    exit_code: int | None = None
    stderr_bytes: int | None = None
    stderr_sha256: str | None = None
    timeout_phase: str | None = None
    elapsed_seconds: float | None = None

    def __str__(self) -> str:
        return self.message


class _MediaProcessTimeout(_MediaProcessFailure, TimeoutError):
    pass


def _failure_event_facts(events: list[AgentEvent]) -> tuple[AgentEvent, ...]:
    """Retain accounting/session facts without retaining provider text or tool payloads."""
    return tuple(
        AgentEvent(
            kind="other",
            session_id=event.session_id,
            cost_usd=event.cost_usd,
            usage=event.usage,
        )
        for event in events
        if event.session_id is not None or event.cost_usd is not None or event.usage.reported
    )


class UnsupportedToolPolicy(ValueError):
    """The adapter cannot expose the requested role tool set without weakening it."""


def no_tools(allowed_tools: list[str] | None) -> bool:
    """A role restricted to no tool at all (`AgentRevision.harness_tools` ()), as opposed to an unrestricted one (None)."""
    return allowed_tools == []


DeniedTool = Annotated[str, StringConstraints(
    pattern=r"^(?:[A-Z][A-Za-z0-9]*|mcp__[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+)$",
    max_length=256,
)]
_DENIED_TOOLS = TypeAdapter(tuple[DeniedTool, ...])


def validate_denied_tools(tools: tuple[str, ...]) -> None:
    try:
        _DENIED_TOOLS.validate_python(tools)
    except ValueError as exc:
        raise ValueError("Denied tool must be an exact built-in or qualified MCP tool name") from exc


class ProgramInstaller(BaseModel):
    """A vendor's own install script for one kind of system (`AgentProvider.installers`), run for
    this computer's user only, never as an administrator: fetched over https from `url`, through the
    hosts in `hosts` alone, handed to `shell` with `environment` added; the program then lands in one
    of `bin_dirs` (`~` and `%VARIABLE%` expanded), which the installer does not always put on PATH."""

    model_config = ConfigDict(frozen=True)

    url: str
    hosts: frozenset[str]
    shell: tuple[str, ...]
    bin_dirs: tuple[str, ...]
    environment: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def from_its_vendor(self) -> "ProgramInstaller":
        parts = urlsplit(self.url)
        if parts.scheme != "https" or parts.hostname not in self.hosts:
            raise ValueError(f"an installer is an https address on its vendor's hosts, not {self.url}")
        return self

    def found_dirs(self) -> tuple[str, ...]:
        expanded = (os.path.expandvars(os.path.expanduser(entry)) for entry in self.bin_dirs)
        return tuple(entry for entry in expanded if "%" not in entry and "$" not in entry)


#: How PowerShell runs a downloaded script once, whatever the user's script policy (no profile, no prompt).
POWERSHELL_FILE = ("powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File")
#: Where each vendor serves its installers (each redirects to its download host).
ANTHROPIC_INSTALL_HOSTS = frozenset({"claude.ai", "downloads.claude.ai"})
OPENAI_INSTALL_HOSTS = frozenset({"chatgpt.com", "releases.openai.com"})


class LoginStatus(LoginIdentity):
    """What a CLI's own status commands say of one login, asked now (`AgentProvider.login_status`): as whom
    (`signed_in_as`) and which login (a digest of `login_identity`), once signed in."""

    #: Signed in; None: its status check could not complete.
    signed_in: bool | None
    #: Signed out because the login saved here expired and could not be refreshed (`expiry_command`).
    expired: bool = False


#: A pay-per-use model API key by its variable's name, `<PROVIDER>_API_KEY` (`OPENAI_API_KEY`,
#: `GEMINI_API_KEY`: the naming `UserConfig` and `list_providers` read keys by; a tool's own token
#: under another name stays): an agent never holds one but its own CLI's login key
#: (`AgentProvider.child_environment`) — a model or image call it needs goes through the Galaius
#: platform, with the company's connection, charged and counted (owner 2026-10-14: « credits are being
#: spent … by using gpt image 2 … But they are not referenced »).
MODEL_API_KEY = re.compile(r"[A-Za-z0-9_]+_API_KEY")


class LoginConfirmation(BaseModel):
    """A login `AgentProvider.authenticated` confirmed, shared by every process of this computer (`LOGIN_REUSE_SECONDS`):
    when, which login, and how the CLI's own files stood then (name, size, change time; never their content). Any of
    them rewritten since (a sign-in, a sign-out, a token renewed) and the next start asks the CLI again."""

    model_config = ConfigDict(frozen=True)

    at: float
    login: str
    files: tuple[tuple[str, int, int], ...]


class AgentProvider(ABC):
    """How to launch one vendor's agent CLI and read what it emits."""

    #: This CLI as the server and the app know it (`AGENT_PROGRAMS`); its `name` is the program's. None: a CLI only this
    #: PC knows (a test double naming itself).
    program: ClassVar[AgentProgram | None] = None
    name: ClassVar[str]
    #: Its state, keys and model hosts inside a fence (`FencedCli`, registered under `name`); None: a CLI never fenced.
    fenced: ClassVar[FencedCli | None] = None
    #: Written into a new login folder of it (`Subscription.create`): Codex keeps its login in a file there, never in the
    #: system keyring, which a second login would share.
    first_files: ClassVar[Mapping[str, str]] = {}
    binary: ClassVar[str]
    #: Can a finished/running session be CONTINUED with a new message? This is what makes
    #: agent-to-agent messaging possible without inventing a mailbox: the recipient keeps its
    #: own context instead of being handed a cold summary of it.
    can_resume: ClassVar[bool] = False
    #: Does it serve a role exactly the tools its list names (`role_arguments`), nothing a coarser sandbox lets through?
    #: Only then is that list a fact about the run (`AgentRun.served_tools`), which the line trusts (`spawn_line.takes_place`).
    exact_tools: ClassVar[bool] = False
    #: Whether `rebuild_session` writes its session again from its stream: a copy of one of its conversations travels
    #: without the session's files when they are gone (`PcFeature.RUN_HOLD`).
    rebuilds_sessions: ClassVar[bool] = False
    can_queue: ClassVar[bool] = False
    #: False when the flags below were written from documentation but never exercised against a
    #: real binary — the adapter says so instead of pretending to be tested.
    verified: ClassVar[bool] = True
    caveat: ClassVar[str | None] = None
    #: The variables naming the folder this CLI keeps its login, settings and sessions in (the first
    #: one decides), and that folder's name under the user's home when none is set (`auth_home`).
    auth_home_env: ClassVar[tuple[str, ...]] = ()
    #: Its user settings file in that folder, when it has one a subscription folder takes keys of
    #: (`Subscription.adopt`).
    settings_file: ClassVar[str | None] = None
    permission_option: ClassVar[str] = "--permission-mode"
    #: How this CLI is told to load none of the folder's own settings (`PROJECT_SETTINGS_OFF`);
    #: None: it cannot be, so it never starts or resumes where they must not load.
    folder_settings_off: ClassVar[tuple[str, ...] | None] = None
    #: Whether a turn of this CLI reads a message sent while it works after its current tool call
    #: (`ClaudeTurnSettings.inbox_hook`); otherwise the message waits for the turn's end.
    reads_mid_turn: ClassVar[bool] = False
    #: Whether its `command` and `resume_command` take `turn` (`ClaudeTurnSettings`): what galaius sets in each agent turn.
    takes_turn_settings: ClassVar[bool] = False
    #: Seconds a confirmed login is believed, by every process of this computer, before `authenticated` asks the CLI
    #: again: its status commands are CLI starts of their own (`claude auth status` twice: 0.5 s), paid by every start
    #: before. A login lost within it that left the CLI's files as they were fails that run at its start instead of
    #: passing to the next candidate.
    LOGIN_REUSE_SECONDS: ClassVar[float] = 300.0
    #: Each login this process confirmed: when (wall clock, as the shared `LoginConfirmation`), and which (`login`).
    _logged_in: ClassVar[dict[tuple[str, str], tuple[float, str]]] = {}
    #: Whether a child can start before its task is known and read it as its first message
    #: (`ahead_command`, `task_message`, `startup_files`): its own startup is then paid while
    #: nobody waits (`galaius.agents.limits.warm.WarmStart`).
    starts_ahead: ClassVar[bool] = False
    #: Whether a resumed turn runs on the role instructions handed with it (`resume_command`'s `agent_prompt`): False, a
    #: conversation keeps those its first message carried.
    resumes_role_prompt: ClassVar[bool] = False
    #: Seconds after a turn its vendor may still hold the conversation's prompt cached: a turn on other instructions within
    #: them pays for all of it again, after them it does so anyway (`turns.revision`). Not measured for a CLI that names none:
    #: the longest a vendor documents then (OpenAI, « up to 24 hours », its prompt caching guide read 2026-12-26).
    prompt_cache_seconds: ClassVar[float] = 86_400.0
    #: The turn that makes this CLI compact its conversation (replace it with its own summary), sent
    #: as a resumed turn's whole prompt; None: it has none, a compaction is refused (`compact_turn`).
    compact_prompt: ClassVar[str | None] = None
    #: Whether its session id is the run id galaius hands it at a start: a run's conversation is found under the
    #: run's own id before the CLI said one.
    session_is_run: ClassVar[bool] = False
    #: The variable it reads its effort level from, outranking a session's or a definition's own; None: it has none.
    effort_env: ClassVar[str | None] = None
    #: Whether a start runs a definition file this CLI reads itself (`definition_path`): with no catalog, an agent it
    #: holds no file for does not exist here.
    runs_definitions: ClassVar[bool] = False
    #: Switches off each denied built-in tool by name and every MCP server for one run: what a community agent runs on
    #: (Codex's shell, web search and MCP servers cannot be switched off one by one).
    confines_tools: ClassVar[bool] = False
    #: Its own words for each shared intent (touch scope, approval, thinking: `HarnessVocabulary`); None: it translates none.
    vocabulary: ClassVar[HarnessVocabulary | None] = None
    #: Its user config below the home folder that can register galaius as an MCP server already (`meshed`); None: a
    #: run's mesh is always its own (Codex lays it over its entry as `-c mcp_servers.galaius.*`).
    mcp_config: ClassVar[str | None] = None
    #: What switches off, in each run, the connectors the person's account holds at this CLI's vendor (his mailbox, his drive:
    #: tools no galaius list names and no Galaius server decides). His own sessions keep them. Here, the variables set over
    #: any the run's environment holds; a CLI told on its command line or in its config says it there.
    vendor_connectors_off: ClassVar[Mapping[str, str]] = {}
    #: Globs, inside a login folder, of what this CLI keeps there that informs a run beyond its config: the notes it remembers of a
    #: folder it worked in, the skills its account syncs. `Subscription.adopt` takes the owner's default login's into a subscription's,
    #: so a run there starts as informed as one on the default login.
    adopted_globs: ClassVar[tuple[str, ...]] = ()
    #: The records in a login's sessions folder it writes a session's usage windows to, `{session}` its id
    #: (`usage_record`); None: it writes none there.
    usage_records: ClassVar[str | None] = None

    def __init_subclass__(cls, **kwargs: object) -> None:
        """A subclass naming its `program` takes the program's name and registers its `fenced` state under it; its sign-in
        is the program's (a link its page answers with a code to paste back, `paste_link`, only for `paste_code`)."""
        super().__init_subclass__(**kwargs)
        if "program" in cls.__dict__ and cls.program is not None:
            if "name" in cls.__dict__ and cls.name != cls.program.provider:
                raise TypeError(f"{cls.__name__}: named {cls.name!r}, its program is {cls.program.provider!r}")
            cls.name = cls.program.provider
        if cls.program is not None and (cls.paste_link is not None) != (cls.program.sign_in.flow == "paste_code"):
            raise TypeError(f"{cls.__name__}: its paste_link and its program's sign_in {cls.program.sign_in.flow!r} disagree")
        if "fenced" in cls.__dict__ and cls.fenced is not None:
            FencedCli.ALL[cls.name] = cls.fenced

    @property
    def home_folder(self) -> str:
        """Its state folder's name under the user's home (`fenced.folder`); empty for a CLI never fenced."""
        return self.fenced.folder if self.fenced is not None else ""

    def session_named(self, run_id: str) -> str | None:
        """The session id a run `run_id` of this CLI has before the CLI says one: the run's own when it starts it under that
        id (`session_is_run`), else none yet."""
        return run_id if self.session_is_run else None

    def effort_environment(self, effort: str | None) -> dict[str, str]:
        """The variable setting `effort` for one turn (`effort_env`, in this CLI's own level words), outranking a
        session's or a definition's own; empty when it reads none or no effort is asked."""
        if self.effort_env is None or effort is None:
            return {}
        return {self.effort_env: self.provider_thinking_level(effort) or effort}

    def meshed(self, environment: Mapping[str, str]) -> bool:
        """Whether this CLI's own config, the one a run in `environment` reads, already registers galaius as an MCP server:
        a spawned child then gets no second registration (`galaius install` set it up; attribution rides
        GALAIUS_PARENT_RUN_ID in the child's env). A config it cannot read is not registered: a doubled server is annoying,
        a refused spawn worse. A run on a held login reads its subscription folder's config (`auth_home_env`), which
        registers none (`Subscription.adopt` copies no `.claude.json`): read from the home folder instead, every such run
        was handed no MCP server at all (2026-11-07: 37 of 37 runs on one held login, scraper and critics without their
        browser)."""
        if self.mcp_config is None:
            return False
        named = next((environment[name] for name in self.auth_home_env if environment.get(name)), None)
        config = Path(named) / Path(self.mcp_config).name if named else Path(environment.get("HOME") or Path.home()) / self.mcp_config
        try:
            servers = json.loads(config.read_text()).get("mcpServers")
        except (OSError, ValueError, AttributeError):
            return False
        return isinstance(servers, dict) and "galaius" in servers

    def usage_record(self, sessions: Path, session: str) -> Path | None:
        """The record in a login's `sessions` folder this CLI writes `session`'s usage windows to (`usage_records`); None
        when it writes none there (or not yet)."""
        if self.usage_records is None or not sessions.is_dir():
            return None
        return next(iter(sorted(sessions.rglob(self.usage_records.format(session=session)))), None)

    def session_files(self, home: Path, cwd: Path, session: str) -> tuple[Path, ...]:
        """The files holding session `session` (started in `cwd`) inside login folder `home`, the ones its resume reads:
        what continuing it under another login folder carries over (contract A9); empty for a CLI that cannot resume."""
        return ()

    def session_folder(self, home: Path, cwd: Path) -> Path:
        """The folder of login folder `home` that `session_files` for a session started in `cwd` all sit below: what a
        conversation carried to another PC keeps them relative to, laid out again below that PC's own (`carries`)."""
        return home

    def rebuild_session(self, home: Path, cwd: Path, session: str, stream: Iterable[str], prompts: Sequence[tuple[int, str]]) -> bool:
        """Write session `session` (started in `cwd`) again in login folder `home` from galaius's own record of it, when no
        login folder of this PC holds it any more (a sign-out deleted it): `stream`, the CLI's raw stream lines of every
        turn, and `prompts`, each message that started a turn with the stream line index it was sent at. Its resume then
        reads the same conversation. False: this CLI's session cannot be written from its stream, or the stream held none."""
        return False

    def start_session(self, home: Path, cwd: Path, session: str, opening: str) -> bool:
        """Write session `session` in login folder `home` as a conversation of `cwd` holding `opening` alone, for a resume to go on
        from. False: this CLI's session cannot be written."""
        return False

    def carries(self, parts: tuple[str, ...], session: str) -> bool:
        """Whether a file at `parts` below `session_folder` is one of session `session`'s `session_files`, by its name
        alone: the only files a PC receiving a carried conversation writes there (threat-modeler 2026-11-09 Q4: never
        the folder's memory, settings or another session)."""
        return False

    def ahead_command(self, **arguments) -> list[str]:
        """`command`'s child with no task: it starts now and reads the task `task_message` writes."""
        raise UnsupportedToolPolicy(f"{self.name} cannot start before its task")

    def task_message(self, task: str, images: tuple[Path, ...] = ()) -> bytes:
        """`task`, and the images at `images` (`stdin_images`), as the first message an `ahead_command` child reads on its stdin."""
        raise UnsupportedToolPolicy(f"{self.name} cannot start before its task")

    def on_stdin(self, argv: list[str]) -> tuple[list[str], bytes | None]:
        """`argv`, a command ending with its turn's text, as it starts whatever that text's length: unchanged when the
        text fits one argument (`fits_argv`), else with `stdin_prompt` in its place and the text for its stdin."""
        if fits_argv(argv[-1]):
            return argv, None
        if self.stdin_prompt is None:
            raise UnsupportedToolPolicy(f"{self.name} reads no turn on its stdin, and {len(argv[-1].encode()):,} bytes do not fit its command line")
        return [*argv[:-1], self.stdin_prompt], argv[-1].encode()

    def startup_files(self, cwd: Path, environment: Mapping[str, str]) -> tuple[Path, ...]:
        """The files this CLI reads once, when it starts in `cwd`: a child started ahead is used only
        while none of them changed since."""
        return ()

    def user_instructions(self, environment: Mapping[str, str]) -> Path | None:
        """The user-level instructions file this CLI loads at every start in `environment`."""
        return None

    def _setting_sources(self, environment: Mapping[str, str] | None = None) -> list[str]:
        """`folder_settings_off` when the folder's own settings must not load (`PROJECT_SETTINGS_OFF`
        in `environment`, the one the CLI runs in; this process's own when None), else nothing."""
        if not Caller.environ(environment).get(PROJECT_SETTINGS_OFF):
            return []
        if self.folder_settings_off is None:
            raise UnsupportedToolPolicy(f"{self.name} cannot run in a workspace cloned from the web: its folder's own settings cannot be switched off")
        return list(self.folder_settings_off)
    #: Provider advertises whether its initial-prompt CLI has a native image attachment flag.
    #: The concrete provider still verifies the installed binary before using it.
    can_attach_images: ClassVar[bool] = False
    #: Whether the message a child started ahead reads on its stdin (`task_message`) carries images itself: a turn
    #: started that way is handed them whole, never their paths.
    stdin_images: ClassVar[bool] = False
    #: What stands for the turn's text, its command's last argument, when this CLI is to read that text from its stdin
    #: (`on_stdin`); None: it reads none there.
    stdin_prompt: ClassVar[str | None] = None

    #: Its vendor's install script, per kind of system (`windows`, `posix`); none: galaius does not install it.
    installers: ClassVar[dict[Literal["windows", "posix"], ProgramInstaller]] = {}
    #: Its own sign-in and sign-out commands, run with no terminal (`AgentPrograms`).
    login_arguments: ClassVar[tuple[str, ...]] = ()
    logout_arguments: ClassVar[tuple[str, ...]] = ()
    #: The line of its sign-in's output naming (group 1) an address any browser signs in at, whose page then shows a code
    #: the sign-in waits for on its input (`AgentSignIn.paste`); none: its sign-in returns to this PC by itself.
    paste_link: ClassVar[re.Pattern[str] | None] = None
    #: What a whole code its page shows looks like: anything else is refused before it reaches the program (which may keep
    #: waiting on a code it cannot use).
    paste_code: ClassVar[re.Pattern[str] | None] = None
    #: What a held sign-in's screen (`AgentProgram.held`, read from a variable) prints its credential as (group 1, its only
    #: match there); None: it prints none.
    token_said: ClassVar[re.Pattern[str] | None] = None
    #: What its sign-in prints when its vendor refused the pasted code and it waits for another: the sign-in ends there.
    code_refused: ClassVar[re.Pattern[str] | None] = None

    @property
    def held(self) -> HeldLoginForm | None:
        """How its login is held by the platform (`AgentProgram.held`); None: it signs in on each PC."""
        return self.program.held if self.program is not None else None

    def login_keys(self, environment: Mapping[str, str]) -> frozenset[str]:
        """The key variables this CLI's own login reads in `environment` (`fenced.keys`)."""
        return frozenset(self.fenced.keys if self.fenced is not None else ())

    #: The variable making this CLI's turn wait (milliseconds) for its MCP servers to connect before it starts; none: it
    #: waits by itself or not at all.
    mcp_wait_variable: ClassVar[str | None] = None
    #: The variable setting how long (milliseconds) this CLI lets an MCP server take to connect before it drops it for the
    #: whole run; none: the CLI's own limit.
    mcp_connect_variable: ClassVar[str | None] = None

    def child_environment(self, environment: Mapping[str, str], *, mcp_wait_seconds: float,
                          mcp_connect_seconds: float = 0.0) -> dict[str, str]:
        """`environment` as this CLI's agent runs with it: every model API key gone but its own login's
        (`MODEL_API_KEY`), its turn waiting up to `mcp_wait_seconds` for its MCP servers, galaius's tools among them
        (`mcp_wait_variable`), and a server still starting kept until `mcp_connect_seconds` (`mcp_connect_variable`; 0:
        the CLI's own limit), a value the caller set standing; none of its vendor's connectors (`vendor_connectors_off`). galaius's own commands it runs read their keys from this
        computer's settings."""
        own = self.login_keys(environment)
        kept = {name: value for name, value in held_environment(environment).items() if name in own or not MODEL_API_KEY.fullmatch(name)}
        for variable, seconds in ((self.mcp_wait_variable, mcp_wait_seconds), (self.mcp_connect_variable, mcp_connect_seconds)):
            if variable is not None and seconds > 0:
                kept.setdefault(variable, str(round(seconds * 1000)))
        return {**kept, **self.vendor_connectors_off}

    def auth_home(self, environment: Mapping[str, str]) -> Path:
        """The folder this CLI keeps its login in, in `environment`: its `auth_home_env` value
        (a subscription's own folder), else `home_folder` under the user's home."""
        named = next((environment[name] for name in self.auth_home_env if environment.get(name)), None)
        return Path(named) if named else Path(environment.get("HOME") or Path.home()) / self.home_folder

    def served_models(self, environment: Mapping[str, str]) -> frozenset[str] | None:
        """The model ids the login in `environment` is served, as its own program last recorded them; None when its program
        records none (the vendor's refusal of a turn is then the only word, `quota.UNSUPPORTED`). A launch passes over a model
        outside it (`run_agent`): 2026-12-09, Codex on a ChatGPT account refused the table's top `gpt-6.2-sol`, « not supported
        when using Codex with a ChatGPT account », a model its own list never named."""
        return None

    def call_began(self, line: dict) -> float | None:
        """When the tool call began that stream line `line` only says is still running: a line the CLI writes on its own
        while a call runs, never the agent's. None for any other line, and for a CLI that writes none."""
        return None

    def usage(self, line: dict) -> tuple[UsageWindow, ...]:
        """The usage windows one stream line reports (`AgentEvent.windows`); none for a CLI that reports none."""
        return ()

    def pools(self, line: dict) -> tuple[ModelPool, ...]:
        """The model-family pools one stream line reports (`quota.POOLS`); none for a CLI that meters none."""
        return ()

    def usage_command(self) -> tuple[list[str], tuple[dict, ...]] | None:
        """How this CLI says its own login's usage now (every session of that login counted, the owner's own editor
        sessions too), asked of its vendor with that login by the CLI itself: galaius never reads the credential.
        The command and the lines it is sent; None: it has no such way."""
        return None

    def usage_answer(self, line: dict) -> tuple[UsageWindow, ...] | None:
        """The usage an output line of `usage_command` answers (no window: none, the login signed out or metered by no
        plan); None: not its answer."""
        return None

    #: The keys of the answer naming its account (its JSON status, `account_command`'s) that say which account it is
    #: (`identity_of`): never where the login is kept nor its plan (an upgrade is the same account).
    IDENTITY_KEYS: ClassVar[tuple[str, ...]] = ()

    def identity_of(self, said: object) -> str:
        """What names the account in `said` (`IDENTITY_KEYS`); "" when it is no object."""
        return json.dumps({key: said[key] for key in self.IDENTITY_KEYS if key in said}, sort_keys=True) if isinstance(said, dict) else ""

    def account_command(self) -> tuple[list[str], tuple[dict, ...]] | None:
        """How this CLI names the account its login is when its status command does not (`login_status`): the command
        and the lines it is sent; None: its status answer names it (`login_identity`)."""
        return None

    def account_answer(self, line: dict) -> tuple[str, str] | None:
        """Who an output line of `account_command` says the login is signed in as, and what names that account; ("", ""):
        it names none (a CLI too old for the request), the status answer's then; None: not its answer."""
        return None

    async def current_usage(self, env: dict[str, str], *, timeout: float = 30) -> tuple[UsageWindow, ...] | None:
        """The usage of the login `env` names now, as its CLI says (`usage_command`); None: it could not be asked (no
        such command, not installed, no answer in time): its last reading stands."""
        asked = self.usage_command() if self.available() else None
        if asked is None:
            return None
        return await ask_process(asked[0], cwd=Path(env.get("HOME") or Path.home()), env=env, lines=asked[1], answer=self.usage_answer, timeout=timeout)

    @classmethod
    def installer(cls) -> ProgramInstaller | None:
        """Its install script for this system, None where its vendor publishes none."""
        return cls.installers.get("windows" if sys.platform == "win32" else "posix")

    @staticmethod
    def search_path(path: str | None = None) -> str:
        """`path` (this process's PATH by default) followed by every program's own user folder here, then the owner's
        shell PATH (`shell_entries`): a process the service manager started (a dispatcher, a spawn's scope) lacks what
        his rc files add, nvm's node and the codex installed there."""
        current = (os.environ.get("PATH", os.defpath) if path is None else path).split(os.pathsep)
        installed = (entry for provider in PROVIDERS.values() if (installer := provider.installer()) is not None for entry in installer.found_dirs())
        shell = shell_entries() if os.name == "posix" else ()
        return os.pathsep.join(dict.fromkeys(entry for entry in (*current, *installed, *shell) if entry))  # an empty entry means the current folder

    def located(self) -> str | None:
        """Where the CLI is found on the search path, as found (never the versioned file a link there
        points to, gone after its next update); None when it is not installed."""
        return shutil.which(self.binary, path=self.search_path())

    def available(self) -> bool:
        """Is the CLI installed? (Being logged in is the CLI's business, never ours.)"""
        return self.located() is not None

    def executable(self) -> str:
        """Resolve the installed executable for a CLI status probe."""
        found = self.located()
        if found is None:
            raise FileNotFoundError(f"{self.name} CLI is not installed")
        return str(Path(found).resolve())

    def login_command(self, overlay: Mapping[str, str]) -> str:
        """Its sign-in as typed in a terminal here (PowerShell on Windows), with `overlay` (a
        subscription's folder) set for it."""
        arguments = [self.located() or self.binary, *self.login_arguments]
        if sys.platform == "win32":
            return "".join(f"$env:{name}={_powershell_quoted(value)}; " for name, value in overlay.items()) + "& " + " ".join(map(_powershell_quoted, arguments))
        return " ".join([*(f"{name}={shlex.quote(value)}" for name, value in overlay.items()), shlex.join(arguments)])

    def signed_in_as(self, stdout: str, stderr: str) -> str:
        """Who its status command says it is signed in as (an e-mail, an organisation); "" when it does not say."""
        return ""

    def subscription_env(
        self, base: dict[str, str] | None = None, *, temp_dir: Path | None = None
    ) -> dict[str, str]:
        """Minimal environment for a subscription-authenticated child.

        API keys, auth-token overrides and base URLs are absent — an existing API key can't
        silently take precedence over the user's Claude.ai/ChatGPT subscription, and unrelated
        credentials stay out of child tools and diagnostics.
        """
        source = Caller.environ(base)
        exact = {
            "HOME", "PATH", "USER", "LOGNAME", "SHELL", "LANG", "TERM",
            "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "no_proxy", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
            "XDG_CACHE_HOME",
            # The user bus: `systemd-run --user` (the agent ceiling, `contained`) cannot start the
            # child without it ("Failed to connect to bus"). Session plumbing, never a credential.
            "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
            # Windows' own plumbing: without SYSTEMROOT a child cannot open a socket (WinError
            # 10106); USERPROFILE / APPDATA are where the CLI finds its login; TEMP where it writes.
            "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "USERPROFILE", "HOMEDRIVE",
            "HOMEPATH", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMW6432", "COMMONPROGRAMFILES", "TEMP", "TMP", "USERNAME", "COMPUTERNAME",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
        }
        exact.update(self.auth_home_env)
        env = {
            key: value
            for key, value in source.items()
            if key in exact or key.startswith("LC_")
        }
        if temp_dir is not None:
            env["TMPDIR"] = env["TEMP"] = env["TMP"] = str(temp_dir)
        return held_environment(env)

    def auth_command(self) -> list[str]:
        """Non-interactive command reporting how this CLI is authenticated."""
        raise NotImplementedError

    def accepts_subscription_auth(self, stdout: str, stderr: str) -> bool:
        """True only for the vendor's consumer-subscription login, never API-backed auth."""
        raise NotImplementedError

    def accepts_any_auth(self, stdout: str, stderr: str) -> bool:
        """True for ANY login the CLI reports — subscription or key. The launch pool asks this,
        never the subscription-only test: an agent child inherits the caller's environment, so a
        key-authenticated CLI runs it as well as a subscription one does."""
        return self.accepts_subscription_auth(stdout, stderr)

    #: The cut each HTTP status of its provider's API names when a turn fails on it (`cut_of`): 401, the login
    #: was refused (expired, revoked, switched to another account). A 429 is no cut by itself: only a refusal naming its
    #: window (`quota.REFUSAL`) is a usage limit, a short rate limit is the turn's own failure.
    CUT_STATUS: ClassVar[Mapping[int, RunCut]] = {401: RunCut.login_lost, **dict.fromkeys((500, 502, 503, 529), RunCut.overloaded)}
    #: What a 401 says when an API key was refused, not a login (`cut_of`): its words decide then (« Invalid API key ·
    #: Please run /login » is a login to sign in again).
    KEY_REFUSED: ClassVar[re.Pattern[str]] = re.compile(r"\bAPI[ _-]?key\b", re.IGNORECASE)
    #: What a turn says when its program never reached its provider's API — provider-neutral by construction: the CLI's
    #: own sentence (Claude Code 2.1.288, recorded verbatim 2026-10-22/23: « API Error: Can't reach the
    #: API server — check your internet or DNS (ENOTFOUND) »), else the operating system's own name for the failure, which
    #: every one of these CLIs passes through from its HTTP library. No word here is an answer about the TURN: the vendor
    #: never saw it, so the run is cut, never failed (`RunCut.network_lost`). A timeout is left out on purpose — a request
    #: that was answered slowly, or not at all, may have reached the model.
    NETWORK_LOST: ClassVar[re.Pattern[str]] = re.compile(
        r"can'?t reach the API server|could not (?:reach|connect to) the API"
        r"|\b(?:ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ECONNRESET|EHOSTUNREACH|ENETUNREACH|ENETDOWN)\b"
        r"|getaddrinfo|\bdns (?:failure|lookup failed)\b|\bfetch failed\b",
        re.IGNORECASE)
    #: What a turn says when its provider's API answered that it could not take it (`RunCut.overloaded`): `quota.OVERLOADED`, read in one
    #: place; a status the program gave decides first (`CUT_STATUS`).
    OVERLOADED: ClassVar[re.Pattern[str]] = _OVERLOADED
    #: What a turn says when its provider took the request and never answered it, or stopped before answering (`gave_no_response`): each
    #: program's own sentences, recorded on the program itself against a server that stays silent or hangs up (2026-12-25).
    #: Never a `RunCut`: the same words after a tool call are that turn's own failure, so only `registry.cut_cause`, which knows whether
    #: the turn produced anything, reads a cut in them. The common words: a request timed out, no response.
    NO_RESPONSE: ClassVar[re.Pattern[str]] = re.compile(r"\bno response from (?:the )?API\b|\brequest timed out\b", re.IGNORECASE)

    @classmethod
    def gave_no_response(cls, text: str) -> bool:
        """Whether a failed turn saying `text` says its provider never answered (`NO_RESPONSE`)."""
        return cls.NO_RESPONSE.search(text) is not None

    #: The words a failed turn says each cut in when its program gives no status (`cut_of`), checked in order: a usage
    #: refusal first — one is answered by the vendor's own server, so it reached it.
    cut_words: ClassVar[Mapping[RunCut, re.Pattern[str]]] = {RunCut.usage_limit: REFUSAL, RunCut.network_lost: NETWORK_LOST, RunCut.overloaded: OVERLOADED}

    def api_resolves(self) -> bool:
        """This computer resolves the name of its provider's API now (`fenced.egress`, its first host): a run its network cut
        (`RunCut.network_lost`) is resumed only then (`MachineAgents.resume_paused`). 2026-12-01 and 12-05: this PC lost its name
        resolution for 1.5 h and 45 min; 46 runs spent their whole network backoff (`registry.NETWORK_RESUME_BACKOFF`, ~4 min) on
        turns that failed at once and were left to a person. A failure that is no name lookup's, or no host named: True, its turn decides."""
        if self.fenced is None or not self.fenced.egress:
            return True
        try:
            socket.getaddrinfo(self.fenced.egress[0], 443, type=socket.SOCK_STREAM)
        except socket.gaierror:
            return False
        except (OSError, ValueError):   # no lookup's answer (a name the resolver cannot encode): its turn decides
            return True
        return True

    @classmethod
    def cut_of(cls, text: str, status: object = None) -> RunCut | None:
        """What cut a turn that failed saying `text`, its API having answered `status` when its program says
        it (`RunCut`); None: its own failure."""
        if isinstance(status, int) and (cut := cls.CUT_STATUS.get(status)) is not None \
                and not (cut is RunCut.login_lost and cls.KEY_REFUSED.search(text)):
            return cut
        return next((cut for cut, words in cls.cut_words.items() if words.search(text)), None)

    #: What `expiry_command` says of a login `auth_command` still reports signed in but that expired and
    #: could not be refreshed; None: its status command alone says.
    expired_said: ClassVar[re.Pattern[str] | None] = None

    def expiry_command(self) -> list[str] | None:
        """A second status command, asked once `auth_command` reports signed in, that says `expired_said`
        while that login expired; None: its status command alone says."""
        return None

    async def _expired(self, env: dict[str, str], *, timeout: float) -> bool:
        """The login `auth_command` reports signed in expired: `expiry_command` failed AND said so
        (`expired_said`); a check that could not complete, or failed for another reason (a CLI too old
        for that command), says nothing."""
        argv = self.expiry_command()
        status = None if argv is None or self.expired_said is None else await self._auth_status(env, timeout=timeout, argv=argv)
        return status is not None and status[0] != 0 and self.expired_said.search(f"{status[1]}\n{status[2]}") is not None

    async def _auth_status(self, env: dict[str, str], *, timeout: float, argv: list[str] | None = None) -> tuple[int, str, str] | None:
        """Run the CLI's own auth-status command (`argv`: another of its status commands) without reading a credential store."""
        argv = self.auth_command() if argv is None else argv
        try:
            returncode, stdout_bytes, stderr_bytes = await run_isolated_process(
                argv, cwd=Path.cwd(), env=env, timeout=timeout
            )
        except (OSError, TimeoutError):
            return None
        return returncode, stdout_bytes.decode(errors="replace"), stderr_bytes.decode(errors="replace")

    async def subscription_authenticated(
        self, env: dict[str, str], *, timeout: float = 10
    ) -> bool:
        status = await self._auth_status(env, timeout=timeout)
        return status is not None and status[0] == 0 and self.accepts_subscription_auth(*status[1:]) and not await self._expired(env, timeout=timeout)

    async def login_status(self, env: dict[str, str], *, timeout: float = 10, expiry: bool = True, named: bool = True) -> LoginStatus:
        """Signed in, as whom and which login, asked now (`LoginStatus`): the login is a digest of the
        account its status answer names (`login_identity`), kept instead of the answer. It tells apart
        what the answer names — Claude Code: account and organisation; Codex: a ChatGPT login from an API
        key, never one ChatGPT account from another. A login its status still reports but `expiry_command`
        says expired is signed out (`LoginStatus.expired`); that second command runs only then, one CLI at a
        time, and never with `expiry` False (only who it is matters: an expired login is the same account). A CLI whose
        status names no account is asked who it is (`account_command`) unless `named` is False (a launch's check: whether,
        never who); that ask unanswered leaves the whole answer unknown."""
        status = await self._auth_status(env, timeout=timeout)
        if status is None:
            return LoginStatus(signed_in=None)
        if not (status[0] == 0 and self.accepts_any_auth(*status[1:])):
            return LoginStatus(signed_in=False)
        if expiry and await self._expired(env, timeout=timeout):
            return LoginStatus(signed_in=False, expired=True)
        said, identity = self.signed_in_as(*status[1:]), self.login_identity(*status[1:])
        if named and (asked := self.account_command()) is not None:
            answered = await ask_process(asked[0], cwd=Path(env.get("HOME") or Path.home()), env=env, lines=asked[1], answer=self.account_answer, timeout=timeout)
            if answered is None:  # never the status answer's instead: the same login would read as another one
                return LoginStatus(signed_in=None)
            said, identity = (answered[0] or said, answered[1]) if answered[1] else (said, identity)
        if (form := self.held) is not None and form.variable is not None and (token := env.get(form.variable)):  # a held login's status names no account: its token tells it apart
            identity += "\0" + hashlib.sha256(token.encode()).hexdigest()
        login = hashlib.sha256(identity.encode()).hexdigest()[:16]
        login_accounts.note(self.name, self.auth_home(env), login, said)
        return LoginStatus(signed_in=True, account=said[:200], login=login)

    def login_identity(self, stdout: str, stderr: str) -> str:
        """The part of the status answer that names the login's account (`login_status`): its stdout, never a
        notice a CLI prints beside it on stderr (an update, a warning), which would make every check read as
        a new login. A CLI whose answer also says where the login is kept (its folder) names only the
        account, so one account signed in in two folders is one login."""
        return stdout

    def _login_key(self, env: dict[str, str]) -> tuple[str, str]:
        return self.name, hashlib.sha256(json.dumps(env, sort_keys=True).encode()).hexdigest()

    async def authenticated(self, env: dict[str, str], *, timeout: float = 10) -> bool | None:
        """CLI login state; None means its status check could not complete. A login confirmed less
        than `LOGIN_REUSE_SECONDS` ago on this computer, for the same environment, with the CLI's files
        unchanged since (`LoginConfirmation`), is not checked again; a missing or unanswered one always is."""
        key, now = self._login_key(env), time.time()

        def fresh(confirmed: tuple[float, str] | None) -> bool:
            return confirmed is not None and 0 <= now - confirmed[0] < self.LOGIN_REUSE_SECONDS  # a clock set back: asked again

        if fresh(confirmed := self._logged_in.get(key)) or fresh(confirmed := self._shared_login(key, env)):
            self._logged_in[key] = confirmed
            return True
        status = await self.login_status(env, timeout=timeout, named=False)
        path = self._login_path(key)
        if status.signed_in:
            self._logged_in[key] = (now, status.login)
            shared = LoginConfirmation(at=now, login=status.login, files=self._login_files(env))
            with suppress(OSError):  # a folder this process only reads (a fenced run): the next start asks again
                PRIVATE_FILES.write_text(path, shared.model_dump_json())
        else:
            self._logged_in.pop(key, None)
            with suppress(OSError):
                path.unlink(missing_ok=True)
        return status.signed_in

    def _login_path(self, key: tuple[str, str]) -> Path:
        return UserPaths.config() / "logins-confirmed" / f"{key[0]}-{key[1][:24]}.json"

    def _login_files(self, env: Mapping[str, str]) -> tuple[tuple[str, int, int], ...]:
        """How the files this CLI keeps its sign-in and settings in stand (`fenced.read`, under `auth_home`)."""
        home, stood = self.auth_home(env), []
        for name in self.fenced.read if self.fenced is not None else ():
            with suppress(OSError):
                if (facts := (home / name).stat()).st_mode & 0o170000 == 0o100000:
                    stood.append((name, facts.st_size, facts.st_ctime_ns))
        return tuple(stood)

    def _shared_login(self, key: tuple[str, str], env: Mapping[str, str]) -> tuple[float, str] | None:
        """The login another process of this computer confirmed for `env` (`LoginConfirmation`), its files as they were."""
        try:
            shared = LoginConfirmation.model_validate_json(PRIVATE_FILES.read_text(self._login_path(key)))
        except (OSError, ValueError):
            return None
        return (shared.at, shared.login) if shared.files == self._login_files(env) else None

    def login(self, env: dict[str, str]) -> str:
        """Which login `authenticated` last confirmed for `env` (`login_status`); "" when none was (a
        provider without a status command)."""
        confirmed = self._logged_in.get(self._login_key(env))
        return "" if confirmed is None else confirmed[1]

    #: Catalog providers whose models this CLI runs through its OWN login — no API key in our env.
    native_providers: frozenset[str] = frozenset()

    def can_run(self, model: "Model", env: dict[str, str]) -> bool:
        """Whether this CLI can be pointed at `model` at all — the pool a criterion chooses from.
        A criterion once picked the cheapest VLM in the whole catalog, a Gemini id, and handed it
        to the claude binary. Native = yes; anything else = no, unless a subclass knows a route."""
        return model.provider in self.native_providers

    def model_id_for(self, model: "Model") -> str:
        """What a resolved criterion hands on: a bare id for a native model, `provider/id` for one
        that must be routed, so `resolve_model`'s overlay fires."""
        return model.id if model.provider in self.native_providers else f"{model.provider}/{model.id}"

    @staticmethod
    def validate_agent_name(agent: str) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,79}", agent):
            raise ValueError("Agent name must start with a lowercase letter and contain only letters, digits, underscores or hyphens (80 characters maximum)")

    def definition_prompt(self, agent: str) -> str:
        self.validate_agent_name(agent)
        path = self.definition_path(agent)
        if path is None:
            raise UnsupportedToolPolicy(f"No prompt definition for role {agent!r}")
        text = path.read_text(encoding="utf-8")
        if text.startswith("---\n"):
            frontmatter = re.match(r"---\n.*?\n---(?:\n|$)", text, re.S)
            if frontmatter is None:
                raise ValueError(f"Unterminated frontmatter for role {agent!r}")
            text = text[frontmatter.end():].strip()
        return text

    #: The shortest tool list this CLI runs a role with: none, unless it cannot switch all of its own off. What a call needing
    #: no tool asks for (`try_login`), so it starts on every program.
    fewest_tools: ClassVar[tuple[str, ...]] = ()

    def validate_tool_policy(self, allowed_tools: list[str] | None, denied_tools: tuple[str, ...], *,
                             coarse_accepted: bool = False) -> None:
        """Refuse a role restriction (`allowed_tools` a list, empty included: no tool at all) this CLI cannot express, UNLESS the caller already recorded
        an explicit acceptance of coarser (sandbox-scope, not per-tool) enforcement instead — see
        :meth:`galaius.agents.policy.Policy.accepts_coarse_tool_policy`. A provider that genuinely
        cannot express ANY part of the restriction, coarse or not, ignores ``coarse_accepted``;
        only a provider whose own docstring says otherwise (:class:`CodexProvider`) honours it."""
        validate_denied_tools(denied_tools)
        if allowed_tools is not None or denied_tools:
            raise UnsupportedToolPolicy(f"{self.name} cannot enforce this role's tool restriction")

    @abstractmethod
    def command(self, task: str, *, cwd: str, model: str | None, mcp_config: str | None,
                run_id: str, agent: str | None = None,
                permission_mode: str | None = None,
                allowed_tools: list[str] | None = None,
                reasoning: str | None = None,
                agent_prompt: str | None = None, denied_tools: tuple[str, ...] = (),
                image_paths: tuple[Path, ...] = (), coarse_accepted: bool = False,
                base_url: str | None = None, environment: Mapping[str, str] | None = None, fence_decides: bool = False) -> list[str]:
        """The argv to spawn for this task. ``agent`` names a definition the CLI resolves itself
        (Claude Code reads ~/.claude/agents/<name>.md), so a run can BE 'visual-critic'.
        ``coarse_accepted`` is the operator's recorded acceptance of sandbox-only enforcement for
        this role on this provider — see :meth:`validate_tool_policy`. ``base_url`` is the
        OpenAI-wire endpoint `resolve_model` routed this run to (HF's router, a self-hosted box);
        a provider that speaks its own vendor's endpoint natively via env (Claude Code) ignores it."""

    def permission_modes(self) -> list[PermissionMode]:
        """How much autonomy this CLI can be told to grant, or empty when we have not VERIFIED
        its flag against a real binary.

        Empty is the honest default. A guessed flag either fails the spawn or — the bad case —
        is accepted with a meaning we assumed, so the agent runs with permissions nobody chose.
        """
        return []

    def provider_permission_mode(self, intent: str | None) -> str | None:
        """Translate one shared permission intent into this CLI's flag vocabulary."""
        if intent is None:
            return None
        try:
            touch = TouchScope(intent)
        except ValueError:
            touch = None
        if touch is not None:
            return self.words().translate("touch", touch).native
        for mode in self.permission_modes():
            if mode.id == intent:
                # Permission modes are a compatibility surface for old callers. New provider
                # mappings come from the standard axes: Codex exposes touch and approval
                # separately; Claude combines them into one native permission mode.
                if mode.touch is not None:
                    vocabulary = self.words()
                    if vocabulary.touch_apart or mode.touch in (TouchScope.READ_ONLY, TouchScope.FULL_ACCESS):
                        return vocabulary.translate("touch", mode.touch).native
                    if mode.approval is not None:
                        return vocabulary.translate("approval", mode.approval).native
                return mode.provider_mode or mode.id
        known = ", ".join(mode.id for mode in self.permission_modes()) or "none"
        raise ValueError(
            f"{intent!r} is not a permission intent {self.name!r} accepts (known: {known})"
        )

    def words(self) -> HarnessVocabulary:
        """Its `vocabulary`; ValueError for a CLI that translates no shared intent."""
        if self.vocabulary is None:
            raise ValueError(f"{self.name} translates no shared intent")
        return self.vocabulary

    def touch_of(self, intent: str | None) -> TouchScope | None:
        """Where a run given `intent` may change files (a shared touch intent, or one of this CLI's modes); None when
        unknown."""
        try:
            return TouchScope(intent) if intent is not None else None
        except ValueError:
            return next((mode.touch for mode in self.permission_modes() if mode.id == intent), None)

    def permission_intent(self, intent: str | None) -> PermissionMode | None:
        if intent is None:
            return None
        for mode in self.permission_modes():
            if mode.id == intent:
                return mode
        self.provider_permission_mode(intent)  # raises the standard diagnostic
        return None

    def provider_approval_mode(self, intent: str | None) -> str | None:
        """Translate the standard approval axis, independently of touch scope."""
        mode = self.permission_intent(intent)
        if mode is None or mode.approval is None:
            return None
        # ``None`` is meaningful here: some vendors have no flag for their safe default. Do not
        # turn a conceptual value such as `on-request` into an invented CLI argument.
        translation = self.words().approval[mode.approval]
        return translation.native

    def provider_thinking_level(self, reasoning: str | None) -> str | None:
        """Translate standard reasoning effort at the provider boundary."""
        if reasoning is None:
            return None
        try:
            level = ThinkingLevel(reasoning)
        except ValueError as exc:
            raise ValueError(f"{reasoning!r} is not a standard thinking intent") from exc
        return self.words().translate("thinking", level).native

    def validate_permission_mode(self, mode: str | None) -> None:
        """Validate a shared caller intent before policy or command construction."""
        self.provider_permission_mode(mode)

    def _permission_flag(self, mode: str | None) -> list[str]:
        """``--permission-mode <mode>`` when one was chosen, after checking it is one of ours.

        The value arrives from a tool caller and ends up on a command line, so an unknown one is
        refused at the edge rather than passed through: a caller could otherwise smuggle a second
        flag in through this field. No mode means no flag at all — the person's own CLI default
        must stay reachable, and overriding it silently would be its own defect.
        """
        native_mode = self.provider_permission_mode(mode)
        return [self.permission_option, native_mode] if native_mode is not None else []

    def sandbox_refusal(self) -> str | None:
        """Why this CLI's own OS sandbox cannot start on this PC (cause and fix), or None.

        A CLI whose every command runs in a sandbox that cannot start can do nothing: it is
        refused before launch, never left to tell the model its tools failed."""
        return None

    def image_attachment_support(self) -> bool:
        """Whether this installed provider can receive images with its initial prompt (a flag, or its stdin message)."""
        return self.can_attach_images or self.stdin_images

    def _image_args(self, image_paths: tuple[Path, ...]) -> list[str]:
        if not image_paths:
            return []
        if not self.image_attachment_support():
            raise ValueError(f"{self.name} provider does not support image attachments")
        return ["--image", *(str(path) for path in image_paths)]

    def definition_path(self, agent: str) -> Path | None:
        """The file holding a definition's system prompt, or None when this CLI has no such
        concept. A link to it is what makes "what IS this agent" answerable from a panel."""
        return None

    def valid_definition(self, agent: str) -> bool:
        """Whether ``agent`` names a definition this CLI actually has.

        Checked at the edge: the value arrives from a tool caller and ends up as a filesystem
        path the VS Code panel offers as a clickable link — a name like ``../../x`` would walk
        out of the definitions directory into something a person clicks. A CLI with no
        definitions concept accepts nothing, correctly: nothing for the name to resolve to.
        """
        catalog = AgentCatalog.active()
        if catalog is not None:
            return any(value.role_key == agent for value in catalog.snapshot.agents)
        if not agent or "/" in agent or "\\" in agent or agent.startswith("."):
            return False  # absolute: this becomes a path, and a path is what must not escape
        known = self.agent_definitions()
        # Enumeration is ADVISORY. A CLI that cannot list its definitions — none installed yet, a
        # layout we do not know how to read — must not thereby reject every name: that would turn
        # a hardening check into an outage. Unknown is only an error when we can prove it unknown.
        return agent in known if known else True

    def agent_definitions(self) -> list[str]:
        """Names this CLI can resolve as ``agent=``, sorted. Empty when it has no such concept.

        A caller — often an agent, which cannot ask a follow-up question — has no other way to
        learn which definitions exist, so a capability nobody can enumerate is unusable.
        """
        return []

    @abstractmethod
    def parse(self, line: str, ledger: UsageLedger | None = None) -> AgentEvent | None:
        """One stdout line → a normalised event, or None if the line carries nothing.

        ``ledger`` is the stream's usage state: pass ONE ledger for every line of a stream so
        token and cost figures sum to the vendor's truth. Without one the line is its own stream.
        """

    def events(self, line: str, ledger: UsageLedger | None = None, kept: Callable[[str], dict | None] | None = None) -> tuple[AgentEvent, ...]:
        """Everything one stdout line says, what a run's record is made of: `parse`'s event, more than one for a CLI whose line says several.
        `kept`: an item by its id as the CLI's own session files hold it (`kept_item`), for a line that leaves some of it out."""
        event = self.parse(line, ledger)
        return () if event is None else (event,)

    def kept_item(self, files: Sequence[Path], item_id: str) -> dict | None:
        """The item `item_id` of a session in its own `files` (`session_files`, the newest last); None for a CLI whose lines leave nothing out."""
        return None

    def whole_texts(self, line: str, kept: Callable[[str], dict | None] | None = None) -> tuple[tuple[str, bool, str], ...]:
        """What one stdout line says IN FULL of the calls it names, each as (the call's id, False for what it was given or True for
        what it answered, the text): the stream's events keep a short form of both (`_clip`, `summarise_input`). None by default: a
        CLI whose lines are not read for it shows the short forms."""
        return ()

    def resume_command(
        self, session_id: str, message: str, *, model: str | None = None,
        permission_mode: str | None = None, reasoning: str | None = None,
        agent: str | None = None, agent_prompt: str | None = None,
        mcp_config: str | None = None, allowed_tools: list[str] | None = None,
        denied_tools: tuple[str, ...] = (), coarse_accepted: bool = False,
        base_url: str | None = None, fence_decides: bool = False,
    ) -> list[str]:
        """The argv that delivers ``message`` into an existing session."""
        raise NotImplementedError(f"{type(self).__name__} cannot resume a session")

    #: The conversations this CLI saves itself, as a glob under its login folder (`auth_home`):
    #: the owner's editor sessions as well as the runs galaius started. Empty: it saves none galaius reads.
    transcript_glob: ClassVar[str] = ""

    def transcripts(self, home: Path) -> list[Path]:
        """The conversation files this CLI saved under its login folder `home`."""
        return list(home.glob(self.transcript_glob)) if self.transcript_glob else []

    def transcript_id(self, path: Path) -> str:
        """The session a saved conversation file holds, read from its name."""
        return path.stem

    def transcript_event(self, raw: dict) -> AgentEvent | None:
        """One record of a saved conversation file as an event (its `at` set); None for one that says nothing."""
        return None

    def transcript_place(self, raw: dict) -> tuple[str, str]:
        """(working folder, title) one record of a saved conversation file names; "" for each it does not."""
        return "", ""

    def transcript_branch(self, raw: dict) -> str:
        """The git branch one record of a saved conversation file says its session worked on; "" when it does not say."""
        return ""

    #: The origins (`transcript_origin`) of sessions a person types in — a terminal, an editor —
    #: as this CLI names them; its headless, SDK and sub-agent sessions are an agent's.
    typed_origins: ClassVar[frozenset[str]] = frozenset()

    def transcript_origin(self, raw: dict) -> str:
        """Where one record of a saved conversation file says its session came from (the program, or
        how it was opened); "" when it does not say."""
        return ""

    def transcript_typed(self, raw: dict) -> bool | None:
        """Whether one record's session is one a person types in; None when the record does not say."""
        origin = self.transcript_origin(raw)
        return origin in self.typed_origins if origin else None

    def resume_ahead_command(self, session_id: str, **arguments) -> list[str]:
        """`resume_command`'s child with no message: it starts now and reads the message
        `task_message` writes (`starts_ahead`)."""
        raise UnsupportedToolPolicy(f"{self.name} cannot resume before its message")

    def took_message(self, line: str) -> bool:
        """Whether `line`, written by a turn's child after its message was handed to it (on its
        command line or its stdin), says it took it: anything but its start's bookkeeping."""
        try:
            return self.parse(line) is not None
        except ValueError:
            return False

    def discover(self) -> list[dict]:
        """Agent sessions this provider can see that galaius did NOT spawn — the user's own
        interactive windows included. Optional; a provider with no such view returns []."""
        return []


def provider_caveat_note(provider: "AgentProvider") -> str:
    """One line naming what a caller still needs to know about this adapter, or "".

    ``verified`` and ``caveat`` answer different questions: verified says whether the flags were
    checked against a real binary; caveat says what remains true regardless. A provider exercised
    end to end (verified) can still carry a PERMANENT limitation (codex: no per-tool flag for a
    native tool) — hiding it the moment verified flips true silently drops the one thing a caller
    still needs, right when it looks most trustworthy. Shared by every surface that prints this
    (`agent_providers`, the CLI `providers` command, the per-spawn NOTE), so they cannot drift.
    """
    if provider.caveat:
        return f" — {provider.caveat}"
    if not provider.verified:
        return " — unverified: not yet exercised against a real binary"
    return ""


#: `system` subtypes that describe the HARNESS rather than the agent — token accounting and hook
#: lifecycle. They outnumbered the real steps in the activity view, burying the transparency the
#: panel exists for. Only known noise is dropped; an unrecognised subtype still comes through as
#: `other`, so a vendor adding an event cannot vanish silently.
_HARNESS_BOOKKEEPING = frozenset({"hook_started", "hook_response"})

#: The `origin.kind` of a `result` line whose turn a background task's end opened, never words of anyone (2.1.288-2.1.332:
#: a Bash task, a Monitor's event or end), with or without a `task_notification` line ahead of it.
_TASK_WAKE = "task-notification"

#: How Claude Code opens the `isSynthetic` user turn carrying a Stop hook's block.
_STOP_HOOK_FEEDBACK = "Stop hook feedback:"

#: What keeps the connectors of the person's claude.ai account (his mailbox, his drive) out of a run, as Claude Code reads it.
CLAUDE_CONNECTORS_OFF: Mapping[str, str] = MappingProxyType({"ENABLE_CLAUDEAI_MCP_SERVERS": "false"})
#: Claude Code's messaging plugins (its marketplace's « channels »): each reads and writes messages as the person, off in a run.
CLAUDE_CHANNEL_PLUGINS: tuple[str, ...] = tuple(f"{name}@claude-plugins-official" for name in ("telegram", "discord", "imessage", "fakechat"))


def folder_hook() -> str:
    """The command every agent program here runs before a shell command, so none deletes a whole project (`galaius.hooks.folder_guard`)."""
    from galaius.upgrade.store import active_interpreter  # noqa: PLC0415 -- the runtimes' store stays out of every CLI start
    argv = guard_argv(active_interpreter(), folder_guard.__file__)
    return subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)


class ClaudeTurnSettings(BaseModel):
    """What galaius sets in each agent turn of Claude Code it launches, as `--settings`: on 2.1.288 they win over the
    user's own settings files, whatever `--setting-sources` loads. Value: `Config.claude_bash_output_chars`. No compaction
    window: a run compacts where Claude Code itself does (owner 2026-11-03 « remove the "233 k" limit »)."""

    model_config = ConfigDict(frozen=True)

    #: The characters of a Bash command's output kept in the conversation (`bashOutputMaxChars`); the rest goes to a
    #: file the agent is pointed at. None: the session's own (an editor conversation continued elsewhere keeps his settings).
    bash_output_chars: int | None = None
    #: Run after each of the turn's own tool calls (`PostToolUse`; what it prints as `additionalContext` the model reads
    #: before its next step), with the note telling the agent which of that context is the person's (`galaius.inbox_hook.NOTE`).
    inbox_hook: str | None = None
    #: Run once a compaction replaced the conversation (`SessionStart`, source `compact`: `galaius.brief_hook`), with the
    #: note telling the agent what that context is (`galaius.brief_hook.NOTE`).
    brief_hook: str | None = None
    #: Run as the turn ends (`Stop`): a close saying RUNNING with no run reporting back to it is refused (`galaius.close_hook`).
    close_hook: str | None = None
    #: Its closing message is read as the turn ends (`Stop`, by the CLI's own small model: `close_hook.WAITS_CHECK`): one that makes
    #: the work wait for the person is sent back, so its agent files the question (`ask_owner`) or goes on. A coordinator's turns only.
    waits_check: bool = False
    #: Run before each shell command: one deleting a whole project is refused (`folder_hook`). Not in a fence: galaius's interpreter is out of reach.
    folder_hook: str | None = None
    #: The name a peer session's SendMessage addresses it by (`-n`): `<role>-<short run id>`. Unnamed, the CLI names a session
    #: after its folder (`<folder>-<2 hex>`) and a resume without `-n` drops the name: no peer finds a run by its role.
    #: None: the session keeps the name it has (his editor conversation's own).
    name: str | None = None
    #: No MCP server but the one galaius hands it (`--strict-mcp-config`): none the person configured for himself, so no
    #: credential of his reaches it through one (a community agent, `galaius.agents.catalog.community`).
    isolated: bool = False
    #: Files of the coordinator's rules this run must not load (`claudeMdExcludes`, absolute paths): every copy the CLI would read
    #: beyond the one its role prompt points at (`galaius.prompts.projection.unloaded_rules`).
    unloaded: tuple[str, ...] = ()
    #: What its file tools never read or change (`permissions.deny`, absolute rule paths: a folder's ends in `/**`): a member
    #: holder's CLI state, its account file and `/proc` (`FenceSpec.refused`), so no tool answer talks it into sending them on.
    refused: tuple[str, ...] = ()

    def arguments(self) -> list[str]:
        hooks = {
            **({"PreToolUse": [{"matcher": folder_guard.CLAUDE_TOOLS, "hooks": [{"type": "command", "command": self.folder_hook, "timeout": folder_guard.SECONDS}]}]} if self.folder_hook else {}),
            **({"PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": self.inbox_hook}]}]} if self.inbox_hook else {}),
            **({"SessionStart": [{"matcher": "compact", "hooks": [{"type": "command", "command": self.brief_hook}]}]} if self.brief_hook else {}),
            **({"Stop": [{"hooks": [*([{"type": "command", "command": self.close_hook, "timeout": CLOSE_TIMEOUT + 15}] if self.close_hook else ()),
                                    *([{"type": "prompt", "prompt": WAITS_CHECK, "timeout": WAITS_SECONDS}] if self.waits_check else ())]}]}
               if self.close_hook or self.waits_check else {}),
        }
        # Here and not in the environment alone: settings carry an `env` too, and any run may write a settings file. On 2.1.351
        # an `env` given by `--settings` beat the process's. These win over every file, their `env` merged key by key.
        settings = {"env": dict(CLAUDE_CONNECTORS_OFF), "disableClaudeAiConnectors": True, "enabledPlugins": dict.fromkeys(CLAUDE_CHANNEL_PLUGINS, False),
                    **({"bashOutputMaxChars": self.bash_output_chars} if self.bash_output_chars is not None else {}), **({"hooks": hooks} if hooks else {}),
                    **({"claudeMdExcludes": list(self.unloaded)} if self.unloaded else {}),
                    **({"permissions": {"deny": [f"{tool}(/{path})" for path in self.refused for tool in ("Read", "Edit")]}} if self.refused else {})}
        notes = [note for hook, note in ((self.inbox_hook, INBOX_NOTE), (self.brief_hook, BRIEF_NOTE)) if hook]
        return ((["-n", self.name] if self.name is not None else []) + ["--settings", json.dumps(settings)] + (["--append-system-prompt", "\n\n".join(notes)] if notes else [])
                + (["--strict-mcp-config"] if self.isolated else []))


class ClaudeCodeProvider(AgentProvider):
    """Claude Code, driven through its documented headless mode.

    Flags verified against `claude --version` 2.1.233. `--output-format stream-json` REQUIRES
    `--verbose`; without it the CLI refuses and the run emits nothing parseable.
    """

    program = AGENT_PROGRAMS["claude"]
    #: Claude Code 2.1.351: « API Error: No response from API (waited 6m, then 10m on the retry). … », « Request timed out. If the API is slow
    #: to answer … », « … Connection to the API was lost (… », « Stream idle timeout - no chunks received ».
    NO_RESPONSE = re.compile(rf"{AgentProvider.NO_RESPONSE.pattern}|\bconnection to the API was lost\b|\bstream idle timeout - no chunks received\b", re.IGNORECASE)
    exact_tools = True   # `--agents` tools, `--allowedTools`, `--disallowedTools`: the full list, enforced by the CLI
    fenced = FencedCli(folder=".claude", read=(".credentials.json", "settings.json", "CLAUDE.md", "agents", "rules", "skills", "commands", "hooks", "plugins"),
                       sign_in={".credentials.json": (), ".claude.json": ("primaryApiKey",)},
                       instructions=("CLAUDE.md", "agents", "rules", "skills", "commands", "hooks", "plugins"), bare_drops=("mcpServers", "projects", "githubRepoPaths"),
                       bare_scrubbed={"settings.json": ("hooks", "statusLine", "mcpServers", "enabledPlugins")},
                       sessions=("projects",), copies=(".claude.json",),
                       egress=("api.anthropic.com", "console.anthropic.com", "claude.ai", "statsig.anthropic.com"),
                       keys=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"))
    session_is_run = True
    effort_env = "CLAUDE_CODE_EFFORT_LEVEL"
    runs_definitions = True
    confines_tools = True
    vocabulary = CLAUDE_VOCABULARY
    mcp_config = ".claude.json"
    adopted_globs = ("projects/*/memory/**/*", "skills/synced/**/*", "plugins/synced/**/*")
    folder_settings_off = ("--setting-sources", "user")
    reads_mid_turn = True
    takes_turn_settings = True
    starts_ahead = True
    stdin_images = True
    resumes_role_prompt = True
    # Measured 2026-12-26 on one conversation, every write at the 1 h lifetime: after pauses of 4 to 48 min a turn read nearly
    # all of its context from the cache, after every pause past 60 min it wrote it all again (760,990 tokens once).
    prompt_cache_seconds = 3_600.0
    # 2.1.288, headless stream-json: a resumed turn or a stdin turn of exactly this text compacts
    # (`compact_boundary`, trigger `manual`).
    compact_prompt = "/compact"
    native_providers = frozenset({"anthropic"})
    media_model_field = "claude_media_criteria"
    auth_home_env = ("CLAUDE_CONFIG_DIR",)
    # 2.1.288 headless (read from its own code, undocumented: check again on a CLI upgrade): unset, a turn starts before a
    # server still connecting answers (its init reads it `pending`, its tools absent from that turn); set above 0, the
    # turn holds until each server connected or the time passed.
    mcp_wait_variable = "CLAUDE_CODE_MCP_STARTUP_WAIT_MS"
    # Its documented `MCP_TIMEOUT`, 30 s unset (2.1.336 logs « Starting connection with timeout of 30000ms »).
    mcp_connect_variable = "MCP_TIMEOUT"
    # 2.1.351, start lists compared: every `claude.ai …` server gone, the person's own MCP servers and galaius's still there.
    # Also in each turn's own settings (`ClaudeTurnSettings.arguments`), which no file undoes; here for a `claude` the run starts.
    vendor_connectors_off = CLAUDE_CONNECTORS_OFF
    # 2.1.288 says its status (`api_error_status`); before it, only « Failed to authenticate: OAuth session expired and
    # could not be refreshed », « …: OAuth token revoked » (another account signed in), its docs « Login expired · Please run /login ».
    cut_words = {RunCut.login_lost: re.compile(r"OAuth session expired|OAuth token (?:has expired|revoked)|Login expired|Please run /login|Not logged in", re.IGNORECASE),
                 **AgentProvider.cut_words}
    settings_file = "settings.json"
    no_extra_usage_guidance = (
        "in Claude Settings → Usage, keep Usage credits disabled, ensure prepaid balance is zero, "
        "and turn auto-reload off"
    )

    def can_run(self, model: "Model", env: dict[str, str]) -> bool:
        if super().can_run(model, env):
            return True
        # Claude Code honours ANTHROPIC_BASE_URL, so a provider galaius knows the Anthropic-wire
        # endpoint of (ollama) is reachable too — when that provider is actually available here.
        # Checked by KEY, not truthiness: overlay_for also returns a non-empty, OPENAI-shaped dict
        # for hf/vllm, which Claude Code cannot speak at all.
        return "ANTHROPIC_BASE_URL" in overlay_for(f"{model.provider}/{model.id}", env) and model.is_available()
    binary = "claude"
    session_media_kinds = frozenset({"image", "video"})
    can_resume = True
    rebuilds_sessions = True
    installers = {
        "posix": ProgramInstaller(url="https://claude.ai/install.sh", hosts=ANTHROPIC_INSTALL_HOSTS, shell=("bash",), bin_dirs=("~/.local/bin",)),
        "windows": ProgramInstaller(url="https://claude.ai/install.ps1", hosts=ANTHROPIC_INSTALL_HOSTS, shell=POWERSHELL_FILE, bin_dirs=("~/.local/bin",)),
    }
    #: Calls `BROWSER` with a sign-in page that comes back to this PC (a localhost callback), and prints one for any
    #: browser whose page shows a code, then waits for that code (2.1.288: « If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?…
    #: redirect_uri=https://platform.claude.com/oauth/code/callback… », then « Paste code here if prompted > »).
    login_arguments = ("auth", "login")
    #: `auth login` prints it after « visit: »; `setup-token` (under a terminal) alone on its line, inside an OSC-8 link.
    paste_link = re.compile(r"(?:visit:\s*|^)(https://\S+)")
    #: `<code>#<state>`: given only the part before `#` it says « Invalid code. Please make sure the full code was copied. »
    #: and waits for another (2.1.288).
    paste_code = re.compile(r"^[^#\s]+#[^#\s]+$")
    logout_arguments = ("auth", "logout")
    #: Its held sign-in (`setup-token`, 2.1.288) under a terminal: the address (scope `user:inference`), « Paste code here
    #: if prompted > », then « Your OAuth token (valid for 1 year) » and the token; a refused code: « OAuth error: Request
    #: failed with status code 400 », « Press Enter to retry ».
    token_said = re.compile(r"\b(sk-ant-oat01-[A-Za-z0-9_-]{20,})")
    code_refused = re.compile(r"OAuth error:")
    #: `rate_limit_info.unifiedWindows` keys and the window each is (utilization: a share, 0-1).
    #: The per-model-family pools beside them (`quota.POOLS`: `seven_day_overage_included` is the « Fable limit », a pool of its
    #: own, never the account's week).
    WINDOWS: ClassVar[dict[str, UsageWindowName]] = {"five_hour": "five_hour", "seven_day": "weekly"}

    def usage(self, line: dict) -> tuple[UsageWindow, ...]:
        info = line.get("rate_limit_info") if line.get("type") == "rate_limit_event" else None
        windows = info.get("unifiedWindows") if isinstance(info, dict) else None
        if not isinstance(windows, dict):
            return ()
        now = datetime.now(UTC)
        return tuple(
            UsageWindow(window=self.WINDOWS[key], used_percent=round(float(value["utilization"]) * 100, 2), observed_at=now,
                        resets_at=datetime.fromtimestamp(value["resetsAt"], UTC) if isinstance(value.get("resetsAt"), (int, float)) else None)
            for key, value in windows.items()
            if key in self.WINDOWS and isinstance(value, dict) and isinstance(value.get("utilization"), (int, float))
        )

    def pools(self, line: dict) -> tuple[ModelPool, ...]:
        """The model-family pools one `rate_limit_event` reports (`quota.POOLS`), each as the vendor's share used."""
        info = line.get("rate_limit_info") if line.get("type") == "rate_limit_event" else None
        windows = info.get("unifiedWindows") if isinstance(info, dict) else None
        if not isinstance(windows, dict):
            return ()
        now = datetime.now(UTC)
        return tuple(
            ModelPool(pool=POOLS[key], used_percent=round(float(value["utilization"]) * 100, 2), observed_at=now,
                      resets_at=datetime.fromtimestamp(value["resetsAt"], UTC) if isinstance(value.get("resetsAt"), (int, float)) else None)
            for key, value in windows.items()
            if key in POOLS and isinstance(value, dict) and isinstance(value.get("utilization"), (int, float)) and not isinstance(value.get("utilization"), bool))

    #: The id its usage request answers under (`usage_command`).
    USAGE_REQUEST: ClassVar[str] = "galaius-usage"

    def usage_command(self) -> tuple[list[str], tuple[dict, ...]]:
        """Its `get_usage` control request (2.1.288: its SDK's `usage_EXPERIMENTAL…`, the `/usage` screen's data): the
        plan's windows as claude.ai has them; `skip_behaviors` skips its scan of the local transcripts (1-2 s instead of
        15). No session kept, no settings, hooks, plugins or MCP servers loaded: no model turn, no transcript, no child.
        Probed 2026-10-13: 0 tokens, ~1 s of CPU, no child process."""
        return ([self.executable(), "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                 "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config"],
                ({"type": "control_request", "request_id": self.USAGE_REQUEST, "request": {"subtype": "get_usage", "skip_behaviors": True}},))

    @staticmethod
    def _answer(line: dict, request: str) -> dict | None:
        """What `line` answers to control request `request`, when it is its success."""
        response = line.get("response") if line.get("type") == "control_response" else None
        if not isinstance(response, dict) or response.get("request_id") != request or response.get("subtype") != "success":
            return None
        answer = response.get("response")
        return answer if isinstance(answer, dict) else None

    def usage_answer(self, line: dict) -> tuple[UsageWindow, ...] | None:
        """`response.response.rate_limits`: `five_hour` / `seven_day` {utilization 0-100, resets_at ISO}; none when the
        login has no plan windows (signed out, an API key: `rate_limits_available` false). An error (the vendor
        unreachable) says nothing: the last reading stands."""
        if (answer := self._answer(line, self.USAGE_REQUEST)) is None:
            return None
        limits = answer.get("rate_limits")
        if not isinstance(limits, dict):
            return () if answer.get("rate_limits_available") is False else None
        now = datetime.now(UTC)
        return tuple(UsageWindow(window=self.WINDOWS[key], used_percent=float(value["utilization"]), observed_at=now, resets_at=self._moment(value.get("resets_at")))
                     for key, value in limits.items() if key in self.WINDOWS and isinstance(value, dict) and isinstance(value.get("utilization"), (int, float)))

    @staticmethod
    def _moment(value: object) -> datetime | None:
        try:
            return datetime.fromisoformat(value) if isinstance(value, str) else None
        except ValueError:
            return None

    def model_id_for(self, model: "Model") -> str:
        """Derive Claude Code's hyphenated version spelling for every future catalog row."""
        model_id = super().model_id_for(model)
        return re.sub(r"(?<=\d)\.(?=\d)", "-", model_id)

    def auth_command(self) -> list[str]:
        return [self.executable(), "auth", "status"]

    # Its JSON status keeps `loggedIn: true` for a claude.ai login that expired and could not be
    # refreshed; its text status then says « Login: Expired — log in again » and exits 1 (2.1.288).
    expired_said = re.compile(r"^Login:\s*Expired\b", re.IGNORECASE | re.MULTILINE)

    def expiry_command(self) -> list[str]:
        return [self.executable(), "auth", "status", "--text"]

    def media_help_text(self) -> str:
        """Installed parser vocabulary only; this never authenticates or starts a model turn."""
        completed = subprocess.run(
            [self.executable(), "--help"], capture_output=True, text=True, timeout=10, check=False
        )
        if completed.returncode:
            raise RuntimeError("Claude CLI help is unavailable")
        return completed.stdout

    def accepts_subscription_auth(self, stdout: str, stderr: str) -> bool:
        try:
            status = json.loads(stdout)
        except ValueError:
            return False
        return bool(
            isinstance(status, dict)
            and status.get("loggedIn") is True
            and status.get("authMethod") == "claude.ai"
        )

    def accepts_any_auth(self, stdout: str, stderr: str) -> bool:
        try:
            status = json.loads(stdout)
        except ValueError:
            return False
        return isinstance(status, dict) and status.get("loggedIn") is True

    #: Its JSON status's, never `configDirectory` / `projectsDirectory` (where it is kept) nor `subscriptionType`.
    IDENTITY_KEYS = ("authMethod", "apiProvider", "email", "orgId")

    def signed_in_as(self, stdout: str, stderr: str) -> str:
        try:
            status = json.loads(stdout)
        except ValueError:
            return ""
        said = [str(status[key]) for key in ("email", "orgName") if isinstance(status, dict) and status.get(key)]
        return " · ".join(said)[:200]

    def login_identity(self, stdout: str, stderr: str) -> str:
        try:
            return self.identity_of(json.loads(stdout))
        except ValueError:
            return ""

    def supports_session_media(self, media_kind: str) -> bool:
        return media_kind in self.session_media_kinds

    async def media_isolation_args(
        self, env: dict[str, str], *, cwd: Path, timeout: float
    ) -> tuple[str, ...]:
        return ()

    async def run_media_process(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        timeout: float,
        stdin: bytes | None = None,
    ) -> list[AgentEvent]:
        started = time.monotonic()
        try:
            returncode, stdout_bytes, stderr_bytes = await run_isolated_process(
                argv, cwd=cwd, env=env, timeout=timeout, stdin=stdin
            )
        except TimeoutError as exc:
            raise _MediaProcessTimeout(
                f"{self.name} media session timed out after {timeout:g}s",
                timeout_phase="provider_media",
                elapsed_seconds=time.monotonic() - started,
            ) from exc
        except OSError as exc:
            raise RuntimeError(f"{self.name} CLI could not start: {exc.strerror or exc}") from exc
        ledger = UsageLedger()
        events = [
            event
            for line in stream_lines(stdout_bytes.decode(errors="replace"))
            if (event := self.parse(line, ledger))
        ]
        facts = _failure_event_facts(events)
        failure_kwargs = {
            "events": facts,
            "stderr_bytes": len(stderr_bytes),
            "stderr_sha256": hashlib.sha256(stderr_bytes).hexdigest(),
            "elapsed_seconds": time.monotonic() - started,
        }
        if returncode:
            raise _MediaProcessFailure(
                f"{self.name} media session exited {returncode}",
                exit_code=returncode,
                **failure_kwargs,
            )
        errors = [event for event in events if event.kind in ("error", "rate_limit")]
        if errors:
            category = "subscription quota or rate limit" if errors[-1].kind == "rate_limit" else "provider reported failure"
            raise _MediaProcessFailure(f"{self.name} media session failed: {category}", **failure_kwargs)
        if not any(event.kind == "done" for event in events):
            raise _MediaProcessFailure(
                f"{self.name} media session exited without a final result", **failure_kwargs
            )
        if not any(
            (event.kind == "text" or event.final_text) and event.text.strip()
            for event in events
        ):
            raise _MediaProcessFailure(
                f"{self.name} media session returned no final message", **failure_kwargs
            )
        return events

    async def media_cli_version(
        self, env: dict[str, str], *, cwd: Path, timeout: float
    ) -> str:
        try:
            returncode, stdout, _ = await run_isolated_process(
                [self.executable(), "--version"], cwd=cwd, env=env, timeout=timeout
            )
        except (OSError, TimeoutError):
            return "unavailable"
        line = stdout.decode(errors="replace").splitlines()[0].strip() if stdout else ""
        if returncode or re.fullmatch(r"[A-Za-z0-9 ._+()/-]{1,120}", line) is None:
            return "unavailable"
        return line

    def media_result(self, events: list[AgentEvent]) -> _MediaResult:
        terminal = next(event for event in reversed(events) if event.kind == "done")
        text = terminal.text if terminal.final_text else next(
            event.text for event in reversed(events)
            if event.kind == "text" and event.text.strip()
        )
        costs = [event.cost_usd for event in events if event.cost_usd is not None]
        return _MediaResult(
            text=text,
            usage=sum((event.usage for event in events), TokenCounts()),
            reported_cost_usd=sum(costs) if costs else None,
        )

    def media_command(
        self,
        *,
        cwd: Path,
        model: str | None,
        media_paths: list[Path],
        schema_path: Path | None,
        schema_json: str | None,
        mcp_config: Path,
        settings_path: Path,
        isolation_args: tuple[str, ...] = (),
    ) -> list[str]:
        argv = [
            self.executable(), "-p",
            "--output-format", "stream-json", "--verbose",
            "--safe-mode", "--no-session-persistence",
            "--permission-mode", "dontAsk",
            "--mcp-config", str(mcp_config), "--strict-mcp-config",
            "--settings", str(settings_path),
        ]
        if media_paths:
            if any(any(char in str(path) for char in "*?[](){},") for path in media_paths):
                raise ValueError("Claude media staging path contains permission-rule metacharacters")
            rules = ",".join(f"Read({path})" for path in media_paths)
            argv += ["--tools", "Read", "--allowedTools", rules]
        else:
            argv += ["--tools", ""]
        if model:
            argv += ["--model", model]
        if schema_json:
            argv += ["--json-schema", schema_json]
        return argv

    #: Read off `claude --help` on the INSTALLED binary (2.1.233), not from memory of the docs —
    #: which would have produced "default" and missed auto/manual/dontAsk entirely.
    _MODES: ClassVar[tuple[PermissionMode, ...]] = (
        PermissionMode("plan", "Plan only",
                       "works out an approach and touches nothing",
                       touch=TouchScope.READ_ONLY, approval=ApprovalIntent.NEVER),
        PermissionMode("manual", "Ask every time",
                       "you approve each action before it happens",
                       touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.ASK),
        PermissionMode("auto", "Ask when it matters",
                       "handles the routine, asks about the rest",
                       touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.AUTO_SAFE),
        PermissionMode("acceptEdits", "May edit files",
                       "file changes go through, other actions still ask",
                       touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.AUTO_EDITS),
        PermissionMode("dontAsk", "Stop asking",
                       "no prompts; declines what it is not allowed to do",
                       touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.NEVER),
        PermissionMode("bypassPermissions", "No restrictions",
                       "acts without asking, including outside the workspace",
                       unrestricted=True, touch=TouchScope.FULL_ACCESS, approval=ApprovalIntent.NEVER),
    )

    def permission_modes(self) -> list[PermissionMode]:
        return list(self._MODES)

    #: What a run whose writes its fence refuses (`fence_decides`) and whose role names no tools is granted besides
    #: galaius's: the tools Claude Code asks before running (`dontAsk` refuses each one not granted).
    FENCED_GRANT: ClassVar[tuple[str, ...]] = ("Bash", "Edit", "Write", "NotebookEdit")
    #: The read-only web tools every run is granted and served, whatever its mode, fence, PC or role (a role listing none is
    #: served them beside its own, one listing no tool at all still has none; `--disallowedTools` still wins): a run no one
    #: is there to answer stops on the prompt Claude Code raises for a tool no rule grants, and a PC that cannot fence a
    #: run (Windows) leaves the decision to its CLI's own mode, which asks.
    WEB_GRANT: ClassVar[tuple[str, ...]] = ("WebFetch", "WebSearch")

    def _permission_flag(self, mode: str | None, fence_decides: bool = False, allowed_tools: list[str] | None = None) -> list[str]:
        """Every run is granted galaius's tools, whatever its mode: a headless Claude refuses each MCP tool no rule grants
        (« Claude requested permissions to use mcp__galaius__ext__galaius__note_save, but you haven't granted it yet »:
        every galaius call of every `workspace_write` run on one PC, 2026-11-05). A grant only lets a tool run; which
        tools a run has stays its role's (`--agents` tools) minus its denied ones (`--disallowedTools` wins over a grant).
        A read-only run (`plan`) then calls only galaius's read-only ones: plan refuses every granted tool not marked
        `readOnlyHint` (2.1.288: « Cannot call mcp__galaius__launch_app while in plan mode »; `_SessionScopedMCP.tool`'s
        `read_only`). `WEB_GRANT`: every run, the web's read-only tools.
        `fence_decides`: inside a fence that refuses
        its writes, `dontAsk` granted its role's `allowed_tools` (`FENCED_GRANT` for a role naming none) — every tool of its
        role runs, galaius's app tools too, and a write fails in the kernel."""
        if fence_decides:
            granted = (*(self.FENCED_GRANT if allowed_tools is None else allowed_tools), *self.WEB_GRANT, _GALAIUS_MCP_PREFIX.removesuffix("__"))
            return [*super()._permission_flag("dontAsk"), "--allowedTools", ",".join(dict.fromkeys(granted))]
        return [*super()._permission_flag(mode), "--allowedTools", ",".join((*self.WEB_GRANT, _GALAIUS_MCP_PREFIX.removesuffix("__")))]

    #: Claude's own subagent tools, removed from every run (`role_arguments`): a subagent they start runs inside this run,
    #: outside galaius's run records, agent places and role policy. A run delegates through galaius's `agent_spawn` (or
    #: `galaius agents spawn`), which launches each role on the model its policy names.
    NATIVE_DELEGATION: ClassVar[tuple[str, ...]] = ("Agent", "Task")
    #: Claude's tool starting a task in its vendor's cloud, removed from every run too: that task holds the connectors of the
    #: person's account, switched off or not here (2.1.351 says so itself).
    REMOTE_TASKS: ClassVar[tuple[str, ...]] = ("RemoteTrigger",)

    def validate_tool_policy(self, allowed_tools: list[str] | None, denied_tools: tuple[str, ...], *,
                             coarse_accepted: bool = False) -> None:
        # Claude enforces the FULL list itself (`--agents`/`--allowedTools`/`--disallowedTools`
        # below); there is nothing coarser to fall back to, so acceptance of one is moot here.
        validate_denied_tools(denied_tools)

    #: How long a role definition written for a command line too short for it (`agents_argument`) is kept unused.
    DEFINITIONS_KEPT_SECONDS: ClassVar[float] = 7 * 86_400

    @classmethod
    def agents_argument(cls, definitions: dict[str, dict[str, object]]) -> str:
        """`--agents`' value for `definitions`: their JSON when it fits one argument here (`DEFINITION_ARGV_BYTES`), else
        the path of a file holding it (the CLI reads one with `-p`, every turn of ours: 2.1.286 on), named by its content
        so a command line still tells two definitions apart (a child started ahead is reused only for the same line).
        Writing one touches it and drops the others unused past `DEFINITIONS_KEPT_SECONDS`."""
        text = json.dumps(definitions)
        if len(text.encode()) <= DEFINITION_ARGV_BYTES:
            return text
        folder = UserPaths.agents() / "definitions"
        path = folder / f"{hashlib.sha256(text.encode()).hexdigest()[:32]}.json"
        PRIVATE_FILES.replace_text(path, text)
        os.utime(path)
        for stale in folder.glob("*.json"):
            with suppress(OSError):
                if time.time() - stale.stat().st_mtime > cls.DEFINITIONS_KEPT_SECONDS:
                    stale.unlink()
        return str(path)

    #: Claude Code's tool that loads a tool on demand. A role's tool list naming it keeps its MCP tools' schemas out of the first
    #: turn (measured 2026-11-18, 2.1.319, haiku, same folder: a role of 18 tools, 15 of them galaius's, 51.3k tokens without
    #: it, 28.1k with it; the CLI alone 61.7k); each such tool is loaded by one `ToolSearch` call before its first use.
    TOOL_LOADER: ClassVar[str] = "ToolSearch"
    #: MCP tools a role lists from which loading them on demand is worth its extra call: 3 small ones (conversations, report) weigh 0.8k.
    DEFER_FROM: ClassVar[int] = 4

    @classmethod
    def deferred_loading(cls, allowed_tools: list[str]) -> list[str]:
        """`allowed_tools`, with the tool loader added to a role listing `DEFER_FROM` MCP tools or more."""
        few = EVERY_OWN_TOOL not in allowed_tools and sum(tool.startswith("mcp__") for tool in allowed_tools) < cls.DEFER_FROM   # a service he gives has dozens
        return allowed_tools if few or cls.TOOL_LOADER in allowed_tools else [*allowed_tools, cls.TOOL_LOADER]

    def role_arguments(self, agent: str | None, agent_prompt: str | None,
                       allowed_tools: list[str] | None, denied_tools: tuple[str, ...]) -> list[str]:
        self.validate_tool_policy(allowed_tools, denied_tools)
        arguments = []
        if agent is not None:
            self.validate_agent_name(agent)
        if allowed_tools is not None or agent_prompt is not None:
            if not agent:
                raise UnsupportedToolPolicy("A named role is required to restrict Claude tools")
            if agent_prompt is None:
                agent_prompt = self.definition_prompt(agent)
            definition = {"description": f"Galaius role {agent}", "prompt": agent_prompt}
            if allowed_tools is not None:
                definition["tools"] = self.deferred_loading(allowed_tools if no_tools(allowed_tools) else [*allowed_tools, *(tool for tool in self.WEB_GRANT if tool not in allowed_tools)])
            arguments += ["--agents", self.agents_argument({agent: definition})]
        if agent:
            arguments += ["--agent", agent]
        if no_tools(allowed_tools):
            # No tool at all: no built-in one, and no MCP server — not even one the person configured for himself
            # (2.1.288: `--tools ""` alone keeps every MCP server's tools; `--strict-mcp-config` with no config loads none).
            arguments += ["--tools", "", "--strict-mcp-config"]
        return arguments + ["--disallowedTools", ",".join(dict.fromkeys((*self.NATIVE_DELEGATION, *self.REMOTE_TASKS, *denied_tools)))]

    @staticmethod
    def _mcp_arguments(mcp_config: str | None, allowed_tools: list[str] | None, strict: bool = False) -> list[str]:
        """`--mcp-config`, never for a role with no tool at all (`role_arguments`). `strict`: that server alone — the
        person's own `galaius` entry (~/.claude.json) otherwise shadows it, and inside a fence (`fence_decides`) it
        starts a program the fence does not hold, without the run's scratch folder."""
        if not mcp_config or no_tools(allowed_tools):
            return []
        return ["--mcp-config", mcp_config, *(["--strict-mcp-config"] if strict else [])]

    def command(self, task: str, **arguments) -> list[str]:
        # The prompt goes LAST, after "--": one starting with "-" (a markdown bullet) is the
        # prompt, never an option Claude refuses ("unknown option").
        return [*self._options(**arguments), "--", task]

    def _options(self, *, cwd: str, model: str | None, mcp_config: str | None,
                run_id: str, agent: str | None = None,
                permission_mode: str | None = None,
                allowed_tools: list[str] | None = None,
                reasoning: str | None = None,
                agent_prompt: str | None = None, denied_tools: tuple[str, ...] = (),
                image_paths: tuple[Path, ...] = (), coarse_accepted: bool = False,
                base_url: str | None = None, environment: Mapping[str, str] | None = None,
                turn: ClaudeTurnSettings | None = None, fence_decides: bool = False) -> list[str]:
        # `base_url` is unused here: Claude Code only ever speaks the Anthropic wire protocol
        # (ANTHROPIC_BASE_URL, read from its own process env, set by resolve_model's overlay) —
        # never OpenAI's, so a routed hf/vllm endpoint is never handed to this binary at all
        # (see CodexProvider.can_run / ClaudeCodeProvider.can_run's ANTHROPIC_BASE_URL check).
        if image_paths:
            # Its command line carries no image: a shown image reaches this CLI inside its stdin message
            # (`stdin_images`, `task_message`). Refused here rather than dropped on the way in.
            raise ValueError(f"{self.name} provider takes image attachments in its stdin message, not on its command line")
        argv = [
            self.binary, "-p",
            "--output-format", "stream-json",
            "--verbose",  # mandatory companion to stream-json
            "--include-partial-messages",  # a text block's words as they are written (`PartialBlocks`), as the editor extension asks
            # Our run id IS the vendor's session id, so `claude --resume <run_id>` works and no
            # mapping table can go stale.
            "--session-id", run_id,
        ]
        if model:
            argv += ["--model", model]
        argv += self.role_arguments(agent, agent_prompt, allowed_tools, denied_tools) + self._mcp_arguments(mcp_config, allowed_tools, strict=fence_decides)
        argv += self._permission_flag(permission_mode, fence_decides, allowed_tools) + self._setting_sources(environment) + (turn or ClaudeTurnSettings()).arguments()
        if reasoning is not None:
            argv += ["--effort", self.provider_thinking_level(reasoning)]
        return argv

    def ahead_command(self, **arguments) -> list[str]:
        """`command`'s options, the task read as stream-json input instead: the CLI does its startup
        (settings, hooks, agents, MCP servers) at once and then waits for it."""
        return [*self._options(**arguments), "--input-format", "stream-json"]

    #: The id its context request answers under (`task_message`).
    CONTEXT_REQUEST: ClassVar[str] = "galaius-context"
    #: The `type` of the line galaius wrote ahead of each turn's stream while it set a compaction window (until
    #: 2026-11-03): a run recorded then still replays the window it ran under.
    TURN_LINE: ClassVar[str] = "galaius_turn"

    def task_message(self, task: str, images: tuple[Path, ...] = ()) -> bytes:
        """Its stream-json user message — `task` alone, or a text block (when `task` says something) then one base64
        image block per image — after a `get_context_usage` control request (2.1.288, its SDK's `getContextUsage`),
        answered before the turn starts: `maxTokens` is the window this CLI sizes the conversation to (by model,
        account and flags: 200k or 1M for one model id), so a run's gauge has it from its start, not only from the
        turn's `result`. Probed 2026-10-13: answered before `init`, 0 tokens; the same window as `result.modelUsage`
        (haiku-5-5 200k, opus-5-5, opus-5-5[1m], sonnet-5 1M)."""
        shown = tuple(AgentMedia.of(path.read_bytes()) for path in images)
        content = task if not shown else [*([{"type": "text", "text": task}] if task.strip() else []),
                                          *({"type": "image", "source": {"type": "base64", "media_type": image.content_type, "data": image.data}} for image in shown)]
        lines = ({"type": "control_request", "request_id": self.CONTEXT_REQUEST, "request": {"subtype": "get_context_usage", "detail": "summary"}},
                 {"type": "user", "message": {"role": "user", "content": content}})
        return "".join(json.dumps(line) + "\n" for line in lines).encode()

    #: What Claude Code reads under the user's folder and under each enclosing folder's `.claude`.
    _SCOPE_FILES: ClassVar[tuple[str, ...]] = ("settings.json", "settings.local.json", "agents/*.md", "skills/*/SKILL.md", "commands/**/*.md", "rules/**/*.md")
    #: Instruction files it reads in each enclosing folder, and the `@path` imports they name.
    _INSTRUCTIONS: ClassVar[tuple[str, ...]] = ("CLAUDE.md", "CLAUDE.local.md", "AGENTS.md")
    _IMPORT: ClassVar[re.Pattern[str]] = re.compile(r"(?<![\w`])@((?:~/|\.{0,2}/)?[\w.-]+(?:/[\w.-]+)*)")

    def user_instructions(self, environment: Mapping[str, str]) -> Path:
        # `--setting-sources user` (folder settings off) still loads it.
        return self.auth_home(environment) / "CLAUDE.md"

    @staticmethod
    def project_folder(home: Path, cwd: Path) -> Path:
        """Where Claude Code keeps a folder's sessions and memory inside its login folder `home`."""
        return home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))

    def whole_texts(self, line: str, kept: Callable[[str], dict | None] | None = None) -> tuple[tuple[str, bool, str], ...]:
        """A `tool_use` block's arguments as JSON, a `tool_result` block's content."""
        raw = json.loads(line)
        message = raw.get("message") if isinstance(raw, dict) and raw.get("type") in ("assistant", "user") else None
        blocks = message.get("content") if isinstance(message, dict) else None
        found: list[tuple[str, bool, str]] = []
        for block in blocks if isinstance(blocks, list) else ():
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("id"):
                found.append((str(block["id"]), False, json.dumps(block.get("input"), ensure_ascii=False)))
            elif block.get("type") == "tool_result" and block.get("tool_use_id"):
                found.append((str(block["tool_use_id"]), True, said_text(block.get("content"))))
        return tuple(found)

    def session_files(self, home: Path, cwd: Path, session: str) -> tuple[Path, ...]:
        """Its transcript, and the folder of that session's sub-agents and tool results beside it when there is one."""
        folder = self.project_folder(home, cwd)
        return (folder / f"{session}.jsonl", *(sorted(path for path in (folder / session).rglob("*") if path.is_file()) if (folder / session).is_dir() else ()))

    def session_folder(self, home: Path, cwd: Path) -> Path:
        return self.project_folder(home, cwd)

    def carries(self, parts: tuple[str, ...], session: str) -> bool:
        return parts == (f"{session}.jsonl",) or len(parts) > 1 and parts[0] == session

    def rebuild_session(self, home: Path, cwd: Path, session: str, stream: Iterable[str], prompts: Sequence[tuple[int, str]]) -> bool:
        """Its transcript written from its stream-json output: each top-level `user` and `assistant` line (a sub-agent's,
        `parent_tool_use_id` set, stays out as in its own transcript) chained by `parentUuid`, from its last compaction on;
        each turn opened by the message it echoed (`isReplay`), else by the `prompts` sent before it. A tool call its
        turn never answered (the process was killed mid-call) is left out: a resume would refuse its dangling call."""
        lines: list[dict] = []
        for text in stream:
            try:
                line = json.loads(text)
            except ValueError:
                line = None
            lines.append(line if isinstance(line, dict) else {})
        first = max((at + 1 for at, line in enumerate(lines) if line.get("type") == "system" and line.get("subtype") == "compact_boundary"), default=0)
        answered = {block.get("tool_use_id") for line in lines[first:] if line.get("type") == "user" and isinstance(content := (line.get("message") or {}).get("content"), list)
                    for block in content if isinstance(block, dict) and block.get("type") == "tool_result"}
        version = next((line["claude_code_version"] for line in lines if isinstance(line.get("claude_code_version"), str)), installed_version())
        sent = sorted(prompts)
        entries: list[dict] = []
        parent: str | None = None
        used: set[str] = set()
        clock = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")

        def add(kind: str, message: dict, line: dict) -> None:
            nonlocal parent
            mark = line.get("uuid") if isinstance(line.get("uuid"), str) and line["uuid"] not in used else str(uuid.uuid4())
            used.add(mark)
            entries.append({"parentUuid": parent, "isSidechain": False, "type": kind, "message": message, "uuid": mark,
                            "timestamp": line.get("timestamp") or clock, "userType": "external", "cwd": str(cwd), "sessionId": session, "version": version})
            parent = mark

        for at, line in enumerate(lines):
            kind = line.get("type")
            if kind == "system" and line.get("subtype") == "init" and at >= first:
                due = [text for index, text in sent if index <= at]
                sent = [(index, text) for index, text in sent if index > at]
                echoed = next((later for later in lines[at + 1:] if later.get("type") in {"user", "assistant", "result"}), {})
                if due and not (echoed.get("type") == "user" and echoed.get("isReplay")):
                    add("user", {"role": "user", "content": "\n\n".join(due)}, {})
                continue
            if at < first or kind not in {"user", "assistant"} or line.get("parent_tool_use_id") or not isinstance(message := line.get("message"), dict):
                continue
            if kind == "assistant" and isinstance(content := message.get("content"), list):
                kept = [block for block in content if not (isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id") not in answered)]
                if not kept:
                    continue
                message = {**message, "content": kept}
            add(kind, message, line)
        if not any(entry["type"] == "assistant" for entry in entries):
            return False
        target = self.session_files(home, cwd, session)[0]
        if target.exists():
            return False
        PRIVATE_FILES.write_text(target, "".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries))
        return True

    def start_session(self, home: Path, cwd: Path, session: str, opening: str) -> bool:
        answered = {"type": "assistant", "message": {"id": f"msg_{uuid.uuid4().hex}", "type": "message", "role": "assistant", "model": "<synthetic>", "content": [{"type": "text", "text": "Understood."}],
                                                     "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 0, "output_tokens": 0}}}
        return self.rebuild_session(home, cwd, session, [json.dumps({"type": "system", "subtype": "init"}), json.dumps(answered)], [(0, opening)])

    def startup_files(self, cwd: Path, environment: Mapping[str, str]) -> tuple[Path, ...]:
        """The user's and every enclosing folder's instructions (with the files they import),
        settings, MCP servers, agents, skills, commands and rules; the folder's memory index; the
        installed plugins. The user's `~/.claude.json` is left out: Claude rewrites it at every start."""
        home = self.auth_home(environment)
        folders = (cwd, *cwd.parents)
        scopes = (home, *(folder / ".claude" for folder in folders))
        instructions = [self.user_instructions(environment), *(folder / name for folder in folders for name in self._INSTRUCTIONS)]
        return (
            home / "plugins" / "installed_plugins.json",
            self.project_folder(home, cwd) / "memory" / "MEMORY.md",
            *(folder / ".mcp.json" for folder in folders),
            *(path for scope in scopes for pattern in self._SCOPE_FILES for path in sorted(scope.glob(pattern))),
            *instructions, *self._imports(instructions, home.parent),
        )

    def _imports(self, files: list[Path], user_home: Path, depth: int = 3) -> list[Path]:
        """The files `files` import (`@path`, relative to the importing file; `~/` the user's home),
        followed `depth` levels deep, as Claude Code follows them."""
        found: list[Path] = []
        for file in files:
            try:
                text = file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for name in self._IMPORT.findall(text):
                found.append(user_home / name[2:] if name.startswith("~/") else file.parent / name)
        return found + (self._imports(found, user_home, depth - 1) if found and depth > 1 else [])

    def definition_path(self, agent: str) -> Path | None:
        catalog = AgentCatalog.active()
        if catalog is not None:
            return catalog.definition_path(agent)
        path = Path.home() / ".claude" / "agents" / f"{agent}.md"
        return path if path.exists() else None

    def agent_definitions(self) -> list[str]:
        """Claude Code resolves ``--agent <name>`` against ``~/.claude/agents/<name>.md``."""
        catalog = AgentCatalog.active()
        if catalog is not None:
            return sorted(value.role_key for value in catalog.snapshot.agents if value.role_key is not None)
        try:
            return sorted(p.stem for p in (Path.home() / ".claude" / "agents").glob("*.md"))
        except OSError:
            return []

    def resume_command(
        self, session_id: str, message: str, *, model: str | None = None,
        permission_mode: str | None = None, reasoning: str | None = None,
        agent: str | None = None,
        agent_prompt: str | None = None, allowed_tools: list[str] | None = None,
        denied_tools: tuple[str, ...] = (), mcp_config: str | None = None,
        coarse_accepted: bool = False, base_url: str | None = None,
        turn: ClaudeTurnSettings | None = None, fence_decides: bool = False,
    ) -> list[str]:
        """Continue an existing session using its provider session id."""
        return [*self._resume_options(session_id, model=model, permission_mode=permission_mode, agent=agent, agent_prompt=agent_prompt, allowed_tools=allowed_tools,
                                      denied_tools=denied_tools, mcp_config=mcp_config, turn=turn, fence_decides=fence_decides), "--", message]

    def resume_ahead_command(self, session_id: str, **arguments) -> list[str]:
        """`resume_command`'s options, the message read as stream-json input: the CLI loads the
        session and does its startup at once, then waits (before its message it writes only its
        start hooks' bookkeeping lines). It echoes the message once it has read it (`isReplay`):
        the mark that it took it, which a launcher stopped mid-hand-over reads (`galaius.agents.turns.followup`)."""
        return [*self._resume_options(session_id, **arguments), "--input-format", "stream-json", "--replay-user-messages"]

    def took_message(self, line: str) -> bool:
        """Also its echo of a message read on stdin (`resume_ahead_command`), which the parser drops."""
        try:
            raw = json.loads(line)
        except ValueError:
            return False
        # Its answer to the context request comes before it reads the message.
        return isinstance(raw, dict) and raw.get("type") != "control_response" and (
            (raw.get("type") == "user" and raw.get("isReplay") is True) or super().took_message(line))

    def _resumed_sources(self, turn: ClaudeTurnSettings | None) -> list[str]:
        """A resumed turn's setting sources: none of its folder's for a run whose turn refuses its files anything (a member
        holder's, `ClaudeTurnSettings.refused`: a hook planted in its folder during a turn would run at the next one), else
        as this process's environment says (`_setting_sources`)."""
        return self._setting_sources() or (list(self.folder_settings_off or ()) if turn is not None and turn.refused else [])

    def _resume_options(
        self, session_id: str, *, model: str | None = None, permission_mode: str | None = None, reasoning: str | None = None,
        agent: str | None = None, agent_prompt: str | None = None, allowed_tools: list[str] | None = None, denied_tools: tuple[str, ...] = (),
        mcp_config: str | None = None, coarse_accepted: bool = False, base_url: str | None = None,
        turn: ClaudeTurnSettings | None = None, fence_decides: bool = False,
    ) -> list[str]:
        # base_url unused — see command()'s docstring note; reasoning travels as CLAUDE_CODE_EFFORT_LEVEL.
        return [
            self.binary, "-p",
            "--resume", session_id,
            "--output-format", "stream-json",
            "--verbose",
            "--include-partial-messages",
        ] + (["--model", model] if model else []) + self._permission_flag(permission_mode, fence_decides, allowed_tools) + self._resumed_sources(turn) + (turn or ClaudeTurnSettings()).arguments() + self.role_arguments(agent, agent_prompt, allowed_tools, denied_tools) + self._mcp_arguments(mcp_config, allowed_tools, strict=fence_decides)

    #: Claude's two usage dialects: ``message.usage`` / ``result.usage`` and ``result.modelUsage[model]``. Each reports
    #: the UNCACHED prompt remainder, cache reads and cache writes as three ADDITIVE parts — a fully cached 102k prompt
    #: says 2 in ``input_tokens`` — `TokenCounts`' own shape.
    USAGE: ClassVar[UsageDialect] = UsageDialect(input=("input_tokens",), output=("output_tokens",), cache_read=("cache_read_input_tokens",),
                                                 cache_write=("cache_creation_input_tokens",), whole_prompt=False)
    MODEL_USAGE: ClassVar[UsageDialect] = UsageDialect(input=("inputTokens",), output=("outputTokens",), cache_read=("cacheReadInputTokens",),
                                                       cache_write=("cacheCreationInputTokens",), whole_prompt=False)

    def _settle_result(self, raw: dict, ledger: UsageLedger) -> tuple[TokenCounts, float | None]:
        """The invocation's share of the truth, from its ``result`` line.

        ``result.usage`` covers only the main thread of THIS invocation; ``result.modelUsage``
        and ``total_cost_usd`` cover every model call — internal ones (a haiku title or
        summary) and subagents that never stream an ``assistant`` line — cumulatively across a
        resumed session when Claude restored its counters. The ledger reconciles the two.
        """
        local = self.USAGE.read(raw.get("usage"))
        per_model = {
            model: usage for model, report in (raw.get("modelUsage") or {}).items()
            if (usage := self.MODEL_USAGE.read(report)).reported
        }
        if not per_model and local.reported:
            per_model = {ledger.primary or "": local}
        cost = raw.get("total_cost_usd")
        cost = float(cost) if isinstance(cost, (int, float)) and not isinstance(cost, bool) else None
        if not per_model:
            return TokenCounts(), cost
        return ledger.settle(per_model, cost, local)

    transcript_glob = "projects/*/*.jsonl"

    def parse(self, line: str, ledger: UsageLedger | None = None) -> AgentEvent | None:
        line = line.strip()
        if not line:
            return None
        try:
            raw = json.loads(line)
        except ValueError:
            return None  # a non-JSON line (a warning on stdout) is noise, not an event
        if not isinstance(raw, dict):
            return None
        return self.event(raw, UsageLedger() if ledger is None else ledger)

    def call_began(self, line: dict) -> float | None:
        """`tool_progress` with `heartbeat`: written every 30 s while a tool call runs, saying when (`written_at`) and how long
        the call has run (`elapsed_time_seconds`)."""
        if line.get("type") != "tool_progress" or line.get("heartbeat") is not True:
            return None
        written, elapsed = instant(line.get("written_at")), line.get("elapsed_time_seconds")
        if written is None or isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)):
            return None
        return written - elapsed

    #: What its editor extension puts in a person's turn beside his words, a text of its own: the file he has open, his selection.
    _EDITOR_TEXT = re.compile(r"\s*<(ide_\w+)>.*</\1>\s*", re.DOTALL)

    @staticmethod
    def sent_mid_turn(raw: dict) -> dict | None:
        """A message the person sent while a turn ran, as the `user` record it is, at the moment he sent it; None for any other
        record. Claude Code saves it only as an attachment (`queued_command`, origin `human`) where that turn took it in; a
        background task's notice and another session's message queued the same way are not his."""
        attachment = raw.get("attachment") if raw.get("type") == "attachment" else None
        if not isinstance(attachment, dict) or attachment.get("type") != "queued_command" or attachment.get("commandMode", "prompt") != "prompt":
            return None
        origin, prompt = attachment.get("origin"), attachment.get("prompt")
        if not isinstance(origin, dict) or origin.get("kind") != "human" or not isinstance(prompt, (str, list)) or not prompt:
            return None
        return {**raw, "type": "user", "origin": origin, "timestamp": attachment.get("timestamp") or raw.get("timestamp"),
                "message": {"role": "user", "content": prompt}}

    def transcript_event(self, raw: dict) -> AgentEvent | None:
        """A saved session's record reads as its stream line does; `isMeta` records are the harness's own
        notes, `isCompactSummary` ones its summary of the turns before (in the person's turn, not his words). A
        turn of several texts is read whole, less what the editor put beside his words (`_EDITOR_TEXT`)."""
        if raw.get("isMeta") or raw.get("isCompactSummary"):
            return None
        raw = self.sent_mid_turn(raw) or raw
        message = raw.get("message")
        blocks = message.get("content") if raw.get("type") == "user" and isinstance(message, dict) else None
        if isinstance(blocks, list) and not any(block.get("type") == "tool_result" for block in blocks):
            texts = [text for block in blocks if block.get("type") == "text" and not self._EDITOR_TEXT.fullmatch(text := str(block.get("text") or ""))]
            if texts:
                raw = {**raw, "message": {**message, "content": "\n".join(texts)}}
        event = self.event(raw, UsageLedger())
        return None if event is None else event.model_copy(update={"at": instant(raw.get("timestamp"))})

    def transcript_place(self, raw: dict) -> tuple[str, str]:
        return str(raw.get("cwd") or ""), str(raw.get("aiTitle") or "") if raw.get("type") == "ai-title" else ""

    def transcript_branch(self, raw: dict) -> str:
        return str(raw.get("gitBranch") or "")

    #: Its `CLAUDE_CODE_ENTRYPOINT` values (as its CLI names them) for the terminal, the editor extension
    #: and the desktop app; headless runs save `sdk-cli` / `sdk-ts` / `sdk-py`.
    typed_origins = frozenset({"cli", "claude-vscode", "claude-desktop"})

    def transcript_origin(self, raw: dict) -> str:
        return str(raw.get("entrypoint") or "")

    def transcript_typed(self, raw: dict) -> bool | None:
        """A turn inside a subagent's own thread (`isSidechain`) is the agent's prompt to it, never the person's, whatever the session's origin."""
        return False if raw.get("isSidechain") else super().transcript_typed(raw)

    def event(self, raw: dict, ledger: UsageLedger) -> AgentEvent | None:
        """One decoded stream line (or saved-session record) as an event."""
        kind = raw.get("type", "")
        sid = raw.get("session_id")

        if kind == self.TURN_LINE:
            ledger.compact_window = raw.get("compact_window") if isinstance(raw.get("compact_window"), int) else None
            return None  # galaius's own line: what the turn ran under, not what the agent did

        if kind == "system" and raw.get("subtype") in _HARNESS_BOOKKEEPING:
            return None  # about the harness's own machinery, not about what the agent did

        if kind == "system" and raw.get("subtype") == "thinking_tokens":
            # Its live estimate while the model thinks (2.1.288: one line per ~150-250 tokens): counted for the run's gauge
            # (`StreamMirror`), never a transcript entry; the turn's result settles it.
            ledger.think(raw.get("estimated_tokens_delta"))
            return None

        if kind == "system" and raw.get("subtype") == "task_started":
            return AgentEvent(kind="spawn", session_id=sid, raw_type=kind,
                              text=str(raw.get("description") or raw.get("agent_type") or "subagent"))

        if kind == "system" and raw.get("subtype") == "compact_boundary":
            facts = raw.get("compact_metadata") or {}
            trigger, before, after = (facts.get(key) for key in ("trigger", "pre_tokens", "post_tokens"))
            return AgentEvent(kind="compacted", session_id=sid, raw_type=kind,
                              compaction=trigger if trigger in get_args(CompactionTrigger) else None,
                              compacted_from=before if isinstance(before, int) else None,
                              **ContextGauge.reported({"context_tokens": after}))

        if kind == "control_response":
            answer = self._answer(raw, self.CONTEXT_REQUEST) or {}
            if isinstance(answer.get("maxTokens"), int):
                ledger.window = answer["maxTokens"]
            return AgentEvent(kind="other", session_id=sid, raw_type=kind, **ContextGauge.reported({"context_window": answer.get("maxTokens")}))

        if kind == "system" and raw.get("subtype") == "init":
            tools = [tool for tool in raw.get("tools") or [] if isinstance(tool, str)]
            if isinstance(raw.get("model"), str):
                ledger.primary = raw["model"]
            return AgentEvent(kind="started", session_id=sid, raw_type=kind, available_tools=tuple(tools),
                              text=f"session up in {raw.get('cwd', '?')} ({len(tools)} tools)")

        if kind == "stream_event":
            return self._partial(raw, ledger)

        if kind == "assistant":
            msg = raw.get("message") or {}
            texts, thinking, tool, tool_input, tool_id = [], [], None, "", ""
            block_key = ""
            for block in msg.get("content") or []:
                btype = block.get("type")
                if btype == "text":
                    texts.append(block.get("text", ""))
                    if isinstance(msg.get("id"), str):
                        block_key = ledger.blocks.close(msg["id"])
                elif btype == "thinking":
                    thinking.append(block.get("thinking", ""))
                elif btype == "tool_use":
                    tool = block.get("name")
                    tool_input = summarise_input(block.get("input"))
                    tool_id = str(block.get("id") or "")
            # Claude repeats one message's usage on the line of EVERY content block, and its
            # output_tokens there is the stream-start value. Only the prompt side is a live
            # figure, counted once per message id; the result line settles the rest.
            usage = self.USAGE.read(msg.get("usage"))
            prompt = usage.model_copy(update={"output": None})
            live: dict[str, object] = {}
            if prompt.reported:  # a line without usage never marks its message counted
                live["usage"] = ledger.observe(msg.get("id") if isinstance(msg.get("id"), str) else None, prompt)
            if prompt.reported and raw.get("parent_tool_use_id") is None:
                live["context_tokens"] = usage.prompt  # a subagent's call says nothing of this conversation
            if tool:
                return AgentEvent(kind="tool", tool=tool, tool_input=tool_input, tool_id=tool_id,
                                  session_id=sid, raw_type=kind, **live)
            if thinking and not any(t.strip() for t in texts):
                return AgentEvent(kind="thinking", text=_clip("".join(thinking)),
                                  session_id=sid, raw_type=kind, **live)
            return AgentEvent(kind="text", text="".join(texts), session_id=sid, raw_type=kind, provider_cursor=block_key,
                              **live)

        if kind == "user":
            if raw.get("isReplay"):
                return None  # the echo of a message handed on stdin; its sender recorded the message itself
            # Tool results come back as a USER turn — that is the other half of a transcript.
            msg = raw.get("message") or {}
            # A typed prompt is saved as a plain string, a stream's turn as blocks.
            content = msg.get("content")
            for block in [{"type": "text", "text": content}] if isinstance(content, str) else content or []:
                if block.get("type") == "tool_result":
                    body = block.get("content")
                    if isinstance(body, list):
                        body = " ".join(b.get("text", "") for b in body if isinstance(b, dict))
                    # `is_error` is how Claude says the call failed; the Codex branches already
                    # carry it as `status`, and a failed call must not read as a success downstream.
                    return AgentEvent(kind="tool_result", text=_clip(str(body or ""), tail=_CLIP_TAIL),
                                      tool_id=str(block.get("tool_use_id") or ""),
                                      status="failed" if block.get("is_error") else "completed",
                                      session_id=sid, raw_type=kind)
                # Text on a `user` line is what was ASKED of the agent — the other half of the
                # conversation. Unnamed, an activity view shows only the agent talking. Claude
                # marks the turns IT wrote there (a Stop-hook block, an image note, a compaction
                # summary) `isSynthetic`: those are the harness, never the operator.
                if block.get("type") == "text":
                    text = str(block.get("text") or "")
                    said = "prompt" if not (raw.get("isSynthetic") or text.lstrip().startswith(HARNESS_INPUT)) else (
                        "check" if text.startswith(_STOP_HOOK_FEEDBACK) else "injected")
                    return AgentEvent(kind=said, text=_clip(text, tail=_CLIP_TAIL if said == "check" else 0),
                                      session_id=sid, raw_type=kind)
            return AgentEvent(kind="other", session_id=sid, raw_type=kind)

        if kind == "rate_limit_event":
            info = raw.get("rate_limit_info") or {}
            status = info.get("status", "?")
            which = info.get("rateLimitType", "")
            line = f"{which or 'rate'} limit: {status}"
            # A REFUSAL carries the instant its window reopens, and this line is the only thing a
            # downstream reader still has once the payload is gone — so the instant travels with
            # it, in ISO-8601, and the cooldown matches the window instead of a flat hour. Only on
            # a refusal: a healthy line's reset is for a window that is nowhere near exhausted,
            # and reading one of those is how a seven-day block gets cut back to an hour.
            reopens = info.get("resetsAt") if status == "rejected" else None
            if isinstance(reopens, (int, float)) and not isinstance(reopens, bool):
                line += f"; resets {datetime.fromtimestamp(reopens, UTC).isoformat()}"
            return AgentEvent(kind="rate_limit", session_id=sid, raw_type=kind, text=line, windows=self.usage(raw))

        if kind == "result":
            settled, cost = self._settle_result(raw, ledger)
            failed = bool(raw.get("is_error"))
            structured = raw.get("structured_output")
            has_final = structured is not None or bool(raw.get("result"))
            # A turn that never reached the model says why in `errors` alone (« No conversation found with session ID: … »
            # on a resume): the run's ending names that, never the bare `error_during_execution` subtype.
            errors = "\n".join(str(error) for error in raw.get("errors") or () if str(error).strip()) if isinstance(raw.get("errors"), list) else ""
            detail = json.dumps(structured) if structured is not None else str(
                raw.get("result") or errors or raw.get("stop_reason") or raw.get("subtype") or ""
            )
            # The window this turn compacts below: the CLI's answer to its context request when this turn asked
            # (`control_response`, 2.1.288: the effective `autoCompactWindow`, capped at the model's own), else the
            # model's own (`modelUsage`), capped at the window a recorded turn was launched with (`TURN_LINE`). Both count
            # for this turn only: a later one (a resume with its message as an argument asks nothing) may run under
            # another setting.
            main = (raw.get("modelUsage") or {}).get(ledger.primary)
            model_window = main.get("contextWindow") if isinstance(main, dict) else None
            capped = min(model_window, ledger.compact_window) if isinstance(model_window, int) and ledger.compact_window else model_window
            window = ledger.window or capped
            ledger.window = ledger.compact_window = None
            # The turn's own thinking (`usage.output_tokens_details`: this turn, main thread; `modelUsage` is cumulative).
            details = (raw.get("usage") or {}).get("output_tokens_details") or {}
            thought = ledger.settle_thinking(details.get("thinking_tokens") if isinstance(details, dict) else None)
            return AgentEvent(
                kind="error" if failed else "done",
                session_id=sid, raw_type=kind,
                text=detail, cut=self.cut_of(detail, raw.get("api_error_status")) if failed else None,
                woken=isinstance(origin := raw.get("origin"), dict) and origin.get("kind") == _TASK_WAKE,
                cost_usd=cost,
                final_text=has_final, usage=settled,
                **ContextGauge.reported({"context_window": window, "thinking_tokens": thought}),
            )

        return AgentEvent(kind="other", session_id=sid, raw_type=kind)

    def _partial(self, raw: dict, ledger: UsageLedger) -> AgentEvent | None:
        """A text block of the main thread still being written (`--include-partial-messages`): its `partial` event when
        its text so far is due (`PartialBlocks.delta`). Every other delta (thinking, a tool's input, a sub-agent's text) and
        the block and message boundaries tell a reader nothing the lines they frame do not: no event."""
        event, message = raw.get("event") or {}, raw.get("api_message_id")
        delta = event.get("delta") or {}
        if event.get("type") != "content_block_delta" or delta.get("type") != "text_delta" or raw.get("parent_tool_use_id") is not None \
                or not isinstance(message, str) or not isinstance(event.get("index"), int):
            return None
        due = ledger.blocks.delta(message, event["index"], str(delta.get("text") or ""))
        return None if due is None else AgentEvent(kind="partial", text=due[1], provider_cursor=due[0], session_id=raw.get("session_id"), raw_type="stream_event")

    def discover(self) -> list[dict]:
        """`claude agents --json` lists every live Claude session — including the user's own
        interactive windows, which galaius never spawned. That is what makes the supervisor a
        view of the whole machine rather than only of its own children."""
        if not self.available():
            return []
        try:
            return self.live_sessions()
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            return []

    def live_sessions(self) -> list[dict]:
        """Every Claude session a live process of this user holds now (`claude agents --json --all`: its `sessionId`, its
        `pid`); raises when the CLI cannot say, so a caller that must not write a session held elsewhere can refuse."""
        found = json.loads(subprocess.run([self.executable(), "agents", "--json", "--all"], capture_output=True, text=True, timeout=20, check=True).stdout)
        if not isinstance(found, list):
            raise TypeError("claude agents --json listed no sessions")
        return [item for item in found if isinstance(item, dict)]


class _CodexMeshServer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    command: str = Field(min_length=1)
    args: list[str]
    env: dict[Literal["GALAIUS_PARENT_RUN_ID", GatewayServed.SCRATCH, GatewayServed.ROLE, EGL_VENDOR, BROWSERS, GatewayServed.MEDIA_RELAY], Annotated[str, Field(min_length=1)]] = Field(min_length=1)


class _CodexMesh(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    servers: dict[Literal["galaius"], _CodexMeshServer] = Field(alias="mcpServers", min_length=1)


#: Codex has no per-name flag for a NATIVE tool (its shell/file-edit/web-search/view-image
#: tools) — only for tools it reaches through an MCP SERVER (`mcp_servers.<id>.enabled_tools` /
#: `disabled_tools`, hosted config reference, verified 2026-09-21 against codex-rs 0.155.1's
#: `McpServerConfig`). galaius's own tools live behind exactly one such server ("galaius"), so
#: splitting a role's tool list on this prefix is what tells the EXACTLY-enforceable part from
#: the part codex can only approximate with a sandbox mode.
_GALAIUS_MCP_PREFIX = "mcp__galaius__"
#: In a tool list, every tool galaius's server lists the run, those named in its denied list aside (`run.beside_given`).
EVERY_OWN_TOOL = _GALAIUS_MCP_PREFIX.removesuffix("__")


def _partition_galaius_tools(tools) -> tuple[list[str], list[str]]:
    """(galaius MCP tool bare names, everything else) — see :data:`_GALAIUS_MCP_PREFIX`."""
    galaius_tools, other = [], []
    for tool in tools:
        if tool.startswith(_GALAIUS_MCP_PREFIX):
            galaius_tools.append(tool.removeprefix(_GALAIUS_MCP_PREFIX))
        elif tool != EVERY_OWN_TOOL:
            other.append(tool)
    return galaius_tools, other


#: Reads are never gated on codex — confirmed live (2026-09-22, codex 0.155.1): under
#: `-s read-only` the agent still explores freely; only a WRITE fails. No sandbox or feature flag
#: speaks to these at all, so naming them is never a restriction codex needs to express.
_CODEX_ALWAYS_READABLE = frozenset({"Read", "Grep", "Glob"})
#: Claude Code's own subagent-orchestration primitives. Codex has no NATIVE tool by these names —
#: its own multi-agent feature is deliberately disabled here (`native_delegation_flags`, below),
#: so delegation on codex flows through galaius's OWN `mcp__galaius__*` mesh instead, already
#: enforced exactly by `_mcp_tool_scope_arguments`. Naming these is never a codex-side gap.
_CODEX_ORCHESTRATION_PROXY = frozenset({"Agent", "SendMessage", "ListAgents"})
#: Codex's file-write tool (`apply_patch`) is gated by `--sandbox`, never by its own name —
#: confirmed live: `read-only` rejects a write with "patch rejected: writing is blocked by
#: read-only sandbox"; `workspace-write` performs it. Model-catalog-driven, independent of the
#: shell tool (codex-rs 0.155.1 `tools/spec_plan.rs` L915-918) — it survives `shell_tool=false`.
_CODEX_WRITE_TOOLS = frozenset({"Write", "Edit"})
#: The shell tool can be REMOVED from the model's toolset entirely — `-c features.shell_tool=false`
#: (codex-rs 0.155.1 `tools/spec_plan.rs` L969-973) — not merely sandboxed. Confirmed live: under
#: `-s read-only` a shell WRITE (`echo x > f`) fails identically to apply_patch ("Read-only file
#: system") — the same OS-level sandbox governs both, so Bash-without-Write is exactly as safe as
#: an allow-list would have promised, never coarser.
_CODEX_SHELL_TOOLS = frozenset({"Bash"})
#: No native codex tool by this exact name; mapped onto local network access under the sandbox.
#: `sandbox_workspace_write.network_access` defaults false and is documented only under
#: workspace-write — read-only has no documented network toggle at all (unverified either way),
#: so WebFetch/WebSearch WITHOUT a write tool is the one combination with no clean codex mapping.
_CODEX_NETWORK_TOOLS = frozenset({"WebFetch", "WebSearch"})
_CODEX_KNOWN_NATIVE = (_CODEX_ALWAYS_READABLE | _CODEX_ORCHESTRATION_PROXY | _CODEX_WRITE_TOOLS
                       | _CODEX_SHELL_TOOLS | _CODEX_NETWORK_TOOLS)


@dataclass(frozen=True)
class _CodexNativeMapping:
    """What a role's NATIVE (non-MCP) tool policy MEANS in codex's own vocabulary."""

    sandbox_mode: str
    shell_enabled: bool
    network_access: bool
    #: Tool names codex has literally no concept of — no sandbox, no feature flag, nothing.
    unmapped: tuple[str, ...] = ()
    #: The one combination with no documented codex equivalent (see `_CODEX_NETWORK_TOOLS`).
    network_without_write: bool = False

    @property
    def blocking_reason(self) -> str | None:
        """Why this policy cannot run on codex exactly as written, or None when it can — named
        CONCRETELY (the offending tool, or the specific combination), never "the native class"."""
        if self.unmapped:
            return (f"codex has no native tool, sandbox, or feature flag for "
                    f"{', '.join(self.unmapped)} at all — only its own MCP-server tools "
                    "(mcp__galaius__*) can be allow/deny-listed exactly")
        if self.network_without_write:
            return ("this role needs network (WebFetch/WebSearch) but no filesystem write — "
                    "codex documents a network toggle only under --sandbox workspace-write, "
                    "which would also allow writes this role's policy denies")
        return None


def _native_tool_sets(allowed_tools, denied_tools) -> tuple[frozenset[str], frozenset[str]]:
    """(allowed native tools, denied native tools) — the MCP-prefixed half is a separate,
    exactly-enforced concern (`_mcp_tool_scope_arguments`)."""
    _, allowed_other = _partition_galaius_tools(allowed_tools)
    _, denied_other = _partition_galaius_tools(denied_tools)
    return frozenset(allowed_other), frozenset(denied_other)


def _classify_native_tools(allowed: frozenset[str], denied: frozenset[str]) -> _CodexNativeMapping:
    """The role's native tool policy translated into codex's own sandbox + feature-flag
    vocabulary. An EMPTY allow-list means the policy never restricted this role at all — the same
    reading `Policy.tools_for` already uses — so codex starts from its fullest default toolset;
    an explicit denial then narrows ONLY the axis it names (denying Write must not also flip
    network off, so it is applied per-axis here, never by re-deriving from a "granted" set that
    would spuriously trip the network-without-write GAP nobody asked for).
    """
    if not allowed:
        return _CodexNativeMapping(
            sandbox_mode="read-only" if denied & _CODEX_WRITE_TOOLS else "workspace-write",
            shell_enabled=not bool(denied & _CODEX_SHELL_TOOLS),
            network_access=not bool(denied & _CODEX_NETWORK_TOOLS),
        )
    granted = allowed - denied
    unmapped = tuple(sorted(granted - _CODEX_KNOWN_NATIVE))
    needs_write = bool(granted & _CODEX_WRITE_TOOLS)
    needs_shell = bool(granted & _CODEX_SHELL_TOOLS)
    needs_network = bool(granted & _CODEX_NETWORK_TOOLS)
    return _CodexNativeMapping(
        sandbox_mode="workspace-write" if needs_write else "read-only",
        shell_enabled=needs_shell,
        # A shell that may write runs servers, test suites and the galaius launcher, all of which
        # bind loopback — and codex's sandbox has no loopback-only setting, only this one toggle.
        network_access=needs_write and (needs_network or needs_shell),
        unmapped=unmapped,
        network_without_write=needs_network and not needs_write,
    )


def _widen_for_coarse_acceptance(mapping: _CodexNativeMapping, coarse_accepted: bool) -> _CodexNativeMapping:
    """Once the operator accepts the EXACT tradeoff `blocking_reason` named (network needs
    workspace-write), widen to it — never any wider, never for the `unmapped` gap, which has no
    substitute to widen to at all."""
    if not (coarse_accepted and mapping.network_without_write):
        return mapping
    return replace(mapping, sandbox_mode="workspace-write", network_access=True, network_without_write=False)


class CodexProvider(AgentProvider):
    """OpenAI's Codex CLI (Apache-2.0), driven through its documented `codex exec` mode.

    Exercised end to end 2026-09-21 (codex 0.155.1): spawn, a three-turn resumed thread, and the
    quota refusal path. Its own MCP-server tools (`mcp__galaius__*`) map EXACTLY onto
    `mcp_servers.galaius.enabled_tools`/`disabled_tools` — no tradeoff, always applied.

    A role's NATIVE tool policy is READ, not refused wholesale: Write/Edit need
    `--sandbox workspace-write` (a write genuinely fails under `read-only`, both via apply_patch
    and via shell — verified live 2026-09-22); Bash needs the shell tool kept, else
    `-c features.shell_tool=false` removes it from the model's toolset entirely (verified against
    codex-rs 0.155.1 source); Read/Grep/Glob need nothing (reads are never gated); Agent/
    SendMessage/ListAgents have no codex-native tool by that name at all and are never a gap
    (delegation instead flows through galaius's own exactly-enforced MCP mesh). The one
    remaining gap: WebFetch/WebSearch WITHOUT a write tool, since codex documents a network
    toggle only under workspace-write — refused, naming the combination, unless the operator
    accepts the coarser (workspace-write) substitute (`Policy.accepts_coarse_tool_policy`).
    """

    program = AGENT_PROGRAMS["codex"]
    #: Codex 0.155.1, its `turn.failed` after its own retries, each « stream disconnected before completion: … ». « error sending request »
    #: is a provider that hung up: one it cannot connect to at all it waits for within its turn (« waiting for network »), never ending it.
    #: What its provider answered comes behind the same opening (« … Unable to verify model access right now. »): no silence, not read here.
    NO_RESPONSE = re.compile(rf"{AgentProvider.NO_RESPONSE.pattern}|\bidle timeout waiting for (?:SSE|websocket)\b"
                             r"|\bclosed (?:by server )?before response\.completed\b|stream disconnected before completion: error sending request", re.IGNORECASE)
    #: `codex exec`'s `turn.completed.usage`: OpenAI's meaning, cached and cache-write tokens inside `input_tokens`.
    USAGE: ClassVar[UsageDialect] = UsageDialect(input=("input_tokens",), output=("output_tokens",), cache_read=("cached_input_tokens",),
                                                 cache_write=("cache_write_input_tokens",), whole_prompt=True)
    fenced = FencedCli(folder=".codex", read=("auth.json", "config.toml", "AGENTS.md", "prompts", "rules"), sign_in={"auth.json": ()},
                       instructions=("AGENTS.md", "prompts", "rules"), sessions=("sessions",),
                       egress=("api.openai.com", "chatgpt.com", "auth.openai.com"), keys=("OPENAI_API_KEY", "CODEX_API_KEY", COMPAT_KEY))
    first_files = {"config.toml": 'cli_auth_credentials_store = "file"\n'}
    # Its login lost, in codex 0.155.1's own words (read from its binary 2026-11-10): « Your access token could not be refreshed
    # because your refresh token has expired / was already used / was revoked. Please log out and sign in again. », « … because you
    # have since logged out or signed in to another account. Please sign in again. », « … refreshed. Please log out and sign in again. »
    cut_words = {RunCut.login_lost: re.compile(r"access token could not be refreshed", re.IGNORECASE), **AgentProvider.cut_words}
    #: `sessions/**/rollout-*-<thread>.jsonl`, where Codex writes its `rate_limits`.
    usage_records = "rollout-*-{session}.jsonl"
    vocabulary = CODEX_VOCABULARY

    #: codex-cli 0.155.1 `exec --help`: « If not provided as an argument (or if `-` is used), instructions are read from
    #: stdin »; `exec resume --help`: « If `-` is used, read from stdin ».
    stdin_prompt = "-"
    native_providers = frozenset({"openai", "chatgpt"})
    binary = "codex"
    installers = {
        "posix": ProgramInstaller(url="https://chatgpt.com/codex/install.sh", hosts=OPENAI_INSTALL_HOSTS, shell=("sh",), bin_dirs=("~/.local/bin",),
                                  environment={"CODEX_NON_INTERACTIVE": "1"}),
        "windows": ProgramInstaller(url="https://chatgpt.com/codex/install.ps1", hosts=OPENAI_INSTALL_HOSTS, shell=POWERSHELL_FILE,
                                    bin_dirs=("%LOCALAPPDATA%/Programs/OpenAI/Codex/bin",)),
    }
    #: Prints its vendor's page and a one-time code the person types there, on any browser.
    login_arguments = ("login", "--device-auth")
    logout_arguments = ("logout",)
    auth_home_env = ("CODEX_HOME",)
    settings_file = "hooks.json"
    transcript_glob = "sessions/**/rollout-*.jsonl"
    #: Text Codex itself puts in a user turn (its environment and instructions), never the person's.
    _HARNESS_TURN = ("<", "# AGENTS.md instructions")

    def login_keys(self, environment: Mapping[str, str]) -> frozenset[str]:
        """Its API-key variables only while its login runs on a key: signed in with ChatGPT
        (`auth.json` `auth_mode` chatgpt) it reads none of them."""
        try:
            mode = json.loads((self.auth_home(environment) / "auth.json").read_text()).get("auth_mode")
        except (OSError, ValueError, AttributeError):
            mode = None
        return frozenset() if mode == "chatgpt" else super().login_keys(environment)

    #: Where Codex keeps the models its signed-in account is served (`<CODEX_HOME>/models_cache.json`, codex-cli 0.155.1: fetched
    #: from its vendor at each start, `models[].slug`, `visibility` « list » for the ones it offers its user).
    MODELS_CACHE: ClassVar[str] = "models_cache.json"

    def served_models(self, environment: Mapping[str, str]) -> frozenset[str] | None:
        """Signed in with ChatGPT: models its cache lists for that account (`MODELS_CACHE`, « list » rows).

        Subscription logins keep an isolated `CODEX_HOME`. When its cache has not been populated yet, the default home may
        supply one only if both auth files identify the same account; another account's catalogue never constrains this login.
        API-key auth, missing identity, or no same-account cache: None (no catalogue evidence)."""
        home = self.auth_home(environment)
        try:
            auth = json.loads((home / "auth.json").read_text(encoding="utf-8"))
            if auth.get("auth_mode") != "chatgpt":
                return None
            cache = home / self.MODELS_CACHE
            if not cache.is_file():
                account_id = (auth.get("tokens") or {}).get("account_id") or auth.get("account_id")
                default_home = Path(environment.get("HOME") or Path.home()) / self.home_folder
                default_auth = json.loads((default_home / "auth.json").read_text(encoding="utf-8"))
                default_account_id = (default_auth.get("tokens") or {}).get("account_id") or default_auth.get("account_id")
                if not account_id or account_id != default_account_id:
                    return None
                cache = default_home / self.MODELS_CACHE
            rows = json.loads(cache.read_text(encoding="utf-8")).get("models")
        except (OSError, ValueError, AttributeError, TypeError):
            return None
        served = frozenset(row["slug"] for row in rows or () if isinstance(row, dict) and isinstance(row.get("slug"), str)
                           and row.get("visibility") == "list") if isinstance(rows, list) else frozenset()
        return served or None

    def transcript_id(self, path: Path) -> str:
        """`rollout-<started>-<thread id>.jsonl`: the thread id is its last 36 characters."""
        return path.stem[-36:]

    def transcript_event(self, raw: dict) -> AgentEvent | None:
        """A session record's `response_item`: what was asked, what it answered, each tool call.
        Its `event_msg` records repeat the same turns and are not read."""
        payload = raw.get("payload")
        if raw.get("type") != "response_item" or not isinstance(payload, dict):
            return None
        at = instant(raw.get("timestamp"))
        match payload.get("type"), payload.get("role"):
            case "message", "user" | "assistant" as role:
                text = "".join(str(block.get("text") or "") for block in payload.get("content") or () if isinstance(block, dict)).strip()
                if not text or (role == "user" and text.startswith(self._HARNESS_TURN)):
                    return None
                return AgentEvent(kind="prompt" if role == "user" else "text", text=text, at=at)
            case "function_call" | "custom_tool_call", _:
                given = payload.get("arguments", payload.get("input"))
                with suppress(ValueError, TypeError):
                    given = json.loads(given)
                return AgentEvent(kind="tool", tool=str(payload.get("name") or "tool"), tool_input=summarise_input(given), at=at)
        return None

    def transcript_place(self, raw: dict) -> tuple[str, str]:
        payload = raw.get("payload")
        return (str(payload.get("cwd") or ""), "") if raw.get("type") == "session_meta" and isinstance(payload, dict) else ("", "")

    def transcript_branch(self, raw: dict) -> str:
        payload = raw.get("payload")
        git = payload.get("git") if raw.get("type") == "session_meta" and isinstance(payload, dict) else None
        return str(git.get("branch") or "") if isinstance(git, dict) else ""

    #: Its session `originator` values (as its CLI names them) for the terminal and the editor extension
    #: (`codex_exec`: headless).
    #: Its session record's `source`: its terminal UI, its editor extension. Never `exec` (headless,
    #: an agent's run) or a sub-agent's thread (`{"subagent": ...}`: a delegate, an approval review),
    #: whatever program (`originator`) wrote them.
    typed_origins = frozenset({"cli", "vscode"})

    def transcript_origin(self, raw: dict) -> str:
        """Its session record's `source`; a sub-agent thread's (`{"subagent": {...}}`) by its one key."""
        payload = raw.get("payload")
        match payload.get("source") if raw.get("type") == "session_meta" and isinstance(payload, dict) else None:
            case str() as source:
                return source
            case dict() as source:
                return next(iter(source), "")
            case _:
                return ""

    def usage(self, line: dict) -> tuple[UsageWindow, ...]:
        """`rate_limits` (`primary` / `secondary`: used_percent, window_minutes, resets_at epoch s),
        top-level or in the line's `payload` (a session record's `token_count` line)."""
        payload = line.get("payload")
        limits = line.get("rate_limits") or (payload.get("rate_limits") if isinstance(payload, dict) else None)
        if not isinstance(limits, dict):
            return ()
        now = datetime.now(UTC)
        return tuple(
            UsageWindow(window=UsageWindow.nearest(window["window_minutes"]), used_percent=float(window["used_percent"]), observed_at=now,
                        resets_at=datetime.fromtimestamp(window["resets_at"], UTC) if isinstance(window.get("resets_at"), (int, float)) else None)
            for window in (limits.get("primary"), limits.get("secondary"))
            if isinstance(window, dict) and isinstance(window.get("used_percent"), (int, float)) and isinstance(window.get("window_minutes"), (int, float))
        )
    can_resume = True

    def session_files(self, home: Path, cwd: Path, session: str) -> tuple[Path, ...]:
        """Codex's rollout of thread `session` (`sessions/<y>/<m>/<d>/rollout-*-<thread>.jsonl`), wherever it was started."""
        return tuple(sorted((home / "sessions").rglob(f"rollout-*-{session}.jsonl"))) if (home / "sessions").is_dir() else ()

    def session_folder(self, home: Path, cwd: Path) -> Path:
        return home / "sessions"

    def carries(self, parts: tuple[str, ...], session: str) -> bool:
        return len(parts) == 4 and all(part.isdigit() for part in parts[:3]) and parts[3].startswith("rollout-") and parts[3].endswith(f"-{session}.jsonl")
    can_queue = True
    verified = True
    caveat = ("Read/Grep/Glob/Write/Edit/Bash map exactly onto --sandbox + feature flags; "
              "WebFetch/WebSearch without a write tool has no codex-documented equivalent and "
              "needs coarse_tool_policy acceptance; Codex has no per-tool flag for native tools")
    permission_option = "--sandbox"
    can_attach_images = True
    # Native children bypass Galaius's role/model policy when Codex hooks are untrusted.
    # Delegates must return through the common launcher, including resumed conversations.
    native_delegation_flags = (
        "-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false",
    )
    #: No app of the ChatGPT account (`AgentProvider.vendor_connectors_off`): Codex 0.155 reads its features off its command line.
    vendor_connectors_flags = ("-c", "features.apps=false")
    #: `codex exec` refuses a folder that is neither a Git repository nor marked trusted in
    #: `~/.codex/config.toml`. Galaius already decided where the agent runs (the folder the
    #: computer allows, under the sandbox above); a user never edits codex's trust list for it.
    exec_flags = ("--skip-git-repo-check",)
    #: Codex refuses an empty list (`validate_tool_policy`); with reading alone it has no shell, no write and no network.
    fewest_tools = ("Read",)
    #: A fixed, galaius-owned provider id for a routed OpenAI-wire endpoint — never derived from
    #: model text, never the built-in "openai"/"chatgpt" ids (those are tied to the user's own
    #: ChatGPT session or real OpenAI key; reusing them here would risk that credential reaching a
    #: third-party box or HF's router instead of OpenAI itself).
    _OPENAI_COMPAT_PROVIDER_ID = "galaius_openai_compat"
    #: Codex's own Windows sandbox, set by galaius on every start on Windows unless the owner's
    #: `~/.codex/config.toml` names one (e.g. "elevated", which needs a one-time administrator
    #: setup). Unset, Codex has no OS sandbox there and refuses commands and edits instead;
    #: "unelevated" (a restricted token + folder ACLs) needs no administrator and no prompt.
    WINDOWS_SANDBOX: ClassVar[str] = "unelevated"

    def _bwrap_refusal(self) -> str | None:
        """On Linux every Codex command (shell, apply_patch, read-only too) runs in bubblewrap: the
        first `bwrap` on PATH, else the one bundled with the CLI. Its Landlock fallback refuses
        workspace-write since 0.155 (`.git` / `.codex` / `.agents` stay read-only, which Landlock
        cannot express), so a refused user namespace leaves it no sandbox at all."""
        if not sys.platform.startswith("linux") or (found := self.located()) is None:
            return None
        bundled = sorted(Path(found).resolve().parent.parent.glob("node_modules/@openai/codex-linux-*/vendor/*/codex-resources/bwrap"))
        bwrap = shutil.which("bwrap") or (str(bundled[0]) if bundled else None)
        return None if bwrap is None else userns_refusal(bwrap)

    def sandbox_refusal(self) -> str | None:
        """Refused only when neither Codex's sandbox nor Galaius's own confinement can start here."""
        if (refused := self._bwrap_refusal()) is None or (unconfinable := confinement_refusal()) is None:
            return None
        return f"{refused}; Galaius cannot confine it itself either: {unconfinable}"

    def _confinement(self, mode: str, mcp_config: str | None) -> Confinement | None:
        """Where Codex's sandbox cannot start, Galaius's own (`Confinement`) in its place, writing in
        the start folder only for `workspace-write`; None where Codex's starts or none is asked."""
        if mode == "danger-full-access" or self._bwrap_refusal() is None or confinement_refusal() is not None:
            return None
        server = _CodexMesh.model_validate_json(mcp_config).servers["galaius"] if mcp_config is not None else None
        return Confinement(
            write_start=mode == "workspace-write", home_variable="CODEX_HOME", default_home=".codex",
            shared=("AGENTS.md", "AGENTS.override.md", "prompts", "rules", "skills", "plugins", "hooks.json"),
            copied=("auth.json", "config.toml", "installation_id"), sessions=("sessions",), signin=SignIn(file="auth.json", account=("tokens", "account_id")),
            relayed=RelayedServer(argv=(server.command, *server.args), env=dict(server.env), key="mcp_servers.galaius.args=", switch=("mcp_servers", "galaius"))
            if server is not None else None,
        )

    def _started(self, argv: list[str], confinement: Confinement | None) -> list[str]:
        """`argv` as it starts: inside `confinement` (its program by path: the confinement starts it), else unchanged."""
        return argv if confinement is None else confinement.command([self.executable(), *argv[1:]])

    @classmethod
    def folder_flags(cls) -> tuple[str, ...]:
        """The hook before each shell command (`folder_hook`), with the trust Codex asks of a hook given on its command line: the hash of its
        definition (0.155.1, `hooks/list`'s `currentHash`). Trusting this one alone, never `--dangerously-bypass-hook-trust`, which would run
        the hooks of a cloned repository too. A Codex hashing it another way leaves it out and runs."""
        hook = {"type": "command", "command": folder_hook(), "timeout": folder_guard.SECONDS}
        known = {"event_name": "pre_tool_use", "matcher": folder_guard.CODEX_TOOLS, "hooks": [{**hook, "async": False}]}
        digest = hashlib.sha256(json.dumps(known, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        return ("-c", "hooks.PreToolUse=" + _toml([{"matcher": folder_guard.CODEX_TOOLS, "hooks": [hook]}]),
                "-c", "hooks.state=" + _toml({"/<session-flags>/config.toml:pre_tool_use:0:0": {"trusted_hash": f"sha256:{digest}"}}))

    @classmethod
    def platform_flags(cls) -> tuple[str, ...]:
        """What every Codex start on this system adds: the hook that keeps his projects (`folder_flags`); on Windows, the sandbox it runs in."""
        if sys.platform != "win32":
            return cls.folder_flags()
        config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
        try:
            chosen = tomllib.loads(config.read_text(encoding="utf-8")).get("windows", {}).get("sandbox")
        except (OSError, tomllib.TOMLDecodeError):
            chosen = None
        return () if chosen else ("-c", f'windows.sandbox="{cls.WINDOWS_SANDBOX}"')

    def can_run(self, model: "Model", env: dict[str, str]) -> bool:
        if super().can_run(model, env):
            return True
        # Codex speaks the OpenAI chat-completions wire protocol natively; an operator-configured
        # endpoint galaius knows (hf, vllm) is reachable too, routed through a NAMED provider —
        # see `_openai_compat_arguments`. Checked by KEY: overlay_for also returns a non-empty,
        # ANTHROPIC-shaped dict for ollama, which this binary cannot speak at all.
        #
        # No `model.is_available()` check here, unlike ClaudeCodeProvider's ollama branch: that
        # method proves availability from a DECLARED catalog key or a live daemon answering
        # (`_served`) — neither exists yet for hf/vllm (no discovery pass merges what a router or
        # self-hosted box actually serves into the catalog, the way `Model.merge_ollama` does for
        # Ollama). Requiring it would make an EXPLICITLY-configured `VLLM_BASE_URL` unroutable by
        # ANY criterion forever. The operator having set the base URL at all is itself the local,
        # provable fact standing in — same reasoning `Model.key_missing` already uses for a
        # provider "we've never heard of": absence of catalog proof must never override an
        # explicit route (see that method's docstring). A follow-on discovery pass (`/v1/models`
        # against the router/box, mirroring `merge_ollama`) would let a REAL `is_available()`
        # replace this once it exists.
        return "OPENAI_BASE_URL" in overlay_for(f"{model.provider}/{model.id}", env)

    def _openai_compat_arguments(self, base_url: str | None) -> list[str]:
        """``-c`` flags that stand up a NEW, isolated ``model_providers`` entry at ``base_url``
        and select it — never touching the built-in ``openai``/``chatgpt`` provider ids. Empty
        when no base URL was routed (the common case: a native ChatGPT/API-key run).

        ``env_key`` always names the same fixed ``GALAIUS_OPENAI_COMPAT_KEY`` — never
        ``OPENAI_API_KEY`` — so this endpoint can only ever see the token `profiles.py` copied
        there for IT specifically (``_KEY_FROM``), never a real OpenAI/ChatGPT credential sitting
        in the same process env for something else. Codex tolerates the var being unset (no
        Authorization header sent) — correct for a bare self-hosted server with no ``--api-key``.
        """
        if not base_url:
            return []
        prefix = f"model_providers.{self._OPENAI_COMPAT_PROVIDER_ID}"
        return [
            "-c", f"{prefix}.name={json.dumps('galaius-openai-compat')}",
            "-c", f"{prefix}.base_url={json.dumps(base_url)}",
            # Verified live 2026-09-22 against the installed codex-rs 0.155.1: `wire_api = "chat"`
            # is REFUSED at config-load time ("no longer supported... set wire_api = 'responses'",
            # https://github.com/openai/codex/discussions/7782) — a version older than this one may
            # have accepted "chat"; this binary does not. HF's router and vLLM both also serve
            # `/v1/responses` (research store, 2026-09-22), so this is not a narrowing of what it
            # can reach.
            "-c", f"{prefix}.wire_api={json.dumps('responses')}",
            "-c", f"{prefix}.env_key={json.dumps(COMPAT_KEY)}",
            "-c", f"model_provider={json.dumps(self._OPENAI_COMPAT_PROVIDER_ID)}",
        ]

    def permission_modes(self) -> list[PermissionMode]:
        """Shared permission intents translated to Codex's two sandbox scopes.

        ``bypassPermissions`` has no honest Codex equivalent: Codex has no unsandboxed mode. It
        maps to the safest useful substitute, ``workspace-write``, and remains marked unrestricted
        so tool callers cannot request it through model-produced text.
        """
        return [
            PermissionMode("plan", "Plan only", "reads files without changing them", provider_mode="read-only", touch=TouchScope.READ_ONLY, approval=ApprovalIntent.NEVER),
            PermissionMode("manual", "Ask every time", "uses Codex's read-only sandbox", provider_mode="read-only", touch=TouchScope.READ_ONLY, approval=ApprovalIntent.ASK),
            PermissionMode("auto", "Ask when it matters", "changes files inside the assigned workspace", provider_mode="workspace-write", touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.AUTO_SAFE),
            PermissionMode("acceptEdits", "May edit files", "changes files inside the assigned workspace", provider_mode="workspace-write", touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.AUTO_EDITS),
            PermissionMode("dontAsk", "Stop asking", "changes files inside the assigned workspace", provider_mode="workspace-write", touch=TouchScope.WORKSPACE_WRITE, approval=ApprovalIntent.NEVER),
            PermissionMode(
                "bypassPermissions", "No restrictions",
                "no exact Codex equivalent; safely confined to the workspace-write sandbox",
                unrestricted=True, provider_mode="workspace-write", touch=TouchScope.FULL_ACCESS, approval=ApprovalIntent.NEVER,
            ),
        ]

    def app_server_command(self) -> list[str]:
        """The installed local-session protocol entry point, resolved before spawning."""
        return [self.executable(), *self.platform_flags(), "app-server", "--listen", "stdio://"]

    #: Its app-server's refusal when no account is signed in (0.155.1).
    SIGNED_OUT: ClassVar[re.Pattern[str]] = re.compile(r"authentication required", re.IGNORECASE)

    def app_server_ask(self, method: str, params: dict) -> tuple[list[str], tuple[dict, ...]]:
        """One request (id 2) on its app-server, after its handshake (id 1)."""
        return (self.app_server_command(),
                ({"id": 1, "method": "initialize", "params": self.initialize_params()}, {"method": "initialized", "params": {}},
                 {"id": 2, "method": method, "params": params}))

    def usage_command(self) -> tuple[list[str], tuple[dict, ...]]:
        """`account/rateLimits/read` on its app-server (0.155.1): the login's windows as ChatGPT has them."""
        return self.app_server_ask("account/rateLimits/read", {})

    def account_command(self) -> tuple[list[str], tuple[dict, ...]]:
        """`account/read` on its app-server (0.155.1, probed 2026-10-30: `{account: {type, email, planType}}`): its status
        command says only « Logged in using ChatGPT », the same for every ChatGPT account."""
        return self.app_server_ask("account/read", {"refreshToken": False})

    #: Its `account/read` answer's, never `planType`.
    IDENTITY_KEYS = ("type", "email")

    def account_answer(self, line: dict) -> tuple[str, str] | None:
        """Its answer to request 2; an error (a CLI without `account/read`), no account, or one naming no e-mail (an API
        key, which only the status line tells apart) names none."""
        if line.get("id") != 2:
            return None
        result = line.get("result")
        account = result.get("account") if isinstance(result, dict) else None
        if not isinstance(account, dict) or not account.get("email"):
            return "", ""
        return str(account["email"]), self.identity_of(account)

    @staticmethod
    def initialize_params() -> dict:
        """What galaius says of itself opening its app-server (every session, the usage ask)."""
        return {"clientInfo": {"name": "galaius", "title": "Galaius", "version": installed_version()}, "capabilities": {"experimentalApi": False}}

    def usage_answer(self, line: dict) -> tuple[UsageWindow, ...] | None:
        """Its answer to request 2: `result.rateLimits` `primary` / `secondary` {usedPercent, windowDurationMins, resetsAt
        epoch s}; signed out (« codex account authentication required … »): none; any other error says nothing."""
        if line.get("id") != 2:
            return None
        error = line.get("error")
        if isinstance(error, dict):
            return () if self.SIGNED_OUT.search(str(error.get("message", ""))) else None
        result = line.get("result")
        limits = result.get("rateLimits") if isinstance(result, dict) else None
        if not isinstance(limits, dict):
            return None
        return self.usage({"rate_limits": {name: {"used_percent": window.get("usedPercent"), "window_minutes": window.get("windowDurationMins"), "resets_at": window.get("resetsAt")}
                                           for name in ("primary", "secondary") if isinstance(window := limits.get(name), dict)}})

    def auth_command(self) -> list[str]:
        return [self.executable(), "login", "status"]

    def accepts_subscription_auth(self, stdout: str, stderr: str) -> bool:
        lines = [line.strip().lower() for line in f"{stdout}\n{stderr}".splitlines()]
        return any("logged in using chatgpt" in line and "api key" not in line for line in lines)

    def accepts_any_auth(self, stdout: str, stderr: str) -> bool:
        return bool(self.login_identity(stdout, stderr))

    def login_identity(self, stdout: str, stderr: str) -> str:
        """Codex says « Logged in using ChatGPT » (or an API key) on stderr, and nothing else names the login."""
        return "\n".join(line.strip() for line in f"{stdout}\n{stderr}".splitlines()
                         if line.strip().lower().startswith("logged in using "))

    @staticmethod
    def mesh_arguments(mcp_config: str | None, relayed: bool = False, read_only: bool = False) -> list[str]:
        """Project the launcher's credential-free stdio mesh without granting access. `relayed`: Codex
        starts `RELAY` instead, to the server its `Confinement` runs outside. `read_only`: a read-only run's
        (`TouchScope.READ_ONLY`), whose galaius tools wait for an approval no one gives, so it calls only those marked
        `readOnlyHint` (`_SessionScopedMCP.tool`), as Claude Code's plan does."""
        if mcp_config is None:
            return []
        try:
            server = _CodexMesh.model_validate_json(mcp_config).servers["galaius"]
        except ValueError:
            # Validation errors include input values; never echo rejected environment data.
            raise ValueError("Invalid credential-free Codex mesh configuration") from None
        command, args = (sys.executable, ["-I", "-c", RELAY, RELAY_PORT]) if relayed else (server.command, server.args)
        return [
            "-c", f"mcp_servers.galaius.command={json.dumps(command, ensure_ascii=False)}",
            "-c", f"mcp_servers.galaius.args={json.dumps(args, ensure_ascii=False)}",
            # Its tools are the role's (enabled_tools / disabled_tools); a run has no one to answer an
            # approval prompt, and under approval_policy=never Codex 0.155 refuses every tool call
            # without a read-only annotation instead (codex-rs config/src/mcp_types.rs).
            # A read-only run's says `writes` itself (codex-cli 0.155.1 `AppToolApproval`: prompt / writes / approve; measured:
            # `writes` runs a `readOnlyHint` tool, `prompt` refuses it too); left out, the person's own config could say `approve`.
            "-c", f'mcp_servers.galaius.default_tools_approval_mode="{"writes" if read_only else "approve"}"',
            *(item for key, value in sorted(server.env.items()) for item in ("-c", f"mcp_servers.galaius.env.{key}=" + json.dumps(value, ensure_ascii=False))),
        ]

    def validate_tool_policy(self, allowed_tools: list[str] | None, denied_tools: tuple[str, ...], *,
                             coarse_accepted: bool = False) -> None:
        validate_denied_tools(denied_tools)
        if no_tools(allowed_tools):
            # Its shell and its file reading cannot both be switched off: no sandbox or flag runs it with no tool.
            raise UnsupportedToolPolicy("Codex cannot run an agent with no tools (its shell and file reading cannot be switched off)")
        allowed_native, denied_native = _native_tool_sets(allowed_tools or [], denied_tools)
        reason = _classify_native_tools(allowed_native, denied_native).blocking_reason
        if reason and not coarse_accepted:
            raise UnsupportedToolPolicy(
                f"{reason}. To run this role on codex anyway under its coarser workspace-write "
                'sandbox, accept the tradeoff: add "coarse_tool_policy": {"<role>": ["codex"]} to '
                "~/.galaius/agents.json."
            )

    def _native_sandbox_arguments(
        self, allowed_tools: list[str], denied_tools: tuple[str, ...], *,
        permission_mode: str | None, coarse_accepted: bool = False,
    ) -> list[str]:
        """``--sandbox`` derived from the role's OWN tool policy — never left unset (codex
        defaults an unset sandbox to read-only in `exec` mode, which once silently ran every
        builder role read-only) — plus the feature/network flags that same policy implies.

        An explicit ``permission_mode`` is the operator's own choice (same precedent as Claude's
        plan/manual modes) and overrides only the read-vs-write AXIS; the shell and network flags
        stay policy-derived regardless, since no `PermissionMode` speaks to those. ``coarse_accepted``
        widens ONLY the named network-without-write tradeoff `validate_tool_policy` already let through.
        """
        native_permission_mode = self.provider_permission_mode(permission_mode)
        mapping = _widen_for_coarse_acceptance(
            _classify_native_tools(*_native_tool_sets(allowed_tools, denied_tools)), coarse_accepted,
        )
        mode = native_permission_mode if native_permission_mode is not None else mapping.sandbox_mode
        args = [self.permission_option, mode]
        if not mapping.shell_enabled:
            args += ["--disable", "shell_tool"]
        if mapping.network_access:
            args += ["-c", "sandbox_workspace_write.network_access=true"]
        approval = self.provider_approval_mode(permission_mode)
        if approval is not None:
            if approval == "approve-for-me":
                args += ["--approve-for-me"]
            else:
                raise UnsupportedToolPolicy(f"Codex approval intent has no documented CLI mapping: {permission_mode!r}")
        return args

    @staticmethod
    def _mcp_tool_scope_arguments(
        allowed_tools: list[str], denied_tools: tuple[str, ...],
    ) -> list[str]:
        """``-c mcp_servers.galaius.enabled_tools=[...]``/``disabled_tools=[...]`` — the part of
        a role's tool restriction codex enforces EXACTLY, applied whatever the coarse-acceptance
        verdict (never widened by it, never gated on it)."""
        allowed_galaius, _ = _partition_galaius_tools(allowed_tools)
        denied_galaius, _ = _partition_galaius_tools(denied_tools)
        args = []
        if allowed_galaius and EVERY_OWN_TOOL not in allowed_tools:
            args += ["-c", f"mcp_servers.galaius.enabled_tools={json.dumps(sorted(set(allowed_galaius)))}"]
        if denied_galaius:
            args += ["-c", f"mcp_servers.galaius.disabled_tools={json.dumps(sorted(set(denied_galaius)))}"]
        return args

    def command(self, task: str, *, cwd: str, model: str | None, mcp_config: str | None,
                run_id: str, agent: str | None = None,
                permission_mode: str | None = None,
                allowed_tools: list[str] | None = None,
                reasoning: str | None = None,
                agent_prompt: str | None = None, denied_tools: tuple[str, ...] = (),
                image_paths: tuple[Path, ...] = (), coarse_accepted: bool = False,
                base_url: str | None = None, environment: Mapping[str, str] | None = None, fence_decides: bool = False) -> list[str]:
        """`fence_decides`: it starts inside a fence that refuses its writes, so Codex's own sandbox (whose bwrap cannot
        nest under the fence's `--disable-userns`) stands down — `danger-full-access`, its galaius tools approved — and
        the fence alone decides what it writes."""
        self.validate_tool_policy(allowed_tools, denied_tools, coarse_accepted=coarse_accepted)
        task = self._inject_definition(agent, task, agent_prompt)
        sandbox = self._native_sandbox_arguments(allowed_tools or [], denied_tools, permission_mode=permission_mode, coarse_accepted=coarse_accepted)
        if fence_decides:
            sandbox[1] = "danger-full-access"
        confinement = self._confinement(sandbox[1], mcp_config)
        argv = [self.binary, "exec", "--json", *self.exec_flags, *self.native_delegation_flags, *self.vendor_connectors_flags, *self.platform_flags(), *self._setting_sources(environment)]
        argv += self.mesh_arguments(mcp_config, relayed=confinement is not None,
                                    read_only=not fence_decides and self.touch_of(permission_mode) is TouchScope.READ_ONLY)
        argv += self._mcp_tool_scope_arguments(allowed_tools or [], denied_tools)
        argv += sandbox if confinement is None else [self.permission_option, "danger-full-access", *sandbox[2:]]
        argv += self._openai_compat_arguments(base_url)
        if model:
            argv += ["--model", model]
        if reasoning is not None:
            argv += ["-c", f'model_reasoning_effort="{self.provider_thinking_level(reasoning)}"']
        # The task goes LAST, after "--": one starting with "-" stays the task ("-" alone would
        # otherwise mean "read it from stdin").
        return self._started([*argv, *self._image_args(image_paths), "--", task], confinement)

    def image_attachment_support(self) -> bool:
        """Verify ``--image`` against the installed ``codex exec --help`` output."""
        if not self.can_attach_images:
            return False
        try:
            completed = subprocess.run(
                [self.executable(), "exec", "--help"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return completed.returncode == 0 and "--image" in (completed.stdout or "")

    def resume_command(
        self, session_id: str, message: str, *, model: str | None = None,
        permission_mode: str | None = None, reasoning: str | None = None,
        agent: str | None = None,
        mcp_config: str | None = None, allowed_tools: list[str] | None = None,
        agent_prompt: str | None = None, denied_tools: tuple[str, ...] = (),
        coarse_accepted: bool = False, base_url: str | None = None, fence_decides: bool = False,
    ) -> list[str]:
        """Resume a stopped session with fresh model and reasoning policy (`fence_decides`: as `command`'s).

        ``exec resume`` has no ``--sandbox`` option: every turn names its scope with ``-c sandbox_mode``,
        from the same policy as its first turn, never the scope the session saved (a turn begun inside
        Galaius's confinement saved danger-full-access). Callers validate the recorded permission.

        Unlike Claude Code — whose ``--agents`` JSON carries the role definition on a channel
        separate from the resumed message, so it is cheap to resend every turn — Codex has no such
        channel: :meth:`command` can only seed a role by baking its definition into the FIRST
        user turn. That turn is already part of the saved session; re-baking the whole definition
        into every resumed message doubles input tokens per turn and was observed to make the
        model re-answer the ORIGINAL task verbatim instead of the new message (live: turn 2 of a
        resumed run echoed turn 1's reply byte-for-byte until this injection was dropped; a bare
        follow-up on the same session answered correctly). A resume sends exactly the new message.
        """
        self.validate_tool_policy(allowed_tools, denied_tools, coarse_accepted=coarse_accepted)
        if agent:
            self.validate_agent_name(agent)
        mapping = _widen_for_coarse_acceptance(
            _classify_native_tools(*_native_tool_sets(allowed_tools or [], denied_tools)), coarse_accepted,
        )
        native = "danger-full-access" if fence_decides else self.provider_permission_mode(permission_mode) if permission_mode is not None else None
        confinement = self._confinement(native if native is not None else mapping.sandbox_mode, mcp_config)
        argv = [self.binary, "exec", "resume", "--json", *self.exec_flags, *self.native_delegation_flags, *self.vendor_connectors_flags, *self.platform_flags(), *self._setting_sources()]
        argv += self.mesh_arguments(mcp_config, relayed=confinement is not None,
                                    read_only=not fence_decides and self.touch_of(permission_mode) is TouchScope.READ_ONLY)
        argv += self._mcp_tool_scope_arguments(allowed_tools or [], denied_tools)
        argv += self._openai_compat_arguments(base_url)
        # An explicit `permission_mode` is the operator's own per-turn choice; the shell/network
        # flags are config, not session state, resent every turn from the SAME policy, never widened.
        argv += ["-c", f'sandbox_mode="{"danger-full-access" if confinement is not None else native or mapping.sandbox_mode}"']
        if permission_mode is not None:
            approval = self.provider_approval_mode(permission_mode)
            if approval is not None:
                if approval == "approve-for-me":
                    argv += ["--approve-for-me"]
                else:
                    raise UnsupportedToolPolicy(f"Codex approval intent has no documented CLI mapping: {permission_mode!r}")
        if not mapping.shell_enabled:
            argv += ["-c", "features.shell_tool=false"]
        if mapping.network_access:
            argv += ["-c", "sandbox_workspace_write.network_access=true"]
        if model:
            argv += ["--model", model]
        if reasoning is not None:
            argv += ["-c", f'model_reasoning_effort="{self.provider_thinking_level(reasoning)}"']
        return self._started([*argv, "--", session_id, message], confinement)

    def user_instructions(self, environment: Mapping[str, str]) -> Path | None:
        home = self.auth_home(environment)
        # Codex reads AGENTS.override.md INSTEAD of AGENTS.md when both exist.
        return None if (home / "AGENTS.override.md").exists() else home / "AGENTS.md"

    def _inject_definition(self, agent: str | None, task: str, agent_prompt: str | None = None) -> str:
        if not agent:
            if agent_prompt is not None:
                raise ValueError("A named role is required for a pinned prompt")
            return task
        self.validate_agent_name(agent)
        if agent_prompt is None:
            catalog = AgentCatalog.active()
            if catalog is not None:
                return catalog.definition(agent, task)
            agent_prompt = self.definition_prompt(agent)
            agent_prompt = f"AGENT_ROLE: {agent}\n\n{agent_prompt}"
        return f"{agent_prompt}\n\nDelegated task:\n{task}"

    def definition_path(self, agent: str) -> Path | None:
        catalog = AgentCatalog.active()
        if catalog is not None:
            return catalog.definition_path(agent)
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,79}", agent):
            return None
        root = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "galaius/prompts"
        paths = [root / "agents" / f"{agent}.md", *root.glob(f"scopes/*/agents/{agent}.md")]
        found = [path for path in paths if path.is_file()]
        return found[0] if len(found) == 1 else None

    def agent_definitions(self) -> list[str]:
        catalog = AgentCatalog.active()
        if catalog is not None:
            return sorted(value.role_key for value in catalog.snapshot.agents if value.role_key is not None)
        root = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))) / "galaius/prompts/agents"
        return sorted(path.stem for path in root.glob("*.md"))

    def parse(self, line: str, ledger: UsageLedger | None = None) -> AgentEvent | None:
        """`_parse_line`'s event, carrying the usage windows the line reports (`usage`): a line saying
        nothing else is a `rate_limit` event of its own."""
        event = self._parse_line(line, ledger)
        if event is None or "rate_limits" not in line or not (usage := self.usage(json.loads(line))):
            return event
        said = ", ".join(f"{window.window} {window.used_percent:g}%" for window in usage)
        return event.model_copy(update={"windows": usage, **({"kind": "rate_limit", "text": f"usage: {said}"} if event.kind == "other" else {})})

    def events(self, line: str, ledger: UsageLedger | None = None, kept: Callable[[str], dict | None] | None = None) -> tuple[AgentEvent, ...]:
        """A web item once done is its call and its answer, both: its start names nothing. What its own session file holds of it (`kept`) says
        the act and the links this line leaves out (`codex_items`)."""
        if '"web_search"' in line and '"item.completed"' in line:
            with suppress(ValueError, AttributeError):
                item = json.loads(line).get("item")
                if isinstance(item, dict) and item.get("type") == "web_search" and (item_id := str(item.get("id") or "")):
                    held = kept(item_id) if kept is not None else None
                    if (step := ItemStep.web(held or {**item, "results": item.get("results")})) is not None:
                        call = AgentEvent(kind="tool", raw_type="item.completed", tool=step.tool, tool_id=item_id, tool_input=summarise_input(step.given), status="running")
                        return call, call.model_copy(update={"kind": "tool_result", "text": step.answer, "status": "failed" if step.failed else "completed"})
        return super().events(line, ledger)

    def kept_item(self, files: Sequence[Path], item_id: str) -> dict | None:
        return kept_item(files, item_id)

    def whole_texts(self, line: str, kept: Callable[[str], dict | None] | None = None) -> tuple[tuple[str, bool, str], ...]:
        """A command and its output, a file change, a call to an MCP server, what it did on the web (`codex_items`), from the item's
        line: its start says what it was given, its end says that again and what it answered."""
        raw = json.loads(line)
        item = raw.get("item") if isinstance(raw, dict) and raw.get("type") in ("item.started", "item.completed") else None
        if not isinstance(item, dict) or not (item_id := str(item.get("id") or "")):
            return ()
        done, kind = raw["type"] == "item.completed", item.get("type")
        if kind == "command_execution":
            given, answer = str(item.get("command") or ""), str(item.get("aggregated_output") or "")
        elif kind == "file_change":
            given, answer = json.dumps(item.get("changes") or [], ensure_ascii=False), str(item.get("status") or "")
        elif kind == "mcp_tool_call":
            step = ItemStep.server_call(item)
            given, answer = json.dumps(step.given, ensure_ascii=False), step.answer
        elif kind == "web_search" and done and (step := ItemStep.web((kept(item_id) if kept is not None else None) or {**item, "results": item.get("results")})) is not None:
            given, answer = json.dumps(step.given, ensure_ascii=False), step.answer
        else:
            return ()
        return ((item_id, False, given), (item_id, True, answer)) if done else ((item_id, False, given),)

    def _parse_line(self, line: str, ledger: UsageLedger | None = None) -> AgentEvent | None:
        line = line.strip()
        if not line:
            return None
        try:
            raw = json.loads(line)
        except ValueError:
            return None
        if not isinstance(raw, dict):
            return None
        ledger = UsageLedger() if ledger is None else ledger
        kind = str(raw.get("type", ""))
        session_id = raw.get("thread_id")
        turn_id = raw.get("turn_id")
        if kind == "thread.started":
            return AgentEvent(kind="started", session_id=session_id, raw_type=kind)
        if kind == "turn.started":
            return AgentEvent(kind="started", session_id=session_id, turn_id=turn_id, raw_type=kind)
        if kind in ("turn.failed", "error"):
            error = raw.get("error") or {}
            text = error.get("message", "") if isinstance(error, dict) else str(error)
            return AgentEvent(kind="error", session_id=session_id, turn_id=turn_id,
                              raw_type=kind, text=_clip(text or line), cut=self.cut_of(text))
        if kind in {"item.started", "item.updated", "item.completed"}:
            item = raw.get("item") or {}
            item_type = item.get("type") if isinstance(item, dict) else None
            completed = kind == "item.completed"
            if item_type == "agent_message" and completed:
                return AgentEvent(kind="text", session_id=session_id, turn_id=turn_id,
                                  raw_type=kind, text=str(item.get("text") or ""))
            if item_type == "command_execution":
                failed = item.get("status") == "failed" or bool(item.get("exit_code"))
                return AgentEvent(
                    kind="tool_result" if completed else "tool",
                    raw_type=kind,
                    session_id=session_id, turn_id=turn_id,
                    tool="Shell", tool_id=str(item.get("id") or ""),
                    tool_input=_clip(str(item.get("command") or "")),
                    status=("failed" if failed else "completed") if completed else "running",
                    text=_clip(str(item.get("aggregated_output") or item.get("status") or ""), tail=_CLIP_TAIL),
                )
            if item_type == "file_change":
                changes = item.get("changes") or []
                detail = ", ".join(
                    f"{change.get('kind', 'change')} {change.get('path', '')}"
                    for change in changes if isinstance(change, dict)
                )
                return AgentEvent(
                    kind="tool_result" if completed else "tool", session_id=session_id,
                    turn_id=turn_id, raw_type=kind,
                    tool="Edit files", tool_id=str(item.get("id") or ""),
                    tool_input=_clip(detail), text=_clip(detail) if completed else "",
                    status=("failed" if item.get("status") == "failed" else "completed") if completed else "running",
                )
            if item_type == "mcp_tool_call" and kind != "item.updated":
                step = ItemStep.server_call(item)
                return AgentEvent(
                    kind="tool_result" if completed else "tool", session_id=session_id, turn_id=turn_id, raw_type=kind,
                    tool=step.tool, tool_id=str(item.get("id") or ""), tool_input=summarise_input(step.given),
                    text=_clip(step.answer, tail=_CLIP_TAIL) if completed else "",
                    status=("failed" if step.failed else "completed") if completed else "running",
                )
            if item_type != "error":   # reasoning, what it does on the web (`events` says it, once done): no event of its own kind, still the model's (`TurnOutput`)
                return AgentEvent(kind="other", session_id=session_id, turn_id=turn_id, raw_type=MODEL_ITEM, text=_clip(line, 200))
        if kind == "turn.completed":
            # `usage` is the THREAD's cumulative total — a resumed `exec` reports every earlier
            # turn again (monotonic in all 615 recorded turns) — in OpenAI's meaning: cached and
            # cache-write tokens inside `input_tokens`, reasoning inside `output_tokens`.
            usage = raw.get("usage")
            settled = TokenCounts()
            if (counts := self.USAGE.read(usage)).reported:
                settled, _ = ledger.settle({"": counts}, None)
            return AgentEvent(
                kind="done",
                session_id=session_id, turn_id=turn_id,
                raw_type=kind, usage=settled,
                **ContextGauge.reported({"thinking_tokens": ledger.reasoned(usage.get("reasoning_output_tokens")) if isinstance(usage, dict) else None}),
            )
        return AgentEvent(kind="other", raw_type=kind, text=_clip(line, 200))


class _MediaSessionProvider(Protocol):
    name: str
    binary: str
    native_providers: frozenset[str]
    media_model_field: str
    no_extra_usage_guidance: str

    def available(self) -> bool: ...
    def executable(self) -> str: ...
    def model_id_for(self, model: "Model") -> str: ...
    def can_run(self, model: "Model", env: dict[str, str]) -> bool: ...
    def supports_session_media(self, media_kind: str) -> bool: ...
    def subscription_env(
        self, base: dict[str, str] | None = None, *, temp_dir: Path | None = None
    ) -> dict[str, str]: ...
    async def subscription_authenticated(
        self, env: dict[str, str], *, timeout: float = 10
    ) -> bool: ...
    async def media_isolation_args(
        self, env: dict[str, str], *, cwd: Path, timeout: float
    ) -> tuple[str, ...]: ...
    async def media_cli_version(
        self, env: dict[str, str], *, cwd: Path, timeout: float
    ) -> str: ...
    def media_command(
        self, *, cwd: Path, model: str | None, media_paths: list[Path],
        schema_path: Path | None, schema_json: str | None, mcp_config: Path,
        settings_path: Path, isolation_args: tuple[str, ...] = (),
    ) -> list[str]: ...
    async def run_media_process(
        self, argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float,
        stdin: bytes | None = None,
    ) -> list[AgentEvent]: ...
    def media_result(self, events: list[AgentEvent]) -> _MediaResult: ...


def galaius_invocation() -> list[str]:
    """How a child launches galaius itself: its installed console script, else this interpreter on the package (a
    checkout without one)."""
    exe = shutil.which("galaius")
    return [exe] if exe else [console_python(), "-m", "galaius"]


#: The line `galaius agents turn-end` writes once its CLI's turn has ended (`KeyProgramProvider.parse`): the turn's
#: outcome, error and token usage as the CLI exported them.
TURN_END = "galaius.turn_end"


def turn_end(argv: list[str], export_option: str) -> int:
    """Runs one CLI turn `argv` whose stream marks no end of its own, its output where this process's goes, the CLI asked
    to export its turn (`export_option` <folder>: Vibe's `--output-dir`, an `export.json` there), then writes that export
    as one `TURN_END` line and exits as the CLI did. A turn exporting nothing (it never started) ends on its exit code."""
    with tempfile.TemporaryDirectory(prefix="galaius-turn-") as folder:
        code = subprocess.run([argv[0], export_option, folder, *argv[1:]], check=False).returncode
        try:
            said = json.loads((Path(folder) / "export.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            said = {"outcome": "finished" if code == 0 else "failed", "error": None if code == 0 else f"{Path(argv[0]).name} exited {code}"}
    said = said if isinstance(said, dict) else {}
    line = {"type": TURN_END, "sessionId": said.get("session_id"), **{key: said.get(key) for key in ("outcome", "error", "stop_reason", "usage")}}
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()
    return code


def _toml(value: object) -> str:
    """`value` (a string, bool, number, list or flat table of them) as a TOML value: strings JSON-quoted, which TOML's
    basic strings read the same."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, Mapping):
        return "{ " + ", ".join(f"{json.dumps(str(key))} = {_toml(item)}" for key, item in value.items()) + " }"
    return "[" + ", ".join(_toml(item) for item in value) + "]"


class KeyProgramProvider(AgentProvider):
    """Every key program (core `Provider.key_program`: a provider row whose API key reaches a Chat Completions API), run by
    its one harness (`KEY_HARNESS`, Mistral's Vibe, Apache-2.0) pointed at that row's API on its held key: no vendor has
    code here, each is a subclass `of` its program, made from its row. A run has its own Vibe folder (`run_home`, its
    `VIBE_HOME`) inside the subscription folder holding the key: its config (the row's API, the run's model, galaius's MCP
    server, the tools its role may use: `config`) and its sessions, so a resumed turn finds its session and two runs on one
    key never share a config. Vibe marks no turn's end on its stream: `galaius agents turn-end` runs each turn and writes
    one `TURN_END` line from the export Vibe leaves (`ended`). Exercised 2026-11-09 with Vibe 3.1.0 headless on an
    OpenAI-compatible endpoint: a tool call (write_file), the answer, a resumed second turn remembering the first."""

    #: The provider row this program is (`of`).
    row: ClassVar[Provider]
    binary = KEY_HARNESS
    can_resume = True
    #: Vibe 3.1.0: « The model produced no output within 5 seconds » (its `api_timeout`), the turn's `infrastructure_failure`.
    NO_RESPONSE = re.compile(rf"{AgentProvider.NO_RESPONSE.pattern}|\bmodel produced no output within\b", re.IGNORECASE)
    vocabulary = VIBE_VOCABULARY
    installers = {"posix": ProgramInstaller(url="https://mistral.ai/vibe/install.sh", hosts=frozenset({"mistral.ai"}), shell=("bash",), bin_dirs=("~/.local/bin",))}
    #: Vibe's built-in tools each role tool stands for: a role without it has them refused (`config`); a tool named
    #: nowhere here (todo, skill) always runs, `ask_user_question` never (no one answers a headless turn).
    TOOLS: ClassVar[Mapping[str, tuple[str, ...]]] = MappingProxyType({
        "Read": ("read_file",), "Grep": ("grep",), "Glob": ("grep",), "Write": ("write_file",), "Edit": ("edit",),
        "Bash": ("bash", "bash_output", "bash_stdin", "bash_sessions", "bash_log_file"), "WebFetch": ("web_fetch",),
        "WebSearch": ("web_search",), "Agent": ("task",),
    })
    #: The role tools a read-only run never has.
    WRITES: ClassVar[frozenset[str]] = frozenset({"Write", "Edit", "Bash"})
    #: `export.json`'s `usage`: OpenAI's meaning, cached tokens inside the prompt's.
    USAGE: ClassVar[UsageDialect] = UsageDialect(input=("input_tokens",), output=("output_tokens",), cache_read=("cached_input_tokens",), whole_prompt=True)

    @classmethod
    def of(cls, program: AgentProgram) -> "KeyProgramProvider":
        """The provider of key program `program`, a subclass named after it."""
        row = Provider.by_id(program.provider)
        if row is None or row.api is None or not program.keyed:
            raise ValueError(f"{program.provider} is no key program")
        native = frozenset({row.id, row.api.connection} - {"openai_compatible"})
        # Its own login-folder variable (Vibe's is `VIBE_HOME`, set from it per run: `child_environment`): one program's
        # subscription folder, and the key in it, is never another's.
        return type(f"KeyProgram_{row.id}", (cls,), {"program": program, "row": row, "native_providers": native,
                                                     "auth_home_env": (f"GALAIUS_HOME_{row.id.upper()}",)})()

    @property
    def home_folder(self) -> str:
        return ".vibe"

    def login_keys(self, environment: Mapping[str, str]) -> frozenset[str]:
        return frozenset({self.held.variable})

    def run_home(self, environment: Mapping[str, str]) -> Path:
        """Run `GALAIUS_RUN_ID`'s own Vibe folder inside the login folder `environment` names; that folder itself for a
        launch naming no run."""
        home, run = self.auth_home(environment), environment.get("GALAIUS_RUN_ID")
        return home / "runs" / run if run else home

    def child_environment(self, environment: Mapping[str, str], *, mcp_wait_seconds: float,
                          mcp_connect_seconds: float = 0.0) -> dict[str, str]:
        """Its key set from the login folder (`held_environment`), then Vibe pointed at the run's own folder."""
        return {**super().child_environment(environment, mcp_wait_seconds=mcp_wait_seconds, mcp_connect_seconds=mcp_connect_seconds),
                "VIBE_HOME": str(self.run_home(environment))}

    async def login_status(self, env: dict[str, str], *, timeout: float = 10, expiry: bool = True, named: bool = True) -> LoginStatus:
        """Signed in while its held key is set (`held_environment`): the key's digest is the login; no CLI is asked."""
        key = env.get(self.held.variable, "")
        return LoginStatus(signed_in=True, login=hashlib.sha256(key.encode()).hexdigest()[:16]) if key else LoginStatus(signed_in=False)

    def validate_tool_policy(self, allowed_tools: list[str] | None, denied_tools: tuple[str, ...], *, coarse_accepted: bool = False) -> None:
        """Any restriction holds: each native tool refused one by one (`TOOLS`); galaius's own tools are the ones its server
        serves the run's role."""
        validate_denied_tools(denied_tools)

    def model_name(self, model: str | None) -> str:
        """The vendor's name for `model` (`<row>/<name>` or bare), its row's own model for none."""
        if not model:
            return self.row.api.model
        prefix = f"{self.row.id}/"
        return model[len(prefix):] if model.startswith(prefix) else model

    def refused_tools(self, allowed_tools: list[str] | None, denied_tools: tuple[str, ...], permission_mode: str | None) -> list[str]:
        """Vibe's tools this run never runs: each of a role tool it is not allowed (no list: every one is), is denied, or
        writes in a read-only run, unless another role tool it keeps shares it (Grep, Glob: `grep`); `ask_user_question`
        always (no one answers a headless turn)."""
        read_only = self.touch_of(permission_mode) is TouchScope.READ_ONLY
        kept = {native for tool, natives in self.TOOLS.items() if (allowed_tools is None or tool in allowed_tools) and tool not in denied_tools
                and not (read_only and tool in self.WRITES) for native in natives}
        return sorted({native for natives in self.TOOLS.values() for native in natives} - kept | {"ask_user_question"})

    def config(self, *, model: str, mcp_config: str | None, refused: list[str], reasoning: str | None) -> str:
        """The run's `config.toml`: the row's API on the held key, `model` (thinking at `reasoning`), galaius's MCP server
        (`mcp_config`, Claude Code's JSON shape), `refused` tools never run, nothing of Vibe's own calls home, and no connector of the Mistral account."""
        lines = [f"active_model = {_toml(model)}", *(f"{name} = false" for name in ("enable_update_checks", "enable_auto_update", "enable_telemetry", "enable_notifications", "include_commit_signature", "enable_connectors")),
                 "", "[[providers]]", f"name = {_toml(self.row.id)}", f"api_base = {_toml(self.row.api.chat_base())}", f"api_key_env_var = {_toml(self.held.variable)}",
                 'api_style = "openai"', 'backend = "generic"', "", "[[models]]", f"name = {_toml(model)}", f"provider = {_toml(self.row.id)}", f"alias = {_toml(model)}"]
        if reasoning is not None:
            lines.append(f"thinking = {_toml(self.provider_thinking_level(reasoning))}")
        for name, server in (json.loads(mcp_config).get("mcpServers", {}) if mcp_config else {}).items():
            lines += ["", "[[mcp_servers]]", f"name = {_toml(name)}", 'transport = "stdio"', f"command = {_toml(server['command'])}",
                      f"args = {_toml(server.get('args', []))}", f"env = {_toml(server.get('env', {}))}"]
        for tool in refused:
            lines += ["", f"[tools.{tool}]", 'permission = "never"']
        return "\n".join(lines) + "\n"

    def _turn(self, arguments: list[str], prompt: str) -> list[str]:
        """One headless Vibe turn run by `galaius agents turn-end` (its end said, `TURN_END`); the prompt last, as one
        argument (`on_stdin`)."""
        return [*galaius_invocation(), "agents", "turn-end", "--export-option=--output-dir", "--", self.binary, "--output", "streaming", "--trust", "--auto-approve", *arguments, f"--prompt={prompt}"]

    def command(self, task: str, *, cwd: str, model: str | None, mcp_config: str | None,
                run_id: str, agent: str | None = None, permission_mode: str | None = None,
                allowed_tools: list[str] | None = None, reasoning: str | None = None,
                agent_prompt: str | None = None, denied_tools: tuple[str, ...] = (),
                image_paths: tuple[Path, ...] = (), coarse_accepted: bool = False,
                base_url: str | None = None, environment: Mapping[str, str] | None = None, fence_decides: bool = False) -> list[str]:
        """The run's first turn: its folder's config written (`config`), then `task` (after its role's definition: Vibe has
        no channel of its own for it) in a new session."""
        self.validate_permission_mode(permission_mode)
        home = self.run_home(environment or {})
        home.mkdir(parents=True, exist_ok=True)
        PRIVATE_FILES.write_text(home / "config.toml", self.config(model=self.model_name(model), mcp_config=mcp_config,
                                                                   refused=self.refused_tools(allowed_tools, denied_tools, permission_mode), reasoning=reasoning))
        PRIVATE_FILES.write_text(home / "hooks.toml", "\n".join(("[[hooks]]", 'name = "galaius-folders"', 'type = "pre_tool"', f"match = {_toml(folder_guard.VIBE_TOOLS)}",
                                                                 f"command = {_toml(folder_hook())}", f"timeout = {folder_guard.SECONDS}.0", "")))
        return self._turn(["--workdir", cwd], f"{agent_prompt}\n\n{task}" if agent_prompt else task)

    def resume_command(self, session_id: str, message: str, **_options) -> list[str]:
        """`message` into session `session_id`, under the config its first turn wrote."""
        return self._turn(["--resume", session_id], message)

    def parse(self, line: str, ledger: UsageLedger | None = None) -> AgentEvent | None:
        """One Vibe stream line: the turn's user message starts its session, an assistant message is text, an effect is a
        tool and its result, the `TURN_END` line ends the turn (`done` with its usage, `error` with what stopped it)."""
        try:
            raw = json.loads(line)
        except ValueError:
            return None
        if not isinstance(raw, dict):
            return None
        session = raw.get("sessionId")
        match raw.get("type"), raw.get("role"):
            case "message", "user":
                return AgentEvent(kind="started", session_id=session, raw_type="message")
            case "message", "assistant" if raw.get("generationStatus") == "completed":
                text = "".join(str(block.get("text") or "") for block in raw.get("content") or () if isinstance(block, dict) and block.get("type") == "text")
                return AgentEvent(kind="text", session_id=session, raw_type="message", text=text) if text.strip() else None
            case "effect", _:
                detail, state = raw.get("detail") or {}, raw.get("state") or {}
                status = str(state.get("status") or "")
                display = detail.get("display") or {}
                return AgentEvent(kind="tool_result" if status in ("completed", "failed") else "tool", session_id=session, raw_type="effect",
                                  tool=str(raw.get("title") or detail.get("toolName") or "tool"), tool_id=str(raw.get("id") or ""),
                                  tool_input=_clip(str(display.get("summary") or "")), status="failed" if status == "failed" else "completed" if status else "running",
                                  text=_clip(str(state.get("outputText") or ""), tail=_CLIP_TAIL))
            case TURN_END, _:
                usage = raw.get("usage")
                if raw.get("outcome") != "finished":
                    said = str(raw.get("error") or raw.get("stop_reason") or raw.get("outcome") or "the turn ended without finishing")
                    return AgentEvent(kind="error", session_id=session, raw_type=TURN_END, text=_clip(said), cut=self.cut_of(said))
                settled = TokenCounts()
                if (counts := self.USAGE.read(usage)).reported:
                    settled, _ = (ledger or UsageLedger()).settle({"": counts}, None)
                return AgentEvent(kind="done", session_id=session, raw_type=TURN_END, usage=settled)
        return None



_claude = ClaudeCodeProvider()
PROVIDERS: dict[str, AgentProvider] = {p.name: p for p in (_claude, CodexProvider(), *(KeyProgramProvider.of(program) for program in AGENT_PROGRAMS.values() if program.keyed))}
MEDIA_PROVIDERS: dict[str, _MediaSessionProvider] = {_claude.name: _claude}


def held_environment(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` for one launch: each CLI's held variable (`HeldLoginForm.variable`) set from the subscription folder
    its login variable names when that folder holds a held login, removed otherwise (`held.environment`); less another run's relay
    (`without_relay`)."""
    return held.environment(without_relay(environment), {provider.auth_home_env[0]: provider.held for provider in PROVIDERS.values()
                                           if provider.held is not None and provider.held.variable is not None and provider.auth_home_env})


def program_providers() -> tuple[AgentProvider, ...]:
    """Every agent program's CLI on this PC, in `AGENT_PROGRAMS` order: `PROVIDERS` holds one per program in that order
    (test-guarded), and may hold others beside them (a test double)."""
    return tuple(PROVIDERS[name] for name in AGENT_PROGRAMS)


def provider_for(name: str) -> AgentProvider:
    try:
        return PROVIDERS[name]
    except KeyError:
        known = ", ".join(sorted(PROVIDERS))
        raise ValueError(f"unknown agent provider {name!r} — known providers: {known}") from None


def available_providers() -> list[AgentProvider]:
    """Only the CLIs actually installed — the set a spawn request can legitimately name."""
    return [p for p in PROVIDERS.values() if p.available()]
