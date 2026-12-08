#!/usr/bin/env python3
"""Loopback fixture whose response body stays active beyond the console startup deadline."""

import signal
import socket
import sys
import time

listener = socket.socket()
listener.bind(("127.0.0.1", 0))
listener.listen(1)
print(listener.getsockname()[1], flush=True)


signal.signal(signal.SIGTERM, lambda *_args: sys.exit(0))
# A running galaius of this PC probes this user's loopback listeners for MCP (`galaius.mcp.found.TRANSPORTS`): such a probe is
# not the console's request, it is refused and the next connection awaited.
while True:
    connection, _ = listener.accept()
    request = connection.recv(4096)
    if request.split(b" ")[1:2] not in ([b"/mcp"], [b"/sse"]):
        break
    connection.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
    connection.close()
with connection:
    print("requested", file=sys.stderr, flush=True)
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n{")
    while True:
        time.sleep(4)
        connection.sendall(b" ")
