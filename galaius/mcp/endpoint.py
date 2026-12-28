"""Where this computer's shared galaius MCP server of a runtime listens, and how a relay starts it
(`galaius.mcp_relay.Endpoint`): what `galaius mcp` hands its relay, and what an older server names when
it tells a relay to move. Kept apart from the server so `galaius mcp` computes it without importing one."""

import hashlib
import json
import os
import socket
import sys
from pathlib import Path
from typing import NoReturn

from galaius import mcp_relay

from galaius.host.front import answers, front_beside
from galaius.mcp.announcement import GatewayServed, McpAnnouncement
from galaius.mcp_relay import Endpoint
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.store import Runtime, RuntimeStore
from galaius.upgrade.supervisor import RelayHandover


class SharedEndpoint:
    """Where a runtime's shared server listens and how a relay starts it (`galaius.mcp_relay.Endpoint`)."""

    @classmethod
    def of(cls, runtime: Runtime, native: bool) -> Endpoint:
        """Where a client of `runtime` connects: its native server when `native` programs serve it (`wanted`), the Python one behind
        it, else the Python one."""
        python = cls.python_of(runtime)
        if not native or (native := front_beside(runtime.python)) is None or not answers(native, "mcp", "serve"):
            return python
        return cls.native_of(python, native, runtime.path, *([str(runtime.python), "-I", "-m", f"galaius.mcp.{module}"] for module in ("endpoint", "own_browser")))

    @staticmethod
    def wanted() -> bool:
        """Whether this process's client is served by the native programs (`native_mcp_relay`, `native_for`)."""
        if not SharedEndpoint._native_said():
            return False
        from galaius.config.switches import native_here  # noqa: PLC0415 - the settings: 1.6 s of processor time a client whose computer never names them does not pay

        run_id = os.environ.get("GALAIUS_RUN_ID") or os.environ.get("GALAIUS_PARENT_RUN_ID")
        return native_here("native_mcp_relay", cwd=Path.cwd(), run_id=run_id)

    #: The settings `wanted` reads, as the environment and the settings file name them; off where neither does.
    NATIVE = ("GALAIUS_NATIVE_MCP_RELAY", "GALAIUS_NATIVE_FOR")

    @classmethod
    def _native_said(cls) -> bool:
        """Whether either is named at all, whatever it says. A settings file that cannot be read names them, so the settings say."""
        if any(name in os.environ for name in cls.NATIVE):
            return True
        try:
            said = UserPaths.settings().read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True
        return any(name in said for name in cls.NATIVE)

    @staticmethod
    def _beside(python: str) -> str:
        """The native server's socket, beside the Python one's."""
        return str(Path(python).with_name(f"native-{Path(python).name}"))

    @classmethod
    def native_of(cls, python: Endpoint, native: str, runtime: Path, follow: list[str], browser: list[str]) -> Endpoint:
        """The program `native` serving in front of `python` (`rust/front`, `mcp serve`), in a socket of its own: a client that does not
        use it still finds the Python one. `follow` prints where the active runtime's clients connect (`active_elsewhere`), `browser`
        what a caller's own browser is opened with there, if it may have one (`own_browser`)."""
        from galaius.agents.limits.ceiling import Ceiling, contained  # noqa: PLC0415 - as in `wanted`

        socket = cls._beside(python.socket)
        server = {"socket": socket, "python": python.dumped(), "runtime": str(runtime), "follow": follow, "browser": browser, "score": Ceiling.shared_score()}
        return Endpoint(socket=socket, start=contained([native, "mcp", "serve", json.dumps(server)], shared=True), log=python.log, native=True, behind=python)

    @classmethod
    def shown_beside(cls, run: str) -> list[str]:
        """The addresses run `run`'s own browser sessions show in the native server of this runtime, if one listens."""
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as asked:
                asked.settimeout(5)
                asked.connect(cls._beside(cls.python_of(Runtime.own()).socket))
                asked.sendall(json.dumps({"jsonrpc": "2.0", "method": mcp_relay.SHOWN, "params": {"run": run}}).encode() + b"\n")
                return [url for url in json.loads(asked.makefile("rb").readline()) if isinstance(url, str)]
        except (OSError, ValueError, AttributeError):   # none listens; no Unix sockets here
            return []

    @classmethod
    def active_elsewhere(cls, store: RuntimeStore, wait: float, native: bool) -> Endpoint | None:
        """Where the active runtime's clients connect, `native` ones or not (`of`), once its server answers within `wait` (OSError when it
        does not); None while this runtime is the active one, or the active one has no shared server (an older build)."""
        active = store.active()
        site = active.site_packages
        if active.path == Runtime.own().path or site is None or not (site / "galaius" / "server" / "shared.py").is_file():
            return None
        endpoint = cls.of(active, native)
        endpoint.connect(wait).close()
        return endpoint

    @staticmethod
    def python_of(runtime: Runtime) -> Endpoint:
        """The endpoint of `runtime`'s Python server for this user and agents folder (a probe's own folder gets its own server).
        This runtime's is started through `started`: what holds a server in the agents' ceiling is worked out by whoever starts one,
        not by each client of a server that already listens. Another runtime may be older than that way of starting."""
        key = hashlib.sha256(f"{runtime.path}\0{UserPaths.agents()}".encode()).hexdigest()[:16]
        runtime_folder = os.environ.get("XDG_RUNTIME_DIR")
        folder = Path(runtime_folder) / "galaius" if runtime_folder else Path.home() / ".galaius" / "run"
        socket = folder / f"mcp-{key}.sock"
        served = [str(runtime.python), "-I", "-m", "galaius.server.shared", str(socket)]
        if runtime.path == Runtime.own().path:
            start = [str(runtime.python), "-I", "-m", "galaius.mcp.endpoint", *served]
        else:
            from galaius.agents.limits.ceiling import contained  # noqa: PLC0415 - as in `wanted`

            start = contained(served, shared=True)
        return Endpoint(socket=str(socket), start=start, log=str(RuntimeStore.default().root / "mcp-server.log"))

    @classmethod
    def for_client(cls, runtime: Runtime) -> Endpoint:
        """`runtime`'s endpoint with what to answer ahead while its server starts: its announcement with
        this client's tools (`McpAnnouncement.as_served`, read in the client's own environment)."""
        endpoint = cls.of(runtime, cls.wanted())
        site = runtime.site_packages
        announced = None if site is None else McpAnnouncement.installed(site)
        if announced is not None:
            ahead = Path(endpoint.socket).with_name(f"ahead-{os.getpid()}.json")
            PRIVATE_FILES.write_text(ahead, announced.as_served().model_dump_json())
            endpoint.ahead = str(ahead)
        return endpoint

    #: `0`: each client starts its own server under its upgrade supervisor, as on Windows.
    SWITCH_VARIABLE = "GALAIUS_SHARED_MCP"
    #: Set by a client that configures galaius through the server's environment (the VS Code extension: its keys,
    #: settings and model catalog; a read-only run its scratch folder, `Config.scratch`; a fenced run its media relay,
    #: `Config.media_relay`): such a client keeps its own server, which a shared one could not honour.
    CONFIGURING = ("GALAIUS_MODELS_JSON", "GALAIUS_CONFIGURED_PROVIDERS", GatewayServed.SCRATCH, GatewayServed.MEDIA_RELAY)

    @classmethod
    def supported(cls) -> bool:
        """Clients share one server where Unix sockets and file locks exist (not Windows: there each
        client keeps its own server under its upgrade supervisor), unless `SWITCH_VARIABLE` says `0` or the
        client configures galaius through its environment (`CONFIGURING`)."""
        return (sys.platform != "win32" and hasattr(socket, "AF_UNIX") and os.environ.get(cls.SWITCH_VARIABLE, "1") != "0"
                and not any(os.environ.get(name) for name in cls.CONFIGURING))

    @classmethod
    def program(cls, runtime: Runtime) -> list[str]:
        """What a relay to `runtime`'s server runs: that runtime's native one where asked for (`wanted`), else the
        standard library alone, run as a file (`-I -S`: no package of this process stays loaded)."""
        if cls.wanted() and (native := front_beside(runtime.python)) is not None and answers(native, "mcp", "relay"):
            return [native, "mcp", "relay"]
        return [str(runtime.python), "-I", "-S", mcp_relay.__file__]

    @classmethod
    def relay(cls, runtime: Runtime) -> NoReturn:
        """Become this client's relay to `runtime`'s shared server (`program`)."""
        handover = RelayHandover.taken()
        RuntimeStore.default().arrived()  # an older supervisor handed its client to this runtime: it started
        carried = [] if handover is None else [handover.model_dump_json()]  # the client's session, picked up as the relay's own
        program = cls.program(runtime)
        os.execv(program[0], [*program, json.dumps(cls.for_client(runtime).dumped()), *carried])


def started(server: list[str]) -> NoReturn:
    """This process become the shared server `server` starts, in the agents' ceiling."""
    from galaius.agents.limits.ceiling import contained  # noqa: PLC0415 - as in `SharedEndpoint.wanted`

    program = contained(server, shared=True)
    os.execv(program[0], program)


if __name__ == "__main__":
    if sys.argv[1:]:
        started(sys.argv[1:])
    from galaius.config.switches import native_somewhere

    try:
        # Asked by a native server for its own clients: native ones for as long as any is wanted.
        found = SharedEndpoint.active_elsewhere(RuntimeStore.default(), 60.0, native_somewhere("native_mcp_relay"))
    except OSError as error:
        sys.exit(f"the active runtime's MCP server did not answer ({error}): clients stay here")
    print("null" if found is None else json.dumps(found.dumped()))
