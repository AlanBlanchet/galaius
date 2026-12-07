"""The MCP servers this PC's person already has, found with no list of servers: what the user-level config of each MCP
app galaius knows lists (`ClientTarget.user_servers`; a project's config is never read: a repository could plant one),
and what a program of his serves on a loopback address (Linux: `/proc/net/tcp*`, sockets his own processes listen on).

What leaves this PC is a name per server (`Found.name`: where it was found, then its own name or its program's), declared
with the heartbeat, stored unapproved by the server. Its command, environment and address stay here.

A local address counts only when it answers like MCP: a `GET` on the transports' own paths (`TRANSPORTS`) gets an event
stream or a JSON-RPC body, then (Streamable HTTP) one `initialize` names a server. Never probed: a listener of another
user, one on a non-loopback address, galaius's own. Named by the socket owner's executable, never by what it answers.
Not found: a stdio-only program registered in no user-level config."""

import http.client
import ipaddress
import json
import os
import re
import sys
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from galaius.cli.clients import ClientTarget

#: The entry name galaius registers itself under (`MCPServer.name`): its own, never a member.
SELF = "galaius"
#: Where the found from a local address are named (`Found.source`).
LOCAL = "local"
#: The paths the MCP SDKs serve their transports on by default: Streamable HTTP, then the older SSE one.
TRANSPORTS = ("/mcp", "/sse")
#: Seconds a local address gets to answer each request.
PROBE_SECONDS = 1.0
#: The longest declared name (`galaius_core.tools.mcp.MCP_PC_NAME`).
NAME_LIMIT = 64
INITIALIZE = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "galaius", "version": "1"}}}


class Found(BaseModel):
    """One server found here: `name` as declared, `source` (an MCP app's id, or `LOCAL`), and how it is reached, kept on
    this PC: its config `entry`, or its loopback `address`."""

    model_config = ConfigDict(frozen=True)
    name: str
    source: str
    entry: dict | None = None
    address: str | None = None


def slug(value: str) -> str:
    """`value` in the characters a declared name takes."""
    return re.sub(r"[^A-Za-z0-9_-]", "-", value).strip("-") or "server"


def configured(targets: Iterable[ClientTarget] | None = None) -> list[Found]:
    """Every server the user-level configs list, galaius's own entry aside."""
    return [Found(name=f"{target.id}.{slug(name)}"[:NAME_LIMIT], source=target.id, entry=entry)
            for target in (ClientTarget.all() if targets is None else targets) for name, entry in sorted(target.user_servers().items()) if name != SELF]


def _listeners() -> list[tuple[str, int, int]]:
    """(address, port, socket inode) of each TCP socket this user's processes listen on at a loopback address (Linux)."""
    found = []
    for table, width in (("/proc/net/tcp", 4), ("/proc/net/tcp6", 16)):
        try:
            lines = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) < 10 or fields[3] != "0A" or int(fields[7]) != os.getuid():
                continue
            raw, port = fields[1].split(":")
            # The kernel prints the address as 32-bit words in host order (little-endian here).
            packed = b"".join(bytes.fromhex(raw[at:at + 8])[::-1] for at in range(0, len(raw), 8))
            address = ipaddress.ip_address(packed) if len(packed) == width else None
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
                address = address.ipv4_mapped
            if address is not None and address.is_loopback:
                found.append((str(address), int(port, 16), int(fields[9])))
    return found


def _owners(inodes: set[int]) -> dict[int, int]:
    """socket inode -> the pid of a process of this user holding it."""
    owners: dict[int, int] = {}
    for pid in (int(name) for name in os.listdir("/proc") if name.isdigit()):
        try:
            for handle in os.scandir(f"/proc/{pid}/fd"):
                link = os.readlink(handle.path)
                if link.startswith("socket:[") and (inode := int(link[8:-1])) in inodes:
                    owners.setdefault(inode, pid)
        except OSError:
            continue  # another user's, or gone
    return owners


def _galaius(pid: int) -> bool:
    """Whether the process is galaius itself (its own MCP server, its tunnel's app): never a member."""
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:4]
    except OSError:
        return True
    return any(Path(part.decode(errors="replace")).name == SELF or part.startswith(b"galaius.") for part in argv)


def _answer(address: str, port: int, method: str, path: str, body: bytes | None = None) -> tuple[str, bytes]:
    """(content type, the first bytes) of one request to the loopback address; OSError / HTTPException when it fails."""
    connection = http.client.HTTPConnection(address, port, timeout=PROBE_SECONDS)
    try:
        headers = {"Accept": "application/json, text/event-stream"} | ({"Content-Type": "application/json"} if body is not None else {})
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        return response.getheader("Content-Type", ""), response.read1(4096)
    finally:
        connection.close()


def serves(address: str, port: int) -> str | None:
    """The path an MCP server answers at on this loopback address, or None."""
    for path in TRANSPORTS:
        try:
            kind, first = _answer(address, port, "GET", path)
            if not (kind.startswith("text/event-stream") or b'"jsonrpc"' in first):
                continue
            if path == "/sse":
                return path if b"endpoint" in first else None
            kind, first = _answer(address, port, "POST", path, json.dumps(INITIALIZE).encode())
        except (OSError, http.client.HTTPException):
            continue
        text = first.decode(errors="replace")
        said = next((line[5:].strip() for line in text.splitlines() if line.startswith("data:")), text) if kind.startswith("text/event-stream") else text
        try:
            name = json.loads(said)["result"]["serverInfo"]["name"]
        except (ValueError, KeyError, TypeError):
            continue
        return path if name != SELF else None
    return None


def listening() -> list[Found]:
    """Every MCP server a program of this user serves on a loopback address, named by its program (Linux; [] elsewhere)."""
    if not sys.platform.startswith("linux"):
        return []
    listeners = _listeners()
    owners = _owners({inode for *_, inode in listeners})
    candidates = [(address, port, owners[inode]) for address, port, inode in listeners if inode in owners and not _galaius(owners[inode])]
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(lambda candidate: serves(candidate[0], candidate[1]), candidates))
    found, taken = [], set()
    for (address, port, pid), path in zip(candidates, paths):
        if path is None:
            continue
        try:
            program = slug(Path(os.readlink(f"/proc/{pid}/exe")).name)
        except OSError:
            continue
        name, more = f"{LOCAL}.{program}"[:NAME_LIMIT], 2
        while name in taken:
            name, more = f"{LOCAL}.{program}"[:NAME_LIMIT - 4] + f".{more}", more + 1
        taken.add(name)
        host = f"[{address}]" if ":" in address else address
        found.append(Found(name=name, source=LOCAL, address=f"http://{host}:{port}{path}"))
    return found


def found() -> list[Found]:
    """Every server found on this PC, configs first."""
    return [*configured(), *listening()]
