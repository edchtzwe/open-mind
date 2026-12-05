"""MCP tool surface: every tool the server advertises lives here, never in
`server.py`.

One module per domain (`write`, `read`); each registers its tools with the
shared `MCPServer` at import. `server.py` imports this package and wires the
resulting app — a controller lists routes, not kernels.
"""

from __future__ import annotations

from mcp.server import MCPServer

from openmind import __version__

# The agent-facing memory contract. Source of truth: README "For agents"
# section — this string is its distillation, and test_mcp_surface.py pins its
# substance. It rides on every initialize response, so keep it short.
INSTRUCTIONS = """\
open-mind is your persistent knowledge base: a memory vault in wiki form — \
full documents with semantic, exact and table search, plus export. Register \
this MCP server to read, write and search durable knowledge across sessions. \
It does NOT replace your session memory (MEMORY.md long-term, or daily/session \
notes) — keep using those as you always have; open-mind never clears them. \
When the user says "open mind" or refers to remembered material, start here \
with list_wikis, then list_documents or semantic_search. Searches return up \
to 10 rows with a next_offset — continue from it rather than re-asking."""

mcp = MCPServer("open-mind", version=__version__, instructions=INSTRUCTIONS)

# Importing the modules runs their @mcp.tool() registrations against `mcp`
# above — explicit, order-independent, no decorator magic across packages.
from openmind.tools import read as _read  # noqa: E402, F401
from openmind.tools import write as _write  # noqa: E402, F401
from openmind.tools import export as _export  # noqa: E402, F401

__all__ = ["mcp"]
