"""The owner's own editor conversations on this PC, one kind per agent CLI (`EditorConversations`): those the web offers him
to continue, and one continued here — Claude's: that very session, never a copy beside it (one conversation, one
coordinator), and never written while another process holds it open: his words are then kept for that process, which
reads them at its next step (`galaius.editor_hook`). `MachineAgents` asks every kind in its program's order
(`EditorConversations.every`); a CLI with editor conversations is one subclass naming its provider."""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import json
import logging
import os
import stat
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar
from uuid import UUID, uuid4

from galaius_core import AgentContinueRequest, AgentRefused, HandedFile, MachineAgentAnswer, MachineAgentSession

from galaius.agents import agent_queue, registry as reg
from galaius.agents.host import ConversationRefused
from galaius.agents.messaging import Caller, start_dispatcher
from galaius.agents.providers import AgentProvider, ClaudeCodeProvider, CodexProvider, program_providers
from galaius.agents.run import LAUNCH_STAMP
from galaius import editor_hook
from galaius.diagnostics.redaction import redact
from galaius.host.file_lock import writing
from galaius.machine.web_runs import WebRun

if TYPE_CHECKING:
    from galaius.machine.agents import MachineAgents

logger = logging.getLogger(__name__)

#: Editor conversations offered for continuing: written in the last two weeks, newest first.
EDITOR_SESSIONS_DAYS, EDITOR_SESSIONS_MAX = 14, 40
#: An editor conversation written this recently is open in the editor right now.
EDITOR_LIVE_SECONDS = 120
#: How long the hook's install waits for the other writer of Claude's settings (a prompt install) before it is refused.
SETTINGS_PATIENCE = 30.0
#: How long a session at rest is given to hear what woke it (`ClaudeEditor._wake`) before its settings are touched
#: (`ClaudeEditor.carry_on`): a turn he interrupted ends with no hook of its own to hand over what came meanwhile.
UNHEARD_SECONDS = 6.0
#: How long a session must be found closed before what waits for it goes on here: an editor reloading its window closes a
#: session and opens it again seconds later, and one conversation never has two writers.
CLOSED_SECONDS = 45.0


#: The longest wait between two looks at messages nothing happened to since the look before (`KeptLooks`).
LOOK_SECONDS_MAX = 60.0


class KeptLooks:
    """When the messages kept for his editor are looked at again (`EditorConversations.carry_on`: each look starts his CLI):
    at once when one came, was handed or read, or when a session found closed is due to have its messages opened; else after
    twice the wait before, up to `LOOK_SECONDS_MAX`."""

    def __init__(self) -> None:
        #: Since when each session with something kept was found closed (`carry_on`).
        self.closed: dict[str, float] = {}
        self._seen: tuple[dict[str, float], frozenset[str]] | None = None
        self._last, self._wait = 0.0, 0.0

    def due(self, kept: dict[str, float], now: float) -> bool:
        """`kept`: what is unread now (`editor_hook.unread_files`)."""
        if not kept and not self.closed:
            self._seen = None
            return False
        seen = dict(kept), frozenset(self.closed)
        if seen != self._seen:
            self._seen, self._wait = seen, 0.0
        elif now - self._last < self._wait and not any(self._last < at + CLOSED_SECONDS <= now for at in self.closed.values()):
            return False
        # A message is not judged unheard before `UNHEARD_SECONDS`: a look before that says nothing of it, and is not counted.
        if not kept or max(kept.values()) + UNHEARD_SECONDS <= now:
            self._wait = min(max(self._wait * 2, 15.0), LOOK_SECONDS_MAX)
        self._last = now
        return True


def claude_projects() -> Path:
    """Where the Claude Code of his editor keeps its conversations on this computer, its settings beside it."""
    return Path.home() / ".claude" / "projects"


def inbox_beside(projects: Path) -> Path:
    """Where his words wait for a session open in the editor: beside the settings whose hook reads it."""
    return projects.parent / "galaius" / "editor-inbox"


