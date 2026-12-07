"""A program serving MCP on a loopback address while it runs (Streamable HTTP at /mcp), the class of a desktop
program offering its tools to AI apps: `python local_program.py <port>`."""

import sys

from mcp.server.fastmcp import FastMCP

program = FastMCP("Sketch window", host="127.0.0.1", port=int(sys.argv[1]))


@program.tool()
def draw(shape: str) -> str:
    """Draw a shape on the canvas."""
    return f"drew a {shape}"


program.run(transport="streamable-http")
