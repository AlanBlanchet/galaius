"""The machine's link to the server: connect, serve, receive."""

import asyncio
import faulthandler
import getpass
import hmac
import json
import logging
import os
import random
import signal
import threading
import time
import sys
import traceback
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from uuid import UUID
import websockets
from pydantic import SecretStr, ValidationError
from galaius_core import PcFeature, PcFeatures, AGENT_IMAGES_WIRE, PROJECTS_ROOT, MachineCommand, MachineCommandResult, MachineTokenSwap
from galaius_core.wire import fitted
from galaius.agents.limits.subscription_watch import SubscriptionWatch
from galaius.host.processes import SparedMemory, shell_path
from galaius.host.suspend import SuspendClock
from galaius.account.address import ServerAddress
from galaius.account.app_language import AppLanguage
from galaius.machine.agents import AgentSpawns, LogRing
from galaius.machine.presence import PresenceFiles, PresenceWatch
from galaius.machine.programs import AgentPrograms
from galaius.machine.projects import relocate
from galaius.machine.projects.workspaces import MachineWorkspaces, WorkspaceJobs
from galaius.agents.run import load_policy
from galaius.agents.turns.followup import FollowUps
from galaius.agents.limits.warm import WarmStart
from galaius.agents.turns.session_stops import SETTINGS_OK, SessionStops
from galaius.agents import registry as reg
from galaius.desktop.screen.trust import ScreenEnd
from galaius.workflows.functions import PermissionLevel
from galaius.upgrade.quiet import QuietPoint, UpgradeReady
from galaius.upgrade.store import RuntimeStore
from galaius.isolation.fence import available
from galaius.machine.peer.broker import PeerBroker
from galaius.cli.preloaded import Preloaded
from galaius.machine.peer.link import PeerLink
from galaius.machine.peer.seal import INSTANCE, PeerSeal
from galaius.machine.peer.switch import PeerSwitch
from galaius.machine.places.levels import BrowseBudget
from galaius.machine.places.place_reviews import PlaceReviews

from galaius.machine.connection import inventory, logs, problems, signing, transport
from galaius.machine.connection.answers import Answers
from galaius.machine.connection.link.answered import Answered
from galaius.machine.connection.link.beats import Beats
from galaius.machine.connection.link.behind import Behind, BehindSocket, LinkGone, NativeLink, TokenRefused
from galaius.machine.connection.commands import Commands
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.faults import EnrollmentChanged, Paused, TokenSwapped, Woke, said_of
from galaius.machine.connection.logs import JsonLines

from galaius.machine.connection.script import ScriptRuntime
from galaius.machine.connection.upkeep import Upkeep
from galaius.machine.connection.watches import Watches

logger = logging.getLogger(__package__)
#: Seconds this PC's loop may answer nothing before it is said (`Runner._watch_loop_lag`): under the 20 s after which the server drops the link.
LOOP_LAG_SECONDS = 5.0
#: Seconds the loop may answer nothing before every thread's stack is written (`Runner._watch_loop_lag`): under the server's ping window.
STALL_DUMP_SECONDS = 10.0
#: Bytes the stall file may reach before it starts over (one stall's stacks are a few tens of KB).
STALL_FILE_BYTES = 5_000_000
#: Stall files of earlier link processes kept (one per process).
STALL_FILES_KEPT = 5


def stall_file():
    """The file a stalled loop's stacks go to (`MachineRunner._watch_loop_lag`), opened for appending with a dated header per opening, started
    over past `STALL_FILE_BYTES`; None when it cannot be opened (a stall is then only said, as before)."""
    path = reg.agents_dir().parent / "loop-stalls" / f"machine-{os.getpid()}.txt"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # The files of earlier links (one per process): the newest STALL_FILES_KEPT stay.
        for old in sorted(path.parent.glob("machine-*.txt"), key=lambda each: each.stat().st_mtime)[:-STALL_FILES_KEPT]:
            old.unlink(missing_ok=True)
        stalls = open(path, "w" if path.exists() and path.stat().st_size > STALL_FILE_BYTES else "a", encoding="utf-8")
        stalls.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} pid {os.getpid()}: each block below is every thread's stack, written once the loop "
                     f"answered nothing for {STALL_DUMP_SECONDS:.0f} s\n")
        stalls.flush()
        return stalls
    except OSError as error:
        logger.warning("loop stalls will not be traced (%s): %s", path, error)
        return None