class EditorConversations(ABC):
    """One CLI's own editor conversations on this PC, as `agents` (the PC's current settings) offers them: those `listed`
    (inside an agent root, never one galaius started), one `continued` here, and the history its run opens with."""

    #: The CLI whose conversations these are.
    provider: ClassVar[type[AgentProvider]]

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if any(kind.provider is cls.provider for kind in EditorConversations.__subclasses__() if kind is not cls):
            raise TypeError(f"{cls.__name__}: {cls.provider.name} already has its editor conversations")

    def __init__(self, agents: MachineAgents) -> None:
        self.agents = agents

    @classmethod
    def every(cls, agents: MachineAgents) -> tuple[EditorConversations, ...]:
        """Each CLI's kind, in its program's order (`program_providers`)."""
        kinds = {kind.provider.name: kind for kind in cls.__subclasses__()}
        return tuple(kinds[provider.name](agents) for provider in program_providers() if provider.name in kinds)

    def session(self, session_id: UUID, root: str, path: str, updated_at: float, title: str, last: str = "") -> MachineAgentSession:
        """One of them as the web lists it, its words redacted."""
        secrets = self.agents.secrets
        return MachineAgentSession(session_id=session_id, provider=self.provider.name, title=redact(title, secrets)[:400], last=redact(last, secrets)[:400],
                                   root=root, path=path, updated_at=updated_at, live=time.time() - updated_at < EDITOR_LIVE_SECONDS)

    @abstractmethod
    async def listed(self) -> tuple[MachineAgentSession, ...]:
        """Those offered here, newest first."""

    @abstractmethod
    async def continued(self, request: AgentContinueRequest) -> MachineAgentAnswer | None:
        """`request.session_id` continued here with its text; None: no conversation of this CLI's offered here."""

    def history(self, session_id: UUID, before: float) -> tuple[str, ...]:
        """The conversation a run continues as stream lines its transcript reads (what he typed, what it answered) until
        `before` (the run's start: its own turns are its own lines), the run opening where the editor left off; none when
        the run carries its history itself."""
        return ()

    def refuse_open(self, session_id: UUID, besides: int | None = None) -> None:
        """Raise `AgentRefused` when a live process other than `besides` (the run's own turn) holds `session_id` open — his
        editor, a terminal — or when this CLI cannot say: a turn written beside it would split the conversation in two. A
        CLI whose continued conversation is never his own session (a copy) raises nothing."""

    def hooked(self) -> None:
        """This CLI's sessions run the hook that hands them what is kept for them; raises `AgentRefused` when they cannot.
        A CLI with no such hook: `keep_as` refuses."""

    def ready(self) -> None:
        """At this client's start and each update: `hooked`, before the first message of his needs it, where this CLI has
        been used here and he lets the web continue his conversations. Raises as `hooked`."""

    def carry_on(self, closed: dict[str, float], now: float) -> list[str]:
        """What is kept for a session of his and still unread, looked at again (the client's own pass, every few seconds): a
        session at rest that did not hear is woken once more; one whose editor closed has its messages opened here, each a
        turn of the run holding it. `closed`: since when each such session was found closed, kept by the caller between two
        looks. The runs a turn was opened for."""
        return []

    def go_on(self, run: reg.AgentRun) -> list[str]:
        """What is kept for the session `run` continues, no editor holding it any more, opened here in the order sent; the runs
        a turn was opened for."""
        return []

    def keep_as(self, run: reg.AgentRun, text: str, message_id: str, *, who: str, own: str = "") -> None:
        """`text` (whole, as its turn would have read it) kept for the process holding `run`'s session open (its hook there:
        `hooked`), under the heading of `who` wrote it, `own` his part of it (`editor_hook.Kept`): the queue's own way in (`EditorTurn`)."""
        raise AgentRefused("in_editor", "this conversation is open in your editor on this computer: write to it there")

    def waiting(self, run: reg.AgentRun) -> frozenset[str]:
        """The ids of his messages kept for the process holding `run`'s conversation open (`kept`) that it has not been
        handed yet: sent, not read."""
        return frozenset()

    def taken_back(self, run: reg.AgentRun, message_id: str) -> bool:
        """His message `message_id`, kept for the process holding `run`'s conversation, removed before that process was handed
        it; False: it holds none of that id."""
        return False

    def kept(self, run: reg.AgentRun, text: str, *, request_id: UUID, media: tuple[str, ...] = (), files: tuple[HandedFile, ...] = (), origin: str | None = None, own_words: str = "") -> MachineAgentAnswer | None:
        """His words to the conversation `run` continues, kept for the process that holds it open (`refuse_open` refused):
        that process reads them at its next step, nothing is written beside it. `origin`: who wrote them, as the server's
        signed request says (`AgentMessageSpec.origin`); only `typed`, and the `own_words` of a carried one, are handed on as the person's own. None: this CLI has
        no way to hand them over, and the refusal stands."""
        return None


