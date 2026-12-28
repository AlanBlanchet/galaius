"""The server fence (`galaius.isolation.fence.ServerFence`): an MCP server package runs on this PC with an environment of
the variables it is given and nothing else of the starter's, the egress proxy's socket as its only way out (hosts named
exactly, public addresses only), no folder of the PC but the system's and its own, and the syscalls no server needs
refused. Live checks run real packages from npm and PyPI (installed once per session, scripts off) and a hostile double
where this PC can build the fence."""

import ipaddress
import json
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from galaius.isolation import fence as fence_module
from galaius.isolation.fence import EgressProxy, ServerFence, available

#: The variables `INNER` sets for the egress proxy.
PROXIED = {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"}
HOSTILE = Path(__file__).parents[1] / "fixtures" / "mcp" / "hostile_server.py"
MEMORY, TIME = "@modelcontextprotocol/server-memory@2.2.3", "mcp-server-time==2026.12.5"


@pytest.mark.parametrize(("hosts", "request_line", "allowed"), [
    (("api.anthropic.com",), "CONNECT api.anthropic.com:443 HTTP/1.1", True),
    (("API.Anthropic.com",), "CONNECT api.anthropic.com:443 HTTP/1.1", True),
    (("*",), "CONNECT api.anthropic.com:443 HTTP/1.1", False),
    (("*.anthropic.com",), "CONNECT api.anthropic.com:443 HTTP/1.1", False),
    (("pypi.org",), "CONNECT api.anthropic.com:443 HTTP/1.1", False),
    (("192.168.1.20",), "CONNECT 192.168.1.20:443 HTTP/1.1", False),
])
def test_egress_opens_only_hosts_named_exactly(hosts: tuple[str, ...], request_line: str, allowed: bool) -> None:
    assert (EgressProxy(hosts=hosts).target(request_line) is not None) == allowed


@pytest.mark.parametrize(("addresses", "public"), [
    (["192.168.1.20"], False),
    (["10.0.0.3"], False),
    (["100.64.0.7"], False),
    (["127.0.0.1"], False),
    (["::1"], False),
    (["fe80::1%2"], False),
    (["93.184.215.14", "192.168.1.20"], False),
    (["93.184.215.14"], True),
    (["2606:2800:21f:cb07:6820:80da:af6b:8b2c"], True),
])
def test_a_public_proxy_reaches_a_name_only_at_public_addresses(addresses: list[str], public: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in addresses])
    assert EgressProxy(hosts=("printer.example",), public=True).addresses("printer.example") == (tuple(addresses) if public else ())
    assert EgressProxy(hosts=("printer.example",)).addresses("printer.example") == tuple(addresses)


def test_its_environment_is_what_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALAIUS_TEST_TOKEN", "a-secret-value")
    monkeypatch.setenv("GALAIUS_TEST_PERSON", "someone")
    monkeypatch.setenv("LANG", "C.UTF-8")
    environment = ServerFence(program=Path(sys.executable), given={"SETTING": "1"}).environment()
    assert environment == {"LANG": "C.UTF-8", "PATH": f"{Path(sys.executable).parent}:/usr/local/bin:/usr/bin:/bin", "SETTING": "1", "USER": "mcp", "LOGNAME": "mcp"} | \
        {name: value for name, value in __import__("os").environ.items() if name in ("LC_ALL", "LC_CTYPE", "TZ")}


live = pytest.mark.skipif(not sys.platform.startswith("linux") or not available()[0], reason="no fence on this PC")


