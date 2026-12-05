"""What reaches the agent when a tool fails.

The wire defect these pin: the SDK replaces the message of any exception that
is not a `ToolError` with `Error executing tool <name>`, so every rejection
arrived as one useless sentence. A deliberate failure must therefore be raised
as a `ToolError` at the tool boundary — and a genuine crash must NOT be, because
its traceback is the only record of what broke.

Both halves matter. Converting everything into `ToolError` would hide bugs
behind plausible prose; converting nothing leaves the agent guessing.
"""

from __future__ import annotations

import asyncio

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db
from openmind.tools import read as read_tools
from openmind.tools import write as write_tools
from openmind.write import WriteRejected
from seed import WIKI

BUILD = {
    "wiki": WIKI,
    "title": "Beta Notes",
    "sections": [{"position": 1, "heading": "", "body": "granite and kelp"}],
    "log_entry": "Wrote Beta Notes.",
    "progress": {
        "slug": "beta-notes",
        "sections": [{"position": 1, "heading": "What changed", "body": "New page."}],
    },
}


@pytest.fixture()
def path(store, monkeypatch):
    """Every caller on this test's store. `read.db`, `write.db` and this module
    all name the same `openmind.db` object, so one rebind covers all three."""
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(db, "connect", lambda path=None: original(resolved))
    return resolved


# --- anticipated failures keep their reason --------------------------------


def test_write_rejection_names_the_field_on_the_wire(path):
    """The exact failure the live harness could only report as
    `Error executing tool write_document`: a progress slug that is not a string."""
    request = {**BUILD, "progress": {"slug": 7, "sections": BUILD["progress"]["sections"]}}

    with pytest.raises(ToolError) as caught:
        asyncio.run(write_tools.write_document(**request))

    assert "progress.slug: must be a string" in str(caught.value)
    assert isinstance(caught.value.__cause__, WriteRejected)


def test_write_rejection_does_not_commit_half_a_document(path, store):
    before = store.execute("SELECT COUNT(*) FROM document").fetchone()[0]
    request = {**BUILD, "title": "   "}  # empty title, rejected before the transaction

    with pytest.raises(ToolError, match="title: must not be empty"):
        asyncio.run(write_tools.write_document(**request))

    assert store.execute("SELECT COUNT(*) FROM document").fetchone()[0] == before


def test_create_wiki_duplicate_is_a_tool_error_naming_the_name(path):
    with pytest.raises(ToolError, match="wiki"):
        asyncio.run(write_tools.create_wiki(WIKI.upper()))  # exists, case-insensitively


def test_read_rejection_is_a_tool_error(path):
    with pytest.raises(ToolError, match="no live document with id 987654"):
        read_tools.read_document(987654)


def test_semantic_search_unknown_wiki_is_a_tool_error(path):
    with pytest.raises(ToolError, match="list_wikis"):
        read_tools.semantic_search("anything", wiki="nowhere")


# --- crashes stay crashes --------------------------------------------------


def test_an_unexpected_failure_is_not_disguised_as_a_tool_error(path, monkeypatch):
    """A bug must keep its traceback in the server log; a `ToolError` would be
    logged at INFO with no stack and read to the agent like a valid refusal."""

    def boom(*args, **kwargs):
        raise ZeroDivisionError("bug, not a rejection")

    monkeypatch.setattr(read_tools, "_live_document", boom)

    with pytest.raises(ZeroDivisionError):
        read_tools.read_document(1)