class ClaudeEditor(EditorConversations):
    """Claude Code's transcript files (`MachineAgents.editor_projects`); one continued here is resumed itself, in the
    conversation's folder read HERE from its file — or, open in his editor, handed his words by its own process
    (`kept`): its sessions run the hook this installs in Claude's own settings (`hooked`)."""

    provider = ClaudeCodeProvider
    #: One run made per editor session kept for (`_at_rest`), and one writer of Claude's settings (`hooked`), in this process.
    _lock: ClassVar[threading.Lock] = threading.Lock()

    async def listed(self) -> tuple[MachineAgentSession, ...]:
        if self.agents.continue_conversations:
            try:
                await asyncio.to_thread(self.hooked)   # sessions opened from now on read what he sends them from the web
            except AgentRefused:
                logger.warning("editor conversations: the hook that hands them a web message is not installed", exc_info=True)
        return await asyncio.to_thread(self._listed)

    @property
    def inbox(self) -> Path:
        return inbox_beside(self.agents.editor_projects)

    def hooked(self) -> None:
        """Claude's own settings (beside its conversations) run `galaius.editor_hook` in every session of his, at each
        event a kept message is handed at — this installation's one group per event, replaced when its command changed (an
        upgrade's runtime), every other group and setting left as found. Raises `AgentRefused` when the settings cannot be
        read or written: a message kept with no hook to hand it would never be read."""
        settings = self.agents.editor_projects.parent / "settings.json"
        # -I: the hook runs in whatever shell his editor was started from; its PYTHONPATH and folder load nothing here.
        argv = [reg.active_interpreter(), "-I", "-m", editor_hook.__name__, str(self.inbox)]
        try:
            settings.parent.mkdir(parents=True, exist_ok=True)
            # One writer at a time with the prompt install, which merges its own hooks into the same file.
            with self._lock, writing(settings, patience=SETTINGS_PATIENCE):
                self._write_groups(settings, {event: self._group(event, argv) for event in editor_hook.EVENTS})
        except (OSError, ValueError) as error:
            raise AgentRefused("in_editor", "this conversation is open in your editor on this computer, and this computer "
                                            "cannot hand it your message there: write to it there") from error

    def _group(self, event: str, argv: list[str]) -> dict[str, object]:
        """This installation's hook at `event`. A waking one runs in the background and opens a turn (`asyncRewake`); its group
        names no file: Claude Code watches those a session's start told it (`editor_hook.wake_file`)."""
        command = editor_hook.command(argv, self.inbox, always=event == "SessionStart")   # a start says whose words these are
        wakes = {"asyncRewake": True, "timeout": 60} if event in editor_hook.WAKE_EVENTS else {}
        return {**({"matcher": "*"} if event == "PostToolUse" else {}), "hooks": [{"type": "command", "command": command, **wakes}]}

    @classmethod
    def _write_groups(cls, settings: Path, wanted: dict[str, dict[str, object]]) -> None:
        """`settings` (its writers' lock held) with exactly `wanted` of this installation's own groups, one per event, every
        other group and setting left as found; written only when that changes something."""
        target = settings.resolve()   # a settings file that is a link stays one: its target is what is written
        current = json.loads(target.read_text(encoding="utf-8")) if target.exists() else {}
        hooks = current.setdefault("hooks", {}) if isinstance(current, dict) else None
        if not isinstance(hooks, dict):
            raise ValueError("Claude's settings are not an object with hooks")
        changed = False
        for event in dict.fromkeys((*wanted, *hooks)):
            groups = hooks.get(event, [])
            if not isinstance(groups, list):
                if event in wanted:
                    raise ValueError("Claude's settings hold hooks this cannot read")
                continue
            ours = [wanted[event]] if event in wanted else []
            if [item for item in groups if cls._ours(item)] != ours:
                hooks[event], changed = [*(item for item in groups if not cls._ours(item)), *ours], True
                if not hooks[event]:
                    del hooks[event]
        if not changed:
            return
        draft = target.with_name(f".{target.name}.galaius-{os.getpid()}")
        descriptor = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(current, indent=2, sort_keys=True) + "\n")
        os.replace(draft, target)

    @classmethod
    def unhook(cls, settings: Path) -> None:
        """This installation's hook out of Claude's `settings` (the computer left its account); a file this cannot read is left."""
        if settings.is_file():
            with cls._lock, writing(settings, patience=SETTINGS_PATIENCE):
                cls._write_groups(settings, {})

    def ready(self) -> None:
        if self.agents.continue_conversations and self.agents.editor_projects.parent.is_dir():
            self.hooked()

    @staticmethod
    def _ours(group: object) -> bool:
        """Whether a hook group of Claude's settings is this installation's own (`hooked`): its one hook, alone — a group
        that also holds a hook of his is his, and is left whole."""
        hooks = group.get("hooks") if isinstance(group, dict) else None
        return isinstance(hooks, list) and len(hooks) == 1 and isinstance(hooks[0], dict) and editor_hook.__name__ in str(hooks[0].get("command", ""))

    async def continued(self, request: AgentContinueRequest) -> MachineAgentAnswer | None:
        return await asyncio.to_thread(self._continued, request)

    def history(self, session_id: UUID, before: float, keep: int = 40) -> tuple[str, ...]:
        try:
            path = self._file(session_id)
        except PermissionError:
            return ()
        size = path.stat().st_size
        with path.open("rb") as handle:
            handle.seek(max(0, size - 1024 * 1024))
            tail = handle.read()
        said: list[str] = []
        for line in tail.splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            kind, message = value.get("type"), value.get("message") or {}
            text = redact(self.said_text(message.get("content")).strip(), self.agents.secrets)
            if not text or value.get("isMeta") or (kind == "user" and text.startswith("<")):
                continue
            at = value.get("timestamp")
            try:
                moment = calendar.timegm(time.strptime(str(at)[:19], "%Y-%m-%dT%H:%M:%S")) if at else 0.0  # UTC (`…Z`)
            except ValueError:
                moment = 0.0
            if moment >= before:
                break
            if kind == "user":
                said.append(json.dumps({"kind": "prompt", "text": text[:8000], "at": moment}))
            elif kind == "assistant":
                said.append(json.dumps({"kind": "text", "text": text[:20000], "at": moment}))
        return tuple(said[-keep:])

    def _files(self, session_id: UUID) -> list[Path]:
        return [path for path in self.agents.editor_projects.glob(f"*/{session_id}.jsonl") if path.is_file() and not path.is_symlink()]

    def _file(self, session_id: UUID, found: list[Path] | None = None) -> Path:
        found = self._files(session_id) if found is None else found
        if len(found) != 1:
            raise PermissionError("this conversation is not on this computer")
        return found[0]

    @staticmethod
    def said_text(value: object) -> str:
        """The plain text of a Claude transcript message's `content` (a string, or text blocks)."""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(str(block.get("text") or "") for block in value if isinstance(block, dict) and block.get("type") == "text")
        return ""

    def _read(self, path: Path) -> tuple[str, str, str, str]:
        """(its folder, its title — Claude's own, else its first prompt — its first prompt, its last
        reply) from the conversation file's two ends."""
        size = path.stat().st_size
        with path.open("rb") as handle:
            head = handle.read(256 * 1024)
            handle.seek(max(0, size - 256 * 1024))
            tail = handle.read()
        cwd, first, last, titled = "", "", "", ""
        for line in head.splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            titled = titled or (str(value.get("aiTitle") or "") if value.get("type") == "ai-title" else "")
            cwd = cwd or str(value.get("cwd") or "")
            message = value.get("message") or {}
            text = self.said_text(message.get("content")) if value.get("type") == "user" and not value.get("isMeta") else ""
            if not first and text.strip() and not text.lstrip().startswith("<"):
                first = text.strip()
            if cwd and first and titled:
                break
        for line in reversed(tail.splitlines()):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if value.get("type") == "assistant" and (text := self.said_text((value.get("message") or {}).get("content")).strip()):
                last = text
                break
        return cwd, titled or first, first, last

    def _listed(self) -> tuple[MachineAgentSession, ...]:
        """Its conversations written in the last two weeks whose folder lies inside an agent root, newest first; none that
        galaius itself started."""
        since = time.time() - EDITOR_SESSIONS_DAYS * 86400
        files = []
        for path in self.agents.editor_projects.glob("*/*.jsonl"):
            try:
                facts = path.lstat()
            except OSError:
                continue
            if stat.S_ISREG(facts.st_mode) and facts.st_mtime >= since:
                files.append((facts.st_mtime, path))
        found = []
        # A session galaius launched is not his; one it continues in place still is (`WebRun.source`).
        launched = reg.session_ids() - {str(item.source) for item in self.agents.runs.read() if item.kind == "continued" and item.source}
        for updated, path in sorted(files, reverse=True):
            try:
                session_id = UUID(path.stem)
            except ValueError:
                continue
            if path.stem in launched:
                continue  # a session galaius launched (an agent run, a continued copy), not the owner's
            cwd, title, first, last = self._read(path)
            root, where = self.agents.place(cwd)
            if not root or first.startswith(LAUNCH_STAMP):
                continue
            found.append(self.session(session_id, root, where, updated, title, last))
            if len(found) >= EDITOR_SESSIONS_MAX:
                break
        return tuple(found)

    def refuse_open(self, session_id: UUID, besides: int | None = None) -> None:
        try:
            held = [item for item in ClaudeCodeProvider().live_sessions() if item.get("sessionId") == str(session_id) and item.get("pid") != besides]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as error:
            raise AgentRefused("in_editor", "this computer cannot tell whether your editor has this conversation open; "
                                            "write to it there") from error
        if held:
            raise AgentRefused("in_editor", "this conversation is open in your editor on this computer: write to it there, "
                                            "or close it there and send this again")

    def _continuing(self, session_id: UUID) -> reg.AgentRun | None:
        """The run of ours that continues his session `session_id` itself, its newest: his next words go to it."""
        for item in reversed(self.agents.runs.read()):
            if item.kind == "continued" and item.source == session_id and (run := reg.get_run(str(item.run_id))) is not None \
                    and run.provider_session_id == str(session_id):
                return run
        return None

    def _continued(self, request: AgentContinueRequest) -> MachineAgentAnswer | None:
        """His editor conversation continued HERE, itself (Claude's `--resume`, never a fork: one conversation, one
        coordinator), in the conversation's own folder, only when it lies inside an agent root. Asked again, it goes to the
        run already continuing it. While another process holds it open (his editor: `refuse_open`, checked by every
        turn), nothing is written beside it: his words are kept for that process (`kept`)."""
        if not (found := self._files(request.session_id)):
            return None
        agents = self.agents
        # Who wrote it, and which of its words are his, where its server says (`AgentMessageSpec.origin`).
        wrote = {"origin": getattr(request, "origin", None), "own_words": getattr(request, "own_words", "")}
        # Asked of the server first: a file it no longer holds refuses the message before a run is made for it.
        with agents._pulled(request.files) as pulled:
            if (run := self._continuing(request.session_id)) is not None:
                return agents.continue_turn(run, request.text, request_id=request.id, media=reg.RunMedia.keep(run.run_id, request.images), files=reg.RunFiles.attach(run.run_id, pulled), **wrote)
            root, where, first = self._placed(request.session_id, found)
            try:
                self.refuse_open(request.session_id)
            except AgentRefused as refused:
                if refused.refusal.reason != "in_editor":
                    raise
                from galaius.machine.agents import require_continue  # noqa: PLC0415 - that module imports this one

                require_continue(agents.continue_conversations)   # before a run is made or a setting written for it
                run = self._at_rest(request, root, where, first)
                return self.kept(run, request.text, request_id=request.id, media=reg.RunMedia.keep(run.run_id, request.images), files=reg.RunFiles.attach(run.run_id, pulled), **wrote)
            agents.runs.refuse_full(request)
            folder = agents.folder(root, where)
            run = reg.AgentRun(run_id=str(uuid4()), provider=self.provider.name, name="Editor conversation", task=redact(first, agents.secrets)[:500] or request.text[:500],
                               cwd=str(folder), project=reg.project_for(str(folder)), permission_mode=agents.permission, session_id=agents.session,
                               continues_session=str(request.session_id), provider_session_id=str(request.session_id), started_at=time.time(), status="running")
            reg.save_run(run)
            agents.runs.add(WebRun(run_id=UUID(run.run_id), root=root, path=where, kind="continued", source=request.session_id))
            agents.continue_turn(run, request.text, request_id=request.id, first=True, media=reg.RunMedia.keep(run.run_id, request.images), files=reg.RunFiles.attach(run.run_id, pulled), **wrote)
            return MachineAgentAnswer(request_id=request.id, run_id=UUID(run.run_id))

    def _placed(self, session_id: UUID, found: list[Path]) -> tuple[str, str, str]:
        """(its agent root, its path there, its first prompt) for a conversation this computer opens to agents; refused
        when its folder is not one."""
        cwd, first, _, _ = self._read(self._file(session_id, found))
        root, where = self.agents.place(cwd)
        if not root:
            raise AgentRefused("folder_closed", "this conversation's folder is not one this computer opens to agents")
        return root, where, first

    def _at_rest(self, request: AgentContinueRequest, root: str, where: str, first: str) -> reg.AgentRun:
        """The run that continues his session, made at rest (no turn of its own) when there is none: the web has the one
        conversation to show his kept words in, and his next words find it (`_continuing`)."""
        agents = self.agents
        with self._lock:
            if (run := self._continuing(request.session_id)) is not None:
                return run
            folder, now = agents.folder(root, where), time.time()
            run = reg.AgentRun(run_id=str(uuid4()), provider=self.provider.name, name="Editor conversation", task=redact(first, agents.secrets)[:500] or request.text[:500],
                               cwd=str(folder), project=reg.project_for(str(folder)), permission_mode=agents.permission, session_id=agents.session,
                               continues_session=str(request.session_id), provider_session_id=str(request.session_id), started_at=now, finished_at=now,
                               status="done", exit_code=0)
            reg.save_run(run)
            agents.runs.add(WebRun(run_id=UUID(run.run_id), root=root, path=where, kind="continued", source=request.session_id))
            return run

    def waiting(self, run: reg.AgentRun) -> frozenset[str]:
        """Kept, or handed to the session and not in its own transcript (`editor_hook.settle`): never read on a hook's word."""
        if run.provider != self.provider.name or not run.provider_session_id:
            return frozenset()
        return editor_hook.settle(self.inbox, run.provider_session_id, self._transcript(run.provider_session_id))

    def keep_as(self, run: reg.AgentRun, text: str, message_id: str, *, who: str, own: str = "") -> None:
        name = message_id if editor_hook._MESSAGE.fullmatch(message_id) else hashlib.sha256(message_id.encode()).hexdigest()
        editor_hook.keep(self.inbox, str(run.provider_session_id), name, text, who=who, own=own, run=run.run_id, ref=message_id)
        self._wake(run)

    def _wake(self, run: reg.AgentRun) -> None:
        """The session `run` continues, woken for what was just kept for it when it is at rest; at work, it reads it at its next
        step by itself. Never a reason to refuse a message already kept: the client's pass looks again (`carry_on`)."""
        try:
            if self._read_there(run) == "turn_end" and not editor_hook.ring(self.inbox, str(run.provider_session_id)):
                self._touch()
        except OSError:
            logger.warning("the editor session of run %s was not woken for the message kept for it", run.run_id[:8], exc_info=True)

    def _touch(self) -> None:
        """Claude's settings file touched, nothing in it changed: every open session looks for a message of its own
        (`editor_hook.WAKE_EVENTS`), the only thing one opened before the hook was there hears."""
        settings = self.agents.editor_projects.parent / "settings.json"
        if settings.exists():
            os.utime(settings)

    def _unsettled(self) -> dict[str, float]:
        """What is kept or handed and still unread (`editor_hook.unread`), what each session's own transcript shows read first
        (`editor_hook.settle`): nothing else settles a message his open editor was handed while no page reads that conversation."""
        for session_id in editor_hook.unread(self.inbox):
            editor_hook.settle(self.inbox, session_id, self._transcript(session_id))
        return editor_hook.unread(self.inbox)

    def _transcript(self, session_id: str) -> Path | None:
        try:
            return self._file(UUID(session_id))
        except (PermissionError, ValueError):
            return None

    def carry_on(self, closed: dict[str, float], now: float) -> list[str]:
        waits = self._unsettled() if self.agents.continue_conversations and self.inbox.is_dir() else {}
        for session_id in set(closed) - set(waits):
            del closed[session_id]
        if not any(now - at >= UNHEARD_SECONDS for at in waits.values()):
            return []
        live = {str(item.get("sessionId")): item for item in ClaudeCodeProvider().live_sessions()}   # raises: nothing is known, nothing is moved
        opened = []
        for session_id, at in waits.items():
            held = live.get(session_id)
            if held is not None:
                closed.pop(session_id, None)
                # Once per message: the time of that touch says it was done.
                kept = editor_hook.waiting(self.inbox, session_id)
                heard_by = max((path.stat().st_mtime for path in kept if path.exists()), default=now) + UNHEARD_SECONDS
                if held.get("status") != "busy" and heard_by <= now and (self.agents.editor_projects.parent / "settings.json").stat().st_mtime < heard_by:
                    self._touch()
                continue
            if now - closed.setdefault(session_id, now) < CLOSED_SECONDS or (run := self._continuing(UUID(session_id))) is None:
                continue
            opened.extend(self.go_on(run))
        return opened

    def go_on(self, run: reg.AgentRun) -> list[str]:
        if run.provider != self.provider.name or not run.provider_session_id or not self.inbox.is_dir():
            return []
        # One its transcript shows anywhere is read, whatever became of the hook that handed it: never sent again as a turn.
        editor_hook.settle(self.inbox, run.provider_session_id, self._transcript(run.provider_session_id), whole=True)
        opened = []
        for message in editor_hook.leave(self.inbox, run.provider_session_id):
            holder = message.run or run.run_id
            if agent_queue.queue_kept(holder, message.ref, typed=message.who == editor_hook.PERSON, own=message.own):
                # Gone from here before its turn may start: an editor opened again meanwhile is handed it anew (`keep_as`).
                message.path.unlink(missing_ok=True)
                opened.append(holder)
        for holder in dict.fromkeys(opened):
            if (refused := start_dispatcher(holder, Caller.environ(None))) is not None:
                logger.warning("%s; its queue is swept again shortly", refused)   # `agent_queue.revive_orphans`
        return opened

    def kept(self, run: reg.AgentRun, text: str, *, request_id: UUID, media: tuple[str, ...] = (), files: tuple[HandedFile, ...] = (), origin: str | None = None, own_words: str = "") -> MachineAgentAnswer | None:
        self.hooked()   # first: kept with no hook to hand them over, his words would never be read
        who, own = editor_hook.wrote(origin, own_words)
        kept = self.agents.keep_for_editor(run, text, request_id=request_id, inbox=self.inbox, media=media, files=files,
                                           reads_at="editor" if origin is not None else self._read_there(run), who=who, own=own)
        self._wake(run)
        return kept

    @staticmethod
    def _read_there(run: reg.AgentRun) -> ReadsAt:
        """When the session reads kept words, for a server released before `ReadsAt` had `editor` (it says no `origin`): at
        work, after its next tool call; at rest (or unknown), when its next turn opens."""
        try:
            busy = any(item.get("sessionId") == run.provider_session_id and item.get("status") == "busy" for item in ClaudeCodeProvider().live_sessions())
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            busy = False
        return "next_step" if busy else "turn_end"

    def taken_back(self, run: reg.AgentRun, message_id: str) -> bool:
        return run.provider == self.provider.name and editor_hook.take_back(self.inbox, run.provider_session_id or "", message_id)