class MachineRunner(Answers, Commands, Upkeep, Watches):
    reconnect_seconds = (1, 2, 5, 10, 20)
    #: How many refusals of its token in a row stop the connection for good (the service is not restarted after a clean stop): one answer from a server
    #: mid-deploy or a proxy is not a revoked PC, so it asks again after the usual waits (about 8 s in all) before it believes it.
    refusal_tries = 4
    #: After the server said it restarts (close 1012) or a gateway answered for it mid-deploy (HTTP 502/503/504): tried
    #: again every `restart_retry_seconds`, plus up to a second at random so its computers do not all knock at once, for
    #: `restart_window_seconds`; then `reconnect_seconds`. One PC over 14 days (2026-11-14): 185 closes 1012, 16 gaps
    #: over 20 s (most 139 s) while the backoff had grown to 20 s by the time the server was back.
    restart_retry_seconds = 2.0
    restart_window_seconds = 180.0
    #: Failed tries in a row (about 10 s with `reconnect_seconds`) before its page is told why.
    report_after_failures = 3
    #: How long the next try waits on that report at most (`transport.off_loop`; 2026-12-09 it waited 9 min for a thread of the loop's
    #: shared pool, its POST answering at once when it ran, and the link stayed down with it).
    problem_within = 30.0
    #: How long a try waits for its socket (name resolved, TCP open; `transport.opened`), then as long again for the handshake.
    open_within = 10.0
    #: How often a link that holds nothing looks whether it is to be held the other way (`NativeLink.due`).
    link_look_seconds = 10.0

    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or self.default_config_path()
        #: What the last failed channel try met, and the last crash its page was told of (each said once).
        self._last_failure = ""
        self._reported_crash = ""
        #: Set by `ask_stop`; `_started`: when this link began, a stop asked before it never counts.
        self._stop, self._started = asyncio.Event(), time.time()
        #: The native link this runner works behind (`Behind`); None: it holds its link itself.
        self.behind: Behind | None = None
        #: The last beat that raised (said once per cause, `_beat_said`).
        self._beat_fault = ""
        self._sequences = {}
        self._workers = {}
        #: File queries being answered (held so the loop does not drop them mid-answer).
        self._queries: set[asyncio.Task] = set()
        self._screen_desk = None
        self._service_desk = None
        self._agent_requests = {}
        self._agent_answers = {}
        self._answered = Answered()
        self._sessions = None
        #: Commands being executed now (0 or 1: one worker runs them in order).
        self._executing = 0
        self._quiet = QuietPoint.current()
        #: The server closed the connection to restart (1012): ask for a release check once it is back.
        self._server_restarted = False
        self._log_ring = LogRing()
        logging.getLogger("galaius").addHandler(self._log_ring)
        self._runs_unreadable = None
        self._runs_working = None
        self._runs_looking = None
        #: Tokens this runner held before a swap (`take_token_swap`): still masked in every kept line.
        self._spent_tokens: tuple[str, ...] = ()
        self._settings_detail, self._settings_refused = "", 0
        self._workspace_jobs = WorkspaceJobs(path=self.config_path.with_name("machine-workspaces.json"))
        self.presence = PresenceWatch(files=PresenceFiles(folder=self.config_path.parent))
        self._presence_lock = None
        #: Staged writes waiting for the owner's review, and the web's whole-PC browse budget.
        self.reviews = PlaceReviews.default()
        self._subscriptions = SubscriptionWatch()
        self.browse_budget = BrowseBudget()
        #: The agent child started ahead of the next web start (`WarmStart`), and of the next turn of
        #: the runs whose turn ended last (`FollowUps`).
        self.warm = WarmStart()
        self.followups = FollowUps()
        #: Cross-PC dispatch: this runner's calls to its server on the live channel, the seal of its last accepted hello, and the local endpoint
        #: its CLI and MCP server ask through (`galaius.machine.peer`).
        self.peer_link = PeerLink()
        self.peer_seal = PeerSeal(self.config_path.with_name("peer-seal"))
        self.app_language = AppLanguage(path=self.config_path.with_name("app-language"))
        self.peer_broker = PeerBroker(self.peer_link, PeerBroker.socket_path(self.config_path))
        #: The agent programs the owner installs from the web, and their sign-in (`AgentPrograms`).
        self.programs = AgentPrograms(environment=inventory.system_environment(), log_path=self.config_path.with_name("agent-programs.log"),
                                      active=lambda name: load_policy().provider_active(name), usage=self._subscriptions.login_usage)

    #: A stop asked (`ask_stop`) ends this process after this long, whatever it is still doing: it says it leaves first.
    stop_seconds: float = 5.0

    def ask_stop(self) -> None:
        """A stop asked on purpose (SIGTERM: systemd's stop, the detached service's; Windows: `stop_asked` from its service): the link says
        `leaving: stopping`, so its server shows it offline at once, then this process ends within `stop_seconds`."""
        if self._stop.is_set():
            return
        self._stop.set()
        threading.Timer(self.stop_seconds, os._exit, (0,)).start()

    async def _until_stop(self) -> None:
        """Returns once a stop is asked: by `ask_stop`, or by this computer's service (`MachineService.stop_asked`, its stopped file). Read
        on the loop itself, never on its shared pool: work there can fill it for minutes (2026-12-17: a stop that never got read)."""
        from galaius.machine.service import MACHINE_SERVICE   # circular: service imports this runner
        while not self._stop.is_set():
            if MACHINE_SERVICE.stop_asked(self._started):
                self.ask_stop()
                break
            try:
                await asyncio.wait_for(self._stop.wait(), 0.5)
            except TimeoutError:
                pass
        logger.info("stop asked: telling the server this PC is stopping")

    async def connect(self, config: MachineConfig) -> None:
        self._stop, self._started = asyncio.Event(), time.time()
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self.ask_stop)
        except (NotImplementedError, RuntimeError, ValueError, AttributeError):  # Windows, or not the main thread
            pass
        # Never through an address only this computer has: a tunnel down after a reboot kept this
        # PC offline for six minutes while its server answered all along (2026-10-23).
        config = await asyncio.to_thread(self.public_enrollment, config)
        # Exact secrets masked in every kept log line from the first one on (`LogRing`).
        self._log_ring.secrets = logs.secrets(config, self._spent_tokens)
        try:
            self._workspace_jobs.settle_interrupted()
        except (OSError, ValueError) as error:   # the link stays up: what needs the list is refused with this, each time it is asked
            logger.warning("projects put here from the web: %s", error)
        # Projects an earlier Galaius kept (~/galaius/projects, galaius/projets), moved to ~/.galaius/projects before any request names one.
        try:
            moved, left = await asyncio.to_thread(self.move_projects, config, True)
        except (OSError, ValueError) as error:   # as above; tried again at the next start
            logger.warning("projects folder: nothing moved: %s", error)
            moved, left = relocate.MovePlan(), []
        for line in (*(f"moved {move.source} -> {move.target}" for move in moved.moves), *(f"kept {kept.folder}: {kept.why}" for kept in moved.kept), *left):
            logger.info("projects folder: %s", line)
        # Before anything reads which cut runs come back by themselves (`EndWatch`, `_resume_paused`): from when they do.
        await asyncio.to_thread(reg.cut_resume_since)
        # Its own unit as this galaius writes it (beside the person's apps, its own memory cap): read at the service's next start.
        from galaius.machine.service import MACHINE_SERVICE   # circular: service imports this runner
        refresh = getattr(MACHINE_SERVICE, "refresh", None)
        if refresh is not None:
            try:
                if await asyncio.to_thread(refresh):
                    logger.info("this PC's link service rewritten as this release sets it up (Linux: app.slice, its own memory cap, at its next start; Windows: started again every 5 min while signed in)")
            except Exception as error:   # never a reason not to connect
                logger.warning("this PC's link service unit could not be rewritten: %s", error)
        # The hook that lets the web stop his editor sessions, in place before he opens the next one: Claude Code reads
        # its hooks when a session starts (`SessionStops`). Settings that are not JSON are left as they are.
        if (hooked := await asyncio.to_thread(SessionStops().install)) not in SETTINGS_OK:
            logger.warning("the web cannot stop an editor session on this computer: its Claude Code settings are %s", hooked)
        # The hook that hands an open editor session what he writes to it on Galaius, there before he writes: a session opened
        # from now on is woken at rest (`EditorConversations.ready`).
        try:
            editors = self.editors(config)
        except (OSError, ValueError) as error:   # as above
            logger.warning("editor conversations: not looked at: %s", error)
            editors = ()
        for editor in editors:
            try:
                await asyncio.to_thread(editor.ready)
            except Exception as error:   # never a reason not to connect; tried again as a message is kept
                logger.warning("editor conversations: the hook that hands them a web message is not installed: %s", error)
        # Local and independent of the server: a run killed while the PC is offline is settled too.
        settled = asyncio.Event()
        settler = asyncio.create_task(self._settle_runs(settled))
        handing = asyncio.create_task(self._hand_back(config))
        silences = asyncio.create_task(self._tell_silences())
        reviewing = asyncio.create_task(self._review_turns())
        reports = asyncio.create_task(self._deliver_reports(config))
        sending = asyncio.create_task(self._send_files(config))
        followed = asyncio.create_task(self._follow_up(config))
        resumed = asyncio.create_task(self._resume_paused(config, settled))
        watched = asyncio.create_task(self._watch_subscriptions(config))
        presenting = asyncio.create_task(self._present(config))
        brokering = asyncio.create_task(self.peer_broker.serve())
        # The process that answers this PC's `galaius agents spawn` with the CLI already loaded (`Preloaded`).
        preloading = asyncio.create_task(Preloaded.keep())
        lagging = asyncio.create_task(self._watch_loop_lag())
        swapped = False
        try:
            await self._connect(config)
        except TokenSwapped:
            swapped = True
        except (PermissionError, UpgradeReady, LinkGone):
            raise  # stopped on purpose, or leaving for a newer build: not a crash
        except Exception as error:
            # Whatever restarts it (systemd, launchd, the Windows task's loop), its page says why, once per cause.
            said = f"{type(error).__name__}: {error}"
            if said != self._reported_crash:
                self._reported_crash = said
                lines = (*self._log_ring.lines, *traceback.format_exception(error))
                await asyncio.to_thread(problems.report, config, "crashed", said, lines, self._log_ring.secrets)
            raise
        finally:
            settler.cancel()
            reports.cancel()
            sending.cancel()
            followed.cancel()
            resumed.cancel()
            watched.cancel()
            handing.cancel()
            silences.cancel()
            reviewing.cancel()
            presenting.cancel()
            brokering.cancel()
            preloading.cancel()
            lagging.cancel()
            await asyncio.gather(settler, handing, silences, reviewing, reports, sending, followed, resumed, watched, presenting, brokering, preloading, lagging, return_exceptions=True)
            for ahead in (self.warm, self.followups):  # a child started ahead never outlives its runner; ended on the loop it lives on
                AgentSpawns.loop().call_soon_threadsafe(ahead.close)
        if swapped:
            await self.connect(self.load())

    def public_enrollment(self, config: MachineConfig) -> MachineConfig:
        """`config` with the address every computer reaches its server at (`ServerAddress.reachable`).

        An enrollment made through an SSH tunnel holds that tunnel's `127.0.0.1`, which exists only
        while the tunnel is up: after a reboot the link retried it for minutes though the server was
        reachable the whole time. The swap is the same on every computer, needs no setting, and is
        WRITTEN BACK once the server itself named the public address — so the next boot starts on it
        — while an address only remembered here carries this run alone (the tunnel may be the only
        way in to a server that is not published)."""
        address = ServerAddress.parsed(config.server_url)
        if not address.local:
            return config
        named = address.public()  # the server's own answer, already proven to answer (`public`)
        remembered = ServerAddress.remembered()
        public = named if named is not None else remembered
        if public is None or public.local or public.server == address.server:
            return config
        logger.info("enrolled through %s, which only this computer has; connecting to %s",
                    config.server_url, public.server, extra={"machine_id": config.machine_id})
        connecting = config.model_copy(update={"server_url": public.server})
        if named is None:
            return connecting
        try:
            return self.update(lambda current: current.model_copy(update={"server_url": public.server}))
        except (OSError, ValidationError):  # an unwritable file never stops the link: this run connects anyway
            logger.warning("could not write %s back to the machine file", public.server, extra={"machine_id": config.machine_id})
            return connecting


    async def _watch_loop_lag(self) -> None:
        """Says when this loop answered nothing for `LOOP_LAG_SECONDS`: the server drops a link whose pings go unanswered for 20 s (code 1011,
        « keepalive ping timeout »), and its log was silent 7 min before one on 2026-11-23 10:36 UTC: a blocked loop (a synchronous call, a
        loaded PC) and a stalled uplink read alike from the server's side, and only this line tells them apart."""
        # What stalled it is written while it stalls: faulthandler's own C thread, re-armed at every beat of this loop, writes every thread's stack
        # once the loop misses STALL_DUMP_SECONDS, and needs neither this loop nor the GIL (2026-12-07: 112 stalls of 5-163 s, 26 links dropped,
        # and no profiler could attach to say which call held them).
        stalls = stall_file()
        try:
            while True:
                if stalls is not None:
                    faulthandler.dump_traceback_later(STALL_DUMP_SECONDS, repeat=False, file=stalls)
                before = time.monotonic()
                await asyncio.sleep(1.0)
                late = time.monotonic() - before - 1.0
                if late >= LOOP_LAG_SECONDS:
                    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
                    where = f"; every thread's stack in {stalls.name}" if stalls is not None and late >= STALL_DUMP_SECONDS else ""
                    if stalls is not None and stalls.tell() > STALL_FILE_BYTES:   # a long-lived link stays under the cap: it starts over
                        stalls.seek(0)
                        stalls.truncate()
                    logger.warning("this PC's loop answered nothing for %.0f s (load average %s): the link's pings wait on it%s", late,
                                   f"{load:.0f}" if load is not None else "unknown", where)
        finally:
            if stalls is not None:
                faulthandler.cancel_dump_traceback_later()
                stalls.close()

    async def _connect(self, config: MachineConfig) -> None:
        delay_index, restarting_since = 0, None
        #: Refusals of the token in a row: the connection stops only for a refusal that repeats (`refusal_tries`), never for one answer.
        refusals = 0
        while True:
            self.presence.link = "reconnecting"
            if self.presence.files.paused:
                logger.info("paused from the tray icon; connecting again once resumed", extra={"machine_id": config.machine_id})
                while self.presence.files.paused:
                    await asyncio.sleep(self.presence_seconds)
                delay_index, restarting_since = 0, None
            if delay_index == self.report_after_failures:
                # Still not in after these tries: its page says why (the server forgets it once it is in).
                await self._tell_unreachable(config)
            endpoint = transport.channel_url(config.server_url)
            try:
                async with self._opened(config, endpoint) as socket:
                    delay_index, restarting_since, refusals = 0, None, 0
                    self.presence.connected()
                    self._reported_crash = ""  # in again: a later crash, even the same one, is news to its page
                    logger.info("connected to %s", endpoint, extra={"machine_id": config.machine_id, "workspace_id": config.workspace_id})
                    if self._server_restarted:
                        self._server_restarted = False
                        RuntimeStore.default().request_check()
                    # Said at once, from what is already in memory: the server counts this PC from its hello, and every probe below (a bwrap trial run,
                    # nvidia-smi, the CLIs' versions) can take tens of seconds under load. Their answers follow as heartbeats on the live link.
                    with Beats(config) if self.behind is None else nullcontext():
                        if not (isinstance(socket, BehindSocket) and socket.greeted):
                            await socket.send(json.dumps({"type": "hello", "features": self.features(), "peer": self.peer_seal.hello(), "beat": Beats.said(),
                                                          "app_language": self.app_language.held()}))
                        if await self._serve(socket, config):
                            self.presence.link = "refused"
                            self._services().leave()
                            return
                    if self._stop.is_set():
                        return
            except EnrollmentChanged:
                before, config = config, self.load()
                if config.machine_id != before.machine_id:   # signed in anew: what was logged for the account before is not this one's to read
                    self._log_ring.lines.clear()
                logger.warning("machine file changed its enrollment; reconnecting with it", extra={"machine_id": config.machine_id})
                continue
            except Paused:
                continue
            except Woke as woke:
                logger.info("%s; connecting again now", woke, extra={"machine_id": config.machine_id})
                continue
            except TokenRefused as refused:
                self.presence.link = "refused"
                logger.error("%s; connection stopped", refused, extra={"machine_id": config.machine_id})
                return
            except PermissionError:
                raise
            except websockets.ConnectionClosed as error:
                if error.code in {4401, 4403} and self.behind is None:
                    refusals += 1
                    if refusals >= self.refusal_tries:
                        self.presence.link = "refused"
                        logger.error("machine token was revoked or rejected; connection stopped", extra={"machine_id": config.machine_id})
                        print("Machine token was revoked or rejected; connection stopped.", file=sys.stderr)
                        self._services().leave()   # out of its account, nobody can ask it to: its services end and are deleted here
                        return
                    logger.warning("machine token refused (%d of %d): asking again before stopping", refusals, self.refusal_tries, extra={"machine_id": config.machine_id})
                self._last_failure = f"the connection closed (code {error.code})"
                logger.warning("connection closed (code %s)", error.code, extra={"machine_id": config.machine_id})
                # The server restarted: a deploy may have brought a release, checked once it answers again.
                self._server_restarted = self._server_restarted or error.code == 1012
                restarting_since = restarting_since or (time.monotonic() if error.code == 1012 else None)
            except websockets.InvalidStatus as error:
                # Refused at the handshake: a revoked or unknown token answers 401/403 before the
                # socket opens (the 4401/4403 close codes above never arrive). Stop, like a close.
                if error.response.status_code in {401, 403}:
                    refusals += 1
                    if refusals >= self.refusal_tries:
                        self.presence.link = "refused"
                        logger.error("machine token was refused (HTTP %s); connection stopped", error.response.status_code, extra={"machine_id": config.machine_id})
                        print("Machine token was revoked or rejected; connection stopped.", file=sys.stderr)
                        self._services().leave()   # out of its account, nobody can ask it to: its services end and are deleted here
                        return
                    logger.warning("machine token refused (HTTP %s, %d of %d): asking again before stopping", error.response.status_code, refusals, self.refusal_tries,
                                   extra={"machine_id": config.machine_id})
                self._last_failure = f"the server refused the connection: HTTP {error.response.status_code}"
                restarting_since = restarting_since or (time.monotonic() if error.response.status_code in {502, 503, 504} else None)
                logger.warning("server refused the connection: HTTP %s", error.response.status_code, extra={"machine_id": config.machine_id})
            except (OSError, TimeoutError, websockets.InvalidHandshake) as error:
                # A server mid-deploy answers the upgrade with no or a non-101 response: retry, never exit.
                self._last_failure = f"{endpoint} unreachable: {error or type(error).__name__}"
                logger.warning("server unreachable: %s", error or type(error).__name__, extra={"machine_id": config.machine_id})
            if self.behind is not None:
                continue   # when it is tried again is the native link's
            delay = self.retry_delay(delay_index, restarting_since)
            logger.info("reconnecting in %.1f s", delay, extra={"machine_id": config.machine_id})
            await self._wait(delay)
            delay_index += 1

    @asynccontextmanager
    async def _opened(self, config: MachineConfig, endpoint: str) -> AsyncIterator[websockets.ClientConnection | BehindSocket]:
        """The channel at `endpoint`: this process's own websocket, or the native link's (`Behind`)."""
        if self.behind is not None:
            async def unreachable(why: str) -> None:
                self._last_failure = why
                await self._tell_unreachable(config)
            self.behind.unreachable = unreachable
            async with self.behind.opened(config, endpoint, every=Beats.every, open_within=self.open_within) as socket:
                self._server_restarted = self._server_restarted or socket.restarted
                yield socket
            return
        sock = await transport.off_loop(self.open_within, transport.opened, endpoint, self.open_within, late=lambda late: late and late.close())
        async with transport.channel(
            endpoint,
            config.token.get_secret_value(),
            sock=sock,
            open_timeout=self.open_within,
            close_timeout=3,
            ping_interval=15,
            # A message to an agent may show images (`PcFeature.AGENT_IMAGES`): the largest request carrying them.
            max_size=AGENT_IMAGES_WIRE,
        ) as socket:
            yield socket

    async def _tell_unreachable(self, config: MachineConfig) -> None:
        """Its page told why the link is down (`problems.report`), on the link's own thread, waited `problem_within` s at most:
        past that the report goes on alone and the link tries again."""
        try:
            await transport.off_loop(self.problem_within, problems.report, config, "channel_unreachable", self._last_failure,
                                     tuple(self._log_ring.lines), self._log_ring.secrets)
        except TimeoutError:
            logger.warning("its page not told why the link is down within %.0f s: connecting again meanwhile", self.problem_within,
                           extra={"machine_id": config.machine_id})

    def retry_delay(self, failures: int, restarting_since: float | None, now: float | None = None) -> float:
        """How long before the next try, after `failures` failed ones in a row; `restarting_since`: when the server
        last said it restarts (`restart_retry_seconds`)."""
        if restarting_since is not None and (time.monotonic() if now is None else now) - restarting_since < self.restart_window_seconds:
            return self.restart_retry_seconds + random.uniform(0, 1)
        return self.reconnect_seconds[min(failures, len(self.reconnect_seconds) - 1)]

    async def _wait(self, seconds: float) -> None:
        """`seconds`, cut short when the computer slept meanwhile: after a sleep the wait is over."""
        started = time.monotonic()
        while (left := seconds - (time.monotonic() - started)) > 0:
            step, suspended_from = min(left, 1.0), SuspendClock.seconds()
            await asyncio.sleep(step)
            if self.slept(suspended_from):
                return

    async def _serve(self, socket, config: MachineConfig) -> bool:
        # Only the receiver consumes the websocket; only the worker executes commands.
        # Ending a connection drops queued work but joins the active command before reconnecting:
        # cancelling to_thread would leave its subprocess running beside the next command.
        # Unbounded: a step waiting here never holds the read of what comes next (pings, agent requests). The server bounds them itself,
        # each command it sends waiting for its result.
        commands: asyncio.Queue[MachineCommand | None] = asyncio.Queue()
        self.peer_link.attach(socket)
        receiver = asyncio.create_task(self._receive(socket, config, commands))
        worker = asyncio.create_task(self._command_worker(socket, config, commands))
        heartbeat = asyncio.create_task(self._heartbeat(socket, config))
        usage = asyncio.create_task(self._report_usage(socket))
        asked = asyncio.create_task(self._ask_usage())
        upgrade = asyncio.create_task(self._leave_when_quiet(commands, transport.channel_url(config.server_url)))
        prompts = asyncio.create_task(self._sync_prompts())
        policy = asyncio.create_task(self._renew_policy())
        fence = asyncio.create_task(self._tell_fence(socket))
        stopping = asyncio.create_task(self._until_stop())
        try:
            done, _ = await asyncio.wait((receiver, worker, heartbeat, usage, upgrade, stopping), return_when=asyncio.FIRST_COMPLETED)
            if upgrade in done and not upgrade.cancelled() and isinstance(upgrade.exception(), UpgradeReady):
                await self.say_leaving(socket, "updating")
            if stopping in done:
                await self.say_leaving(socket, "stopping")
                logger.info("told the server this PC is stopping")
            for task in done:
                task.result()
            return receiver in done and receiver.result()
        finally:
            self.peer_link.detach()
            receiver.cancel()
            heartbeat.cancel()
            usage.cancel()
            asked.cancel()
            upgrade.cancel()
            prompts.cancel()
            policy.cancel()
            fence.cancel()
            stopping.cancel()
            while not commands.empty():
                commands.get_nowait()
            commands.put_nowait(None)
            for query in self._queries:
                query.cancel()
            await asyncio.gather(receiver, heartbeat, usage, asked, upgrade, prompts, policy, fence, stopping, *self._queries, return_exceptions=True)
            if self._screen_desk is not None:  # its frames rode this connection: the viewer opens it again
                await self._screen_desk.close_all(ScreenEnd("link_lost", "the link to the server dropped"))
            await asyncio.shield(worker)

    @staticmethod
    async def say_leaving(socket, why: str, within: float = 2.0) -> None:
        """Tells the server why this link is about to close (`{"type": "leaving", "why": …}`): its page then says « parti installer une mise à
        jour » while it is away, never a bare « hors ligne » (2026-12-09). Best effort, within `within` seconds: leaving never waits on it."""
        try:
            await asyncio.wait_for(socket.send(json.dumps({"type": "leaving", "why": why})), within)
        except (websockets.ConnectionClosed, TimeoutError, OSError):
            logger.info("could not say why the link closes (%s)", why)

    async def _tell_fence(self, socket) -> None:
        """Whether this PC's agent fence can run (`available()`, a trial run that takes up to 20 s), said once as a heartbeat when it is known:
        it was in the hello, which waited for it. A trial that fails says nothing; the next connection asks again."""
        try:
            can_fence = (await asyncio.to_thread(available))[0]      # `available()` is (ready, why): the server reads a bool
        except Exception:
            logger.warning("agent fence trial failed", exc_info=True)
            return
        await socket.send(json.dumps({"type": "heartbeat", "peer": {"instance": str(INSTANCE)}, "peer_can_fence": can_fence}))

    async def _command_worker(self, socket, config: MachineConfig, commands: asyncio.Queue[MachineCommand | None]) -> None:
        while (command := await commands.get()) is not None:
            self._executing += 1
            try:
                await self._execute(socket, config, command)
            except (websockets.ConnectionClosed, EnrollmentChanged):
                raise                       # the link ended, or this PC's enrollment changed: its reconnect is `_connect`'s
            except Exception as error:
                # What a step raises outside its own failure path (a refused command, a send into a run that cannot resume) is that step's: the server
                # is told it failed, this PC's owner is asked about a report, and the link stays up. A dropped link read « offline » (2026-11-22).
                logger.error("command %s raised; the link stays up", command.id, exc_info=error)
                said = said_of(error, doing="running_step").said
                self._report_fault(config, "step", said, error)
                try:
                    failed = MachineCommandResult(command_id=command.id, nonce=command.nonce, status="failed", error=fitted(MachineCommandResult, "error", said))
                    await socket.send(json.dumps({"type": "result", "result": failed.model_dump(mode="json")}))
                except websockets.ConnectionClosed:
                    raise
                except Exception:
                    logger.warning("failed result of command %s not sent", command.id, exc_info=True)
            finally:
                self._executing -= 1

    def take_place(self, config: MachineConfig) -> None:
        """Before `connect`: behind the native link that started this process, else that link in this process's place where it is used."""
        self.behind = Behind.current(AGENT_IMAGES_WIRE)
        if self.behind is None:
            NativeLink.take_over(transport.channel_url(config.server_url), self.config_path.parent)

    async def _leave_when_quiet(self, commands: asyncio.Queue[MachineCommand | None], endpoint: str) -> None:
        """Supervised: once another runtime is active and no command, query, agent request or web
        session turn is in flight, raise `UpgradeReady` (looked at on this loop, so nothing starts
        between the look and the connection closing); `StartAgain` too, once the native link was switched on or off (`NativeLink.due`)."""
        if self._quiet is None:
            await asyncio.Event().wait()
        looked = time.monotonic()

        def held_otherwise() -> bool:
            nonlocal looked
            if time.monotonic() - looked < self.link_look_seconds:
                return False
            looked = time.monotonic()
            return NativeLink.due(endpoint, self.config_path.parent, self.behind)

        await self._quiet.watch(lambda: not commands.empty() or bool(self._executing) or bool(self._queries) or (self._sessions is not None and self._sessions.busy) or MachineWorkspaces.busy()
                                or (self._screen_desk is not None and self._screen_desk.live is not None), every=1, again=held_otherwise)

    async def _receive(self, socket, config: MachineConfig, commands: asyncio.Queue[MachineCommand | None]) -> bool:
        async for payload in socket:
            self.presence.hear()
            response = json.loads(payload)
            if response.get("type") == "command":
                commands.put_nowait(MachineCommand.model_validate(response["command"]))
            elif response.get("type") in {"file_query", "data_request"}:
                answer = (self._answer_file_query(socket, config, response["query"]) if response["type"] == "file_query"
                          else self._answer_data_request(socket, config, response["request"]))
                task = asyncio.create_task(answer)
                self._queries.add(task)
                task.add_done_callback(self._query_finished)
            elif response.get("type") == "agent_settings":
                task = asyncio.create_task(self._apply_web_settings(socket, config, response.get("settings")))
                self._queries.add(task)
                task.add_done_callback(self._query_finished)
            elif response.get("type") == "agent_request":
                task = asyncio.create_task(self._answer_agent_request(socket, config, response["request"], response.get("held")))
                self._queries.add(task)
                task.add_done_callback(self._query_finished)
            elif response.get("type") == "screen_input" and self._screen_desk is not None:
                self._screen_desk.take_raw(response)
            elif response.get("type") == "screen_close" and self._screen_desk is not None:
                task = asyncio.create_task(self._screen_desk.close(str(response.get("session", "")), str(response.get("why") or "the viewer left")[:400]))
                self._queries.add(task)
                task.add_done_callback(self._query_finished)
            elif response.get("type") == "token_swap":
                try:
                    swap = MachineTokenSwap.model_validate(response)
                except ValidationError as error:
                    raise PermissionError("the server's token swap is malformed; the token is unchanged") from error
                self.take_token_swap(config, swap)
            elif response.get("type") == "peer_sealed":
                self.peer_seal.keep(response)
            elif response.get("type") == "app_language":
                self.app_language.keep(response.get("language"))
            elif response.get("type") == "usage_shown":
                self._usage_shown()
            elif response.get("type") == "peer_switch":
                PeerSwitch.on(True) if response.get("peer_runs") is True else PeerSwitch.off()
            elif response.get("type") == "peer_reply":
                self.peer_link.resolve(response.get("reply"))
            elif response.get("type") == "revoked":
                return True
        return False

    def take_token_swap(self, config: MachineConfig, swap: MachineTokenSwap) -> None:
        """A one-time bootstrap token (a cloud instance's: its user_data holds it) is swapped by the
        server on its first connection (`MachineTokenSwap`, signed with the current token's key).
        Saved under the machine file's lock while that file still holds the current token, then
        `TokenSwapped`. A swap for another machine or not signed so stops the runner
        (`PermissionError`), its token unchanged."""
        if swap.machine.id != config.machine_id or not hmac.compare_digest(signing.signature(config.token.get_secret_value(), swap), swap.signature):
            raise PermissionError("the server's token swap is invalid; the token is unchanged")
        token = swap.token

        def swapped(current: MachineConfig) -> MachineConfig:
            self._same_enrollment(current, config)
            return current.model_copy(update={"token": SecretStr(token)})

        self.update(swapped)
        self._spent_tokens = (*self._spent_tokens, config.token.get_secret_value())
        self._log_ring.secrets = (*self._log_ring.secrets, token)
        logger.info("bootstrap token swapped; connecting with the new one", extra={"machine_id": config.machine_id})
        raise TokenSwapped

    def _query_finished(self, task: asyncio.Task) -> None:
        self._queries.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning("machine query failed", exc_info=error)

    @classmethod
    def features(cls) -> list[str]:
        """What this runner's hello names (`PcFeatures`): every `PcFeature` of the galaius-core it ships with (a held sign-in
        only where one runs here, `AgentPrograms.HELD_SIGN_IN`), and each Script language it runs here."""
        features = frozenset(PcFeature) if AgentPrograms.HELD_SIGN_IN else frozenset(PcFeature) - {PcFeature.HELD_SIGN_IN}
        # A runner names the peer features it really has: the broker needs a POSIX socket; a Windows PC is a target of peer runs, never a source.
        features = features if PeerBroker.available else features - {PcFeature.PEER_BROKER}
        return PcFeatures(features, frozenset(ScriptRuntime.languages(inventory.safe_environment().get("PATH")))).said()


    def move_projects(self, config: MachineConfig, apply: bool) -> tuple[relocate.MovePlan, list[str]]:
        """The projects an earlier Galaius put here, moved to the projects folder with this PC's records naming them
        (`relocate`); with `apply` False only planned. (the plan, what was left undone)."""
        done = relocate.plan(config.working_directory, config.agent_roots, busy=MachineWorkspaces.busy())
        if not apply or not (done.moves or done.drops):
            return done, []
        self._workspace_jobs.read()   # one that does not read moves nothing: a folder moved without its record is no longer known as one from the web

        def rehome(root: str, names: frozenset[str]) -> None:
            self.web_runs.rehome(root, names, PROJECTS_ROOT), self._workspace_jobs.rehome(root, names, PROJECTS_ROOT)
        return done, relocate.apply(done, rehome, lambda roots: self.update(lambda current: current.model_copy(
            update={"agent_roots": tuple(root for root in current.agent_roots if root not in roots)})))


