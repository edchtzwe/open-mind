"""Refusal telemetry: enough context to debug, nothing that widens the surface.

A refusal reaches the agent as one clean `ToolError` sentence; the telemetry
line keeps the tool, the target id or name, the error type and that reason.
Bodies, request payloads and stack frames stay out of the structured line.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db, telemetry, write
from openmind.tools import write as write_tools
from seed import WIKI


@pytest.fixture()
def path(store, monkeypatch):
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(write.db, "connect", lambda path=None: original(resolved))
    return resolved


@pytest.fixture()
def events(monkeypatch):
    captured: list[dict] = []

    def fake_log_event(event: str, *, level: int = 0, **fields):
        captured.append({"event": event, "level": level, **fields})

    monkeypatch.setattr(telemetry, "log_event", fake_log_event)
    return captured


def _doc_id(store, title: str) -> int:
    row = store.execute("SELECT id FROM document WHERE title = ?", (title,)).fetchone()
    assert row is not None
    return row["id"]


def _one(events: list[dict], name: str) -> dict:
    matches = [event for event in events if event["event"] == name]
    assert len(matches) == 1, events
    return matches[0]


def test_delete_document_rejection_logs_the_target_id(store, path, events):
    with pytest.raises(ToolError, match="document_id: no live document with id 99999"):
        asyncio.run(write_tools.delete_document(99999))
    event = _one(events, "delete_document.rejected")
    assert event["tool"] == "delete_document"
    assert event["document_id"] == 99999
    assert event["error_type"] == "DeleteRejected"
    assert "no live document" in event["error_message"]


def test_restore_wiki_rejection_logs_the_target_name(store, path, events):
    with pytest.raises(ToolError, match="already live"):
        asyncio.run(write_tools.restore_wiki(WIKI))
    event = _one(events, "restore_wiki.rejected")
    assert event["tool"] == "restore_wiki"
    assert event["wiki"] == WIKI
    assert event["error_type"] == "RestoreRejected"


def test_rename_rejection_logs_ids_and_keeps_payload_out(store, path, events):
    doc_id = _doc_id(store, "Alpha Notes")
    with pytest.raises(ToolError, match="new_title: must not be empty"):
        asyncio.run(write_tools.rename_document(doc_id, "   "))
    event = _one(events, "rename_document.rejected")
    assert event["tool"] == "rename_document"
    assert event["document_id"] == doc_id
    assert event["error_type"] == "RenameRejected"

    line = json.dumps(event)
    for forbidden in ("kestrel", "basalt", "Traceback", "site-packages", "File \""):
        assert forbidden not in line