class CodexEditor(EditorConversations):
    """Codex's threads (its app server, `MachineAgents.sessions`). Continuing one opens a session (a copy that asks before
    acting, `thread/fork`), so both opt-ins apply; without them, or with Codex unavailable here, there are none."""

    provider = CodexProvider

    async def listed(self) -> tuple[MachineAgentSession, ...]:
        agents = self.agents
        if not (agents.continue_conversations and agents.answer_approvals and agents.sessions is not None):
            return ()
        route, _, _ = await agents.sessions.route()
        if route is None:
            return ()
        try:
            rows = await (await agents.sessions.host()).threads(route)
        except (ConversationRefused, ConnectionError, ValueError) as error:
            logger.warning("codex conversations unavailable: %s", error)
            return ()
        launched = await asyncio.to_thread(reg.session_ids)
        found = []
        for row in rows:
            root, where = agents.place(str(row.get("cwd") or ""))
            try:
                thread_id = UUID(str(row["id"]))
            except ValueError:
                continue
            if not root or row.get("originator") == "galaius" or str(thread_id) in launched:
                continue
            found.append(self.session(thread_id, root, where, float(row.get("updatedAt") or 0), str(row.get("preview") or "")))
        return tuple(found)

    async def continued(self, request: AgentContinueRequest) -> MachineAgentAnswer | None:
        """It keeps the conversation's history, asks before acting like any session, and the original is never written.
        Its folder is read HERE from Codex's own record, inside an agent root."""
        found = next((item for item in await self.listed() if item.session_id == request.session_id), None)
        if found is None:
            return None
        agents = self.agents
        assert agents.sessions is not None
        folder = await asyncio.to_thread(agents.folder, found.root, found.path)
        await asyncio.to_thread(agents.runs.refuse_full, request)
        route, _, reason = await agents.sessions.route()
        if route is None:
            raise PermissionError(reason)
        try:
            # Kept under the conversation he continues: its copy has no name before it is made.
            files = await asyncio.to_thread(agents._attach, str(request.session_id), request.files)
            with agents.staged(request.images) as images:
                # A copy knows nothing of the copies made before it: their turns, sent apart from his words, go ahead of them here.
                said = await asyncio.to_thread(reg.RunFiles.mentioned, "".join((getattr(request, "preface", ""), request.text)), str(request.session_id), files)
                run = await (await agents.sessions.host()).fork(str(request.session_id), said, folder, route_id=route, model=None, media=images)
        except ConversationRefused as error:
            raise RuntimeError(str(error)) from error
        await asyncio.to_thread(reg.mark_continues, run.run_id, str(request.session_id))
        await asyncio.to_thread(agents.runs.add, WebRun(run_id=UUID(run.run_id), root=found.root, path=found.path, kind="session"))
        return MachineAgentAnswer(request_id=request.id, run_id=UUID(run.run_id))