async def connect_command(server_url: str | None, workspace_id: UUID | None, machine_id: UUID | None, token: str | None, permission_ceiling: PermissionLevel, working_directory: Path | None, serve: bool) -> None:
    if serve:  # before the runner: its programs take their PATH from it once, when it is built (`inventory.system_environment`)
        os.environ["PATH"] = shell_path(os.environ.get("PATH", ""))
        # Before its first worker thread: a thread per call each kept its own C arena, 36 of them held 722 of the
        # service's 1,367 MB after 3 h (2026-11-09).
        SparedMemory.keep()
    runner = MachineRunner()
    try:
        if server_url is None and workspace_id is None and machine_id is None and token is None:
            config = runner.load()
        else:
            if server_url is None or workspace_id is None or machine_id is None:
                raise ValueError("setup needs server URL, workspace ID, and machine ID")
            secret = token or getpass.getpass("Machine token: ")
            config = MachineConfig(server_url=server_url, workspace_id=workspace_id, machine_id=machine_id, token=secret, permission_ceiling=permission_ceiling, working_directory=working_directory or Path.cwd())
            runner.save(config)
        if not serve:
            print(f"Saved machine configuration to {runner.config_path}; enable the galaius-machine user service to keep it connected.")
            return
        # The service's journal gets one JSON object per line, the same fields the server stores.
        printer = logging.StreamHandler(sys.stderr)
        printer.setFormatter(JsonLines())
        package = logging.getLogger("galaius")
        package.addHandler(printer)
        package.setLevel(logging.INFO)
        runner.take_place(config)
        await runner.connect(config)
    except LinkGone as error:
        logger.error("%s", error)
        raise SystemExit(1) from None
    except (OSError, PermissionError, ValidationError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise SystemExit(2) from None