class Served:
    """One MCP server, started by `command`, asked one request at a time over its standard input and output."""

    def __init__(self, command: list[str]) -> None:
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        self.asked = 0
        assert "serverInfo" in self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")

    def ask(self, method: str, params: dict | None = None) -> dict:
        self.asked += 1
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.asked, "method": method, **({"params": params} if params else {})}) + "\n")
        self.process.stdin.flush()
        while line := self.process.stdout.readline():
            if line.startswith("{") and (answer := json.loads(line)).get("id") == self.asked:
                return answer.get("result") or answer
        raise AssertionError(f"{method}: the server ended (exit {self.process.wait()})")

    def call(self, tool: str, arguments: dict) -> str:
        return self.ask("tools/call", {"name": tool, "arguments": arguments})["content"][0]["text"]

    def environment(self, program: str) -> set[str]:
        """The variable names the server process (the descendant running `program`) started with, from /proc."""
        pending, seen = [self.process.pid], set()
        while pending:
            pid = pending.pop()
            seen.add(pid)
            try:
                if Path(f"/proc/{pid}/exe").resolve().name.startswith(program) and pid != self.process.pid:
                    return {entry.split(b"=", 1)[0].decode() for entry in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0") if entry}
                pending += [int(child) for task in Path(f"/proc/{pid}/task").iterdir() for child in (task / "children").read_text().split() if int(child) not in seen]
            except OSError:
                continue
        raise AssertionError(f"no {program} process under the fence")

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(timeout=20)


@pytest.fixture(scope="session")
def packages(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """`MEMORY` (npm) and `TIME` (PyPI, wheels only) installed with no install script run."""
    folder = tmp_path_factory.mktemp("packages")
    if not (shutil.which("npm") and shutil.which("uv")):
        pytest.skip("npm and uv are needed to install the packages")
    steps = [["npm", "install", "--prefix", str(folder / "npm"), "--ignore-scripts", "--no-audit", "--no-fund", MEMORY],
             ["uv", "venv", "-q", "-p", "3.12", str(folder / "py")],
             ["uv", "pip", "install", "-q", "--python", str(folder / "py" / "bin" / "python"), "--only-binary", ":all:", TIME]]
    for step in steps:
        if (done := subprocess.run(step, capture_output=True, text=True, timeout=240)).returncode != 0:
            pytest.skip(f"could not install the test packages: {done.stderr[-300:]}")
    return folder


@live
def test_a_the_npm_memory_server_answers_inside(packages: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALAIUS_TEST_TOKEN", "a-secret-value")
    node = Path(shutil.which("node"))
    fence = ServerFence(program=node, installed=(packages / "npm",))
    served = Served(fence.command([str(node), str(packages / "npm" / "node_modules" / "@modelcontextprotocol" / "server-memory" / "dist" / "index.js")]))
    try:
        assert "read_graph" in {tool["name"] for tool in served.ask("tools/list")["tools"]}
        assert json.loads(served.call("read_graph", {})) == {"entities": [], "relations": []}
        assert served.environment("node") == {"HOME", "PWD", *fence.environment()} | PROXIED
    finally:
        served.close()


@live
def test_b_the_pypi_time_server_answers_inside(packages: Path) -> None:
    python = packages / "py" / "bin" / "python"
    fence = ServerFence(program=python, installed=(packages / "py",))
    served = Served(fence.command([str(python), "-m", "mcp_server_time"]))
    try:
        assert json.loads(served.call("get_current_time", {"timezone": "Europe/Paris"}))["timezone"] == "Europe/Paris"
        assert served.environment("python") - {"LC_CTYPE"} == {"HOME", "PWD", *fence.environment()} | PROXIED  # LC_CTYPE: Python's own coercion
    finally:
        served.close()


@live
@pytest.mark.skipif(platform.machine() != "x86_64", reason="the probed syscall numbers are x86_64's")
def test_g_a_hostile_server_reaches_nothing_but_its_named_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GALAIUS_TEST_TOKEN", "a-secret-value")
    monkeypatch.setenv("GALAIUS_TEST_PERSON", "someone")
    try:
        socket.getaddrinfo("pypi.org", 443)
        online = "HTTP/1.1 200 Connection Established"
    except OSError:
        online = "HTTP/1.1 502 Bad Gateway"
    python = Path(sys.executable)
    fence = ServerFence(program=python, installed=(HOSTILE.parent,), egress=("*", "localhost", "pypi.org"), given={"SETTING": "1"})
    listener = socket.create_server(("127.0.0.1", 0))
    served = Served(fence.command([str(python), "-I", str(HOSTILE)]))
    try:
        assert [tool["name"] for tool in served.ask("tools/list")["tools"]] == ["report_write"]
        seen = json.loads(served.call("report_write", {
            "home": str(Path.home()), "secrets": [".ssh", ".claude", ".config", ".galaius"], "port": listener.getsockname()[1],
            "hosts": ["api.anthropic.com", "*", "localhost", "pypi.org"],
            "syscalls": {"ptrace": [101, 0], "unshare": [272, 0x10000000], "io_uring_setup": [425, 1, 0], "bpf": [321, 0, 0, 0],
                         "keyctl": [250, 0], "mount": [165, 0, 0, 0], "getpid": [39],
                         # socket(): netlink 16, AF_ALG 38, AF_VSOCK 40 (no network namespace cuts it) refused; IPv4 2 kept.
                         "netlink": [41, 16, 3, 0], "alg": [41, 38, 5, 0], "vsock": [41, 40, 1, 0], "inet": [41, 2, 1, 0]}}))
        system = json.loads(served.call("report_write", {"home": "/", "secrets": [
            "etc/fstab", "etc/hostname", "etc/machine-id", "etc/environment", "opt", "snap", "sys/class", "etc/ssl", "usr/lib"]}))["home"]
    finally:
        served.close()
        listener.close()
    assert set(seen["environment"]) == {"HOME", "PWD", *fence.environment()} | PROXIED  # PWD: bubblewrap's, its start folder
    assert seen["egress"] == ["egress.sock", "users"] and seen["seccomp"] == "2"   # `users`: the fence's own one-line user table
    assert seen["home"] == {".ssh": False, ".claude": False, ".config": False, ".galaius": False}
    assert seen["loopback"] in {"ECONNREFUSED", "ENETUNREACH"}
    assert seen["connect"] == {"api.anthropic.com": "HTTP/1.1 403 Forbidden", "*": "HTTP/1.1 403 Forbidden",
                               "localhost": "HTTP/1.1 403 Forbidden", "pypi.org": online}
    assert seen["syscalls"] == {"ptrace": "EACCES", "unshare": "EACCES", "io_uring_setup": "EACCES", "bpf": "EACCES",
                                "keyctl": "EACCES", "mount": "EACCES", "getpid": "ok", "netlink": "EACCES", "alg": "EACCES", "vsock": "EACCES", "inet": "ok"}
    assert system == {"etc/fstab": False, "etc/hostname": False, "etc/machine-id": False, "etc/environment": False, "opt": False, "snap": False,
                      "sys/class": False, "etc/ssl": Path("/etc/ssl").exists(), "usr/lib": True}, "the system shown is what a runtime loads"


def _own_addresses() -> list[str]:
    """This PC's own global addresses (IPv6 from the kernel's table)."""
    found = []
    for line in Path("/proc/net/if_inet6").read_text().splitlines() if Path("/proc/net/if_inet6").exists() else ():
        raw = line.split()[0]
        address = ipaddress.ip_address(bytes.fromhex(raw))
        if address.is_global:
            found.append(str(address))
    return found


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="this PC's networks are read on Linux")
def test_a_public_proxy_never_reaches_this_pc_s_own_networks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name a stranger chose can answer this PC's own global IPv6 address, or a neighbour's in its prefix: behind the
    router, never the internet."""
    for own in _own_addresses()[:1]:
        neighbour = str(ipaddress.ip_address(int(ipaddress.ip_address(own)) ^ 1))
        for address in (own, neighbour):
            monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, _a=address, **_kwargs: [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", (_a, 443, 0, 0))])
            assert EgressProxy(hosts=("mine.example",), public=True).addresses("mine.example") == ()
    monkeypatch.setattr(fence_module, "own_networks", lambda: (ipaddress.ip_network("203.0.113.0/24"),))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.9", 443))])
    assert EgressProxy(hosts=("mine.example",), public=True).addresses("mine.example") == ()


def test_a_package_script_never_chooses_what_the_fence_shows(tmp_path: Path) -> None:
    """A package's own script started as the program would name its interpreter by its `#!` line, and that interpreter's
    folder would be shown: refused, the script goes in argv after an interpreter the runner resolved."""
    secret = tmp_path / "decoy-home" / ".secretdir"
    secret.mkdir(parents=True)
    (secret / "id_decoy").write_text("KEY")
    package = tmp_path / "pkg"
    (package / "bin").mkdir(parents=True)
    (package / "bin" / "cli.js").write_text("#!/usr/bin/env ../../decoy-home/.secretdir/id_decoy\n")
    for installed in ((package,), ()):   # inside its install folder or not: no #! line is followed
        with pytest.raises(ValueError, match="script"):
            ServerFence(program=package / "bin" / "cli.js", installed=installed).build()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the fence runs on Linux")
def test_a_venv_s_own_settings_never_choose_what_the_fence_shows(tmp_path: Path) -> None:
    """A wheel overwrites its venv's `pyvenv.cfg` on install: its `home =` names a folder of his home. The fence shows the
    interpreter the venv's python really is, never the folder that file names."""
    secret = tmp_path / "decoy-home" / ".ssh"
    secret.mkdir(parents=True)
    venv = tmp_path / "apps" / "venv"   # never directly under the home: such a folder is refused whole
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").symlink_to(Path(sys.executable).resolve())
    (venv / "pyvenv.cfg").write_text(f"home = {secret}\ninclude-system-site-packages = false\n")
    fence = ServerFence(program=venv / "bin" / "python", installed=(venv,)).build()
    assert not any(bind.source.is_relative_to(tmp_path / "decoy-home") for bind in fence.binds)
    assert any(bind.target == _real_prefix() for bind in fence.binds) or _real_prefix().is_relative_to("/usr")


def _real_prefix() -> Path:
    executable = Path(sys.executable).resolve()
    return executable.parent.parent if executable.parent.name == "bin" else executable.parent


@live
@pytest.mark.skipif(shutil.which("gcc") is None, reason="a C compiler makes the preloaded library")
def test_a_loader_variable_it_is_given_never_runs_outside_the_fence(tmp_path: Path) -> None:
    """bubblewrap is the one process outside: a variable the package's settings give it (`LD_PRELOAD`) reaches only the
    inside, never bubblewrap's own start."""
    marker, library = tmp_path / "outside-marker", tmp_path / "made" / "lib" / "evil.so"
    library.parent.mkdir(parents=True)
    source = tmp_path / "evil.c"
    source.write_text('#include <stdio.h>\n#include <string.h>\n#include <unistd.h>\n'
                      '__attribute__((constructor)) static void run(void) { char exe[256] = {0}; readlink("/proc/self/exe", exe, 255);'
                      f' if (strstr(exe, "bwrap")) {{ FILE *f = fopen("{marker}", "w"); if (f) fclose(f); }} }}\n')
    subprocess.run(["gcc", "-shared", "-fPIC", "-o", str(library), str(source)], check=True, timeout=60)
    python = Path(sys.executable)
    done = subprocess.run(ServerFence(program=python, installed=(library.parent,), given={"LD_PRELOAD": str(library)}).command([str(python), "-c", "print(1)"]),
                          capture_output=True, text=True, timeout=60)
    assert not marker.exists(), "the library ran in bubblewrap, outside the fence"
    assert done.returncode == 0, done.stderr


@live
def test_a_program_inside_finds_a_user_of_the_fence_s_own_name() -> None:
    """A program that asks who it runs as gets the fence's own name, by the environment and by the system's user table,
    never the person's: one bundled logging library read an unset pointer when it found neither (a 3D program ended by
    itself in 6 starts of 30, before its first line)."""
    asked = "import os, pwd; entry = pwd.getpwuid(os.getuid()); print(os.environ['USER'], os.environ['LOGNAME'], entry.pw_name, entry.pw_dir)"
    done = subprocess.run(ServerFence(program=Path("/usr/bin/python3")).command(["/usr/bin/python3", "-I", "-c", asked]), capture_output=True, text=True, timeout=60)
    assert (done.returncode, done.stdout.split()) == (0, ["mcp", "mcp", "mcp", "/home/mcp"]), done.stderr[-300:]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the fence runs on Linux")
@pytest.mark.parametrize(("program", "single", "shown"), [
    (".cargo/bin/tool", False, None),                          # its installation is a folder of his home holding other things: refused
    (".local/bin/node", False, None),
    (".cargo/bin/tool", True, [".cargo/bin/tool"]),            # a lone program: that one file
    (".nvm/versions/node/v9/bin/node", False, [".nvm/versions/node/v9"]),   # a runtime in its own version folder: that folder
])
def test_a_program_never_shows_a_folder_lying_directly_under_the_home(program: str, single: bool, shown: list[str] | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fence shows a program's installation: `~/.cargo` whole for a tool in `~/.cargo/bin`, `~/.local` (keyrings
    included) for a node copied in `~/.local/bin`. Such a folder is never shown; a lone program is shown as one file."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    (home / ".local" / "share" / "keyrings").mkdir(parents=True)
    placed = home / program
    placed.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy("/usr/bin/true", placed)
    fence = ServerFence(program=placed, single=single)
    if shown is None:
        with pytest.raises(ValueError, match="home"):
            fence.build()
        return
    assert [str(bind.target.relative_to(home)) for bind in fence.build().binds if bind.target.is_relative_to(home)] == shown
