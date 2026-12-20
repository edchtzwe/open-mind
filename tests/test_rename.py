"""Renames: title only, one transaction and one root log entry each.

Settled semantics:

- Same name is a no-op — `changed: false`, no log entry, no queue task.
- A case-only change on a wiki is a real rename; casing is preserved as given.
- Conflicts are refused against live and deleted rows alike (both hold the
  UNIQUE slot), naming the fix.
- Progress and log documents cannot be renamed; the root log is untouchable.
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db, write
from openmind.tools import read as read_tools
from seed import WIKI


@pytest.fixture()
def path(store, monkeypatch):
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(write.db, "connect", lambda path=None: original(resolved))
    return resolved


def _count(store, sql, params=()):
    return store.execute(sql, params).fetchone()[0]


def _wiki_id(store, name=WIKI) -> int:
    return store.execute("SELECT id FROM wiki WHERE name = ?", (name,)).fetchone()[0]


def _doc_id(store, title: str) -> int:
    row = store.execute("SELECT id FROM document WHERE title = ?", (title,)).fetchone()
    assert row is not None, f"the seed is missing {title!r}"
    return row["id"]


def _log_bodies(store) -> list[str]:
    return [
        row["body"]
        for row in store.execute(
            "SELECT body FROM document_content_section WHERE document_id ="
            " (SELECT id FROM document WHERE wiki_id IS NULL AND title = 'log')"
            " ORDER BY position"
        )
    ]


def _make_root_log(store) -> int:
    now = db.utcnow()
    type_id = store.execute(
        "SELECT id FROM document_type WHERE name = 'log'"
    ).fetchone()[0]
    doc = store.execute(
        "INSERT INTO document (wiki_id, type_id, title, created_at, created_by,"
        " updated_at, updated_by) VALUES (NULL, ?, 'log', ?, ?, ?, ?)",
        (type_id, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid
    store.commit()
    return doc


def _write_doc(title: str = "Gamma Notes") -> int:
    result = write.commit(
        write.validate(
            {
                "wiki": WIKI,
                "title": title,
                "mode": "replace_all",
                "sections": [{"position": 1, "heading": "Lead", "body": "fresh kelp"}],
                "log_entry": f"Wrote {title}.",
                "progress": {
                    "slug": "gamma-notes",
                    "sections": [
                        {"position": 1, "heading": "What changed", "body": "New."}
                    ],
                },
                "references": [],
            }
        )
    )
    return result["document_id"]


def _backdate(store, table: str, row_id: int) -> None:
    store.execute(
        f"UPDATE {table} SET updated_at = '2000-01-01T00:00:00Z', updated_by = 'someone'"
        " WHERE id = ?",
        (row_id,),
    )
    store.commit()


# --- wiki ------------------------------------------------------------------


def test_rename_wiki_round_trip_updates_the_row_and_logs_it(store, path):
    from openmind import worker

    wiki_id = _wiki_id(store)
    _backdate(store, "wiki", wiki_id)
    pending_before = worker.huey.pending_count()

    result = asyncio.run(write.rename_wiki(WIKI, "renamed-wiki"))
    assert result["wiki_id"] == wiki_id
    assert result["old_name"] == WIKI
    assert result["name"] == "renamed-wiki"
    assert result["changed"] is True
    assert result["attempts"] == 1
    assert result["write_id"]

    row = store.execute(
        "SELECT name, updated_at, updated_by FROM wiki WHERE id = ?", (wiki_id,)
    ).fetchone()
    assert row["name"] == "renamed-wiki"
    assert row["updated_at"] != "2000-01-01T00:00:00Z"
    assert row["updated_by"] == db.AUTHORED_BY

    # nothing else moved: documents keep their titles, ids and sections
    titles = {d["title"] for d in read_tools.list_documents("renamed-wiki")["documents"]}
    assert titles == {"Alpha Notes", "Alpha Log", "Alpha Progress"}
    assert read_tools.read_document(_doc_id(store, "Alpha Notes"))["wiki"]["name"] == "renamed-wiki"

    assert _log_bodies(store) == ["Renamed wiki 'test-wiki' to 'renamed-wiki'."]
    assert worker.huey.pending_count() == pending_before + 1  # only the log entry

    # the old name slot is free again
    asyncio.run(write.create_wiki(WIKI))
    assert {w["name"] for w in read_tools.list_wikis()["wikis"]} == {
        "renamed-wiki",
        WIKI,
    }


def test_rename_wiki_same_name_is_a_noop(store, path):
    from openmind import worker

    pending_before = worker.huey.pending_count()
    result = asyncio.run(write.rename_wiki(WIKI, WIKI))
    assert result["changed"] is False
    assert result["name"] == WIKI
    assert "log_document_id" not in result
    assert _log_bodies(store) == []
    assert worker.huey.pending_count() == pending_before


def test_rename_wiki_case_only_change_is_a_real_rename(store, path):
    wiki_id = _wiki_id(store)
    result = asyncio.run(write.rename_wiki(WIKI, "Test-Wiki"))
    assert result["changed"] is True
    assert result["name"] == "Test-Wiki"
    assert [w["name"] for w in read_tools.list_wikis()["wikis"]] == ["Test-Wiki"]
    assert _log_bodies(store) == ["Renamed wiki 'test-wiki' to 'Test-Wiki'."]
    assert _wiki_id(store, "Test-Wiki") == wiki_id


def test_rename_wiki_by_id_and_refusals(store, path):
    wiki_id = _wiki_id(store)
    result = asyncio.run(write.rename_wiki(wiki_id, "by-id"))
    assert result["wiki_id"] == wiki_id
    assert result["name"] == "by-id"

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki("no-such-wiki", "x"))
    assert caught.value.field == "wiki"
    assert "no live wiki named" in caught.value.reason

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(99999, "x"))
    assert caught.value.field == "wiki.id"
    assert "no live wiki with id" in caught.value.reason

    # a deleted wiki is not a rename target
    asyncio.run(write.delete_wiki("by-id"))
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki("by-id", "x"))
    assert "no live wiki named" in caught.value.reason
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(wiki_id, "x"))
    assert "no live wiki with id" in caught.value.reason


def test_rename_wiki_refuses_conflicts_with_live_and_deleted_wikis(store, path):
    asyncio.run(write.create_wiki("other-wiki"))
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(WIKI, "other-wiki"))
    assert caught.value.field == "new_name"
    assert "already exists" in caught.value.reason

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(WIKI, "OTHER-WIKI"))
    assert "already exists" in caught.value.reason

    asyncio.run(write.delete_wiki("other-wiki"))
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(WIKI, "other-wiki"))
    assert "deleted wiki" in caught.value.reason
    assert "restore it first" in caught.value.reason

    # the refusal changed nothing
    assert [w["name"] for w in read_tools.list_wikis()["wikis"]] == [WIKI]


def test_rename_wiki_validates_the_new_name(store, path):
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(WIKI, "   "))
    assert caught.value.field == "new_name"

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(WIKI, "bad\nname"))
    assert "control characters" in caught.value.reason

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_wiki(True, "x"))
    assert caught.value.field == "wiki.id"

    # NFKC + trim apply as they do on create
    result = asyncio.run(write.rename_wiki(WIKI, "  spaced-out  "))
    assert result["name"] == "spaced-out"


# --- document --------------------------------------------------------------


def test_rename_document_round_trip_updates_the_row_and_logs_it(store, path):
    from openmind import worker

    alpha = _doc_id(store, "Alpha Notes")
    _backdate(store, "document", alpha)
    pending_before = worker.huey.pending_count()

    result = asyncio.run(write.rename_document(alpha, "Beta Notes"))
    assert result["document_id"] == alpha
    assert result["wiki_id"] == _wiki_id(store)
    assert result["old_title"] == "Alpha Notes"
    assert result["title"] == "Beta Notes"
    assert result["changed"] is True

    row = store.execute(
        "SELECT title, updated_at, updated_by FROM document WHERE id = ?", (alpha,)
    ).fetchone()
    assert row["title"] == "Beta Notes"
    assert row["updated_at"] != "2000-01-01T00:00:00Z"
    assert row["updated_by"] == db.AUTHORED_BY

    doc = read_tools.read_document(alpha)
    assert doc["title"] == "Beta Notes"
    assert [s["heading"] for s in doc["sections"]] == ["Overview", "Detail"]
    assert read_tools.fts_search("kestrel")["matches"][0]["document_title"] == "Beta Notes"

    assert _log_bodies(store) == ["Renamed document 'Alpha Notes' to 'Beta Notes'."]
    assert worker.huey.pending_count() == pending_before + 1


def test_rename_document_same_title_is_a_noop(store, path):
    from openmind import worker

    alpha = _doc_id(store, "Alpha Notes")
    pending_before = worker.huey.pending_count()
    result = asyncio.run(write.rename_document(alpha, "Alpha Notes"))
    assert result["changed"] is False
    assert result["title"] == "Alpha Notes"
    assert "log_document_id" not in result
    assert _log_bodies(store) == []
    assert worker.huey.pending_count() == pending_before


def test_rename_document_refuses_progress_log_and_root(store, path):
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(_doc_id(store, "Alpha Progress"), "New"))
    assert caught.value.field == "document_id"
    assert "history" in caught.value.reason

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(_doc_id(store, "Alpha Log"), "New"))
    assert "system-only" in caught.value.reason

    root = _make_root_log(store)
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(root, "New"))
    assert "system-only" in caught.value.reason

    # none of them moved
    assert _count(store, "SELECT COUNT(*) FROM document WHERE title = 'New'") == 0


def test_rename_document_refuses_unknown_and_deleted(store, path):
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(99999, "New"))
    assert caught.value.field == "document_id"
    assert "no live document with id" in caught.value.reason

    alpha = _doc_id(store, "Alpha Notes")
    asyncio.run(write.delete_document(alpha))
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(alpha, "New"))
    assert "no live document with id" in caught.value.reason


def test_rename_document_refuses_title_held_by_live_and_deleted(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(alpha, "Alpha Log"))
    assert caught.value.field == "new_title"
    assert "already exists" in caught.value.reason

    gamma = _write_doc("Gamma Notes")
    asyncio.run(write.delete_document(gamma))
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(alpha, "Gamma Notes"))
    assert "deleted document" in caught.value.reason
    assert "restore it first" in caught.value.reason

    assert _count(store, "SELECT COUNT(*) FROM document WHERE title = 'Alpha Notes'") == 1


def test_rename_document_validates_the_new_title(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(alpha, "   "))
    assert caught.value.field == "new_title"

    with pytest.raises(write.RenameRejected) as caught:
        asyncio.run(write.rename_document(alpha, 42))
    assert "must be a string" in caught.value.reason

    result = asyncio.run(write.rename_document(alpha, "  Trimmed Title  "))
    assert result["title"] == "Trimmed Title"


# --- atomicity and the tool boundary ---------------------------------------


def test_failed_log_append_rolls_the_whole_rename_back(store, path, monkeypatch):
    wiki_id = _wiki_id(store)
    alpha = _doc_id(store, "Alpha Notes")

    def boom(conn, log_id, entry, now):
        raise sqlite3.OperationalError("disk i/o error")

    monkeypatch.setattr(write, "_append_log", boom)
    with pytest.raises(write.WriteFailed):
        asyncio.run(write.rename_wiki(WIKI, "renamed"))
    with pytest.raises(write.WriteFailed):
        asyncio.run(write.rename_document(alpha, "Beta Notes"))

    assert store.execute(
        "SELECT name FROM wiki WHERE id = ?", (wiki_id,)
    ).fetchone()["name"] == WIKI
    assert store.execute(
        "SELECT title FROM document WHERE id = ?", (alpha,)
    ).fetchone()["title"] == "Alpha Notes"
    assert _log_bodies(store) == []


def test_tool_adapters_map_rename_rejections(store, path):
    from openmind.tools import write as write_tools

    with pytest.raises(ToolError, match="wiki: no live wiki named"):
        asyncio.run(write_tools.rename_wiki("no-such-wiki", "x"))
    with pytest.raises(ToolError, match="document_id:"):
        asyncio.run(write_tools.rename_document(99999, "x"))
    with pytest.raises(ToolError, match="new_title:"):
        asyncio.run(write_tools.rename_document(_doc_id(store, "Alpha Notes"), "  "))
