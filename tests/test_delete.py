"""Deletions: soft-delete cascade, one transaction and one log entry each.

Every test drives `write.delete_*` (and, where noted, the read tools) against
the disposable store — never the live one — by rebinding `db.connect` to the
fixture's resolved path before any call. A rejection must leave every row
untouched; a failed append must roll the whole deletion back; a successful
deletion must vanish from reads while the rows themselves survive.

The seed world: one wiki (`test-wiki`), three documents (Alpha Notes as a
document, Alpha Log as a log, Alpha Progress as a progress record), three
sections and one cross-reference edge (Alpha Log → Alpha Progress).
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
    """Rebind the write path's connection to this test's store.

    `write.db` and `read_tools.db` are the same module object, so one patch
    sends both the deletion tools and the read tools at the test store.
    """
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


def _section_id(store, title: str, position: int) -> int:
    return store.execute(
        "SELECT s.id FROM document_content_section s"
        " JOIN document d ON d.id = s.document_id"
        " WHERE d.title = ? AND s.position = ?",
        (title, position),
    ).fetchone()[0]


def _log_bodies(store) -> list[str]:
    """Every root-log entry, oldest first. Empty when no root log exists yet."""
    return [
        row["body"]
        for row in store.execute(
            "SELECT body FROM document_content_section WHERE document_id ="
            " (SELECT id FROM document WHERE wiki_id IS NULL AND title = 'log')"
            " ORDER BY position"
        )
    ]


def _insert_edge(store, source_title: str, target_title: str) -> None:
    now = db.utcnow()
    store.execute(
        "INSERT INTO document_cross_references"
        " (source_document_id, target_document_id, created_at, created_by)"
        " VALUES (?, ?, ?, ?)",
        (_doc_id(store, source_title), _doc_id(store, target_title), now, db.AUTHORED_BY),
    )
    store.commit()


def _make_root_log(store) -> tuple[int, int]:
    """A root log document with one entry, for the system-only refusals."""
    now = db.utcnow()
    type_id = store.execute(
        "SELECT id FROM document_type WHERE name = 'log'"
    ).fetchone()[0]
    doc = store.execute(
        "INSERT INTO document (wiki_id, type_id, title, created_at, created_by,"
        " updated_at, updated_by) VALUES (NULL, ?, 'log', ?, ?, ?, ?)",
        (type_id, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid
    section = store.execute(
        "INSERT INTO document_content_section (document_id, position, heading,"
        " body, created_at, created_by, updated_at, updated_by)"
        " VALUES (?, 1, '', 'system entry', ?, ?, ?, ?)",
        (doc, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid
    store.commit()
    return doc, section


# --- wiki ------------------------------------------------------------------


def test_delete_wiki_stamps_the_cascade_and_logs_it(store, path):
    from openmind import worker

    result = asyncio.run(write.delete_wiki(WIKI))
    assert result["wiki"] == WIKI
    assert result["wiki_id"] == _wiki_id(store)
    assert result["documents_deleted"] == 3
    assert result["sections_deleted"] == 3
    assert "references_deleted" not in result
    assert result["attempts"] == 1
    assert result["write_id"]

    wiki = store.execute(
        "SELECT deleted_at, deleted_by FROM wiki WHERE id = ?", (result["wiki_id"],)
    ).fetchone()
    assert wiki["deleted_at"] is not None
    assert wiki["deleted_by"] == db.AUTHORED_BY

    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document WHERE wiki_id = ? AND deleted_at IS NULL",
            (result["wiki_id"],),
        )
        == 0
    )
    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document_content_section s"
            " JOIN document d ON d.id = s.document_id"
            " WHERE d.wiki_id = ? AND s.deleted_at IS NULL",
            (result["wiki_id"],),
        )
        == 0
    )
    # edges are append-only: the seed's edge survives the delete untouched
    assert _count(store, "SELECT COUNT(*) FROM document_cross_references") == 1

    # soft, not hard: every row survives the stamp (plus the root log the
    # entry itself created — 4 documents, none of them live under the wiki)
    assert _count(store, "SELECT COUNT(*) FROM wiki") == 1
    assert _count(store, "SELECT COUNT(*) FROM document") == 4

    assert _log_bodies(store) == ["Deleted wiki 'test-wiki' with 3 document(s)."]
    assert worker.huey.pending_count() == 1  # the new log entry joined the queue


def test_delete_wiki_by_id(store, path):
    wiki_id = _wiki_id(store)
    result = asyncio.run(write.delete_wiki(wiki_id))
    assert result["wiki_id"] == wiki_id
    assert result["wiki"] == WIKI
    stamped = store.execute(
        "SELECT deleted_at FROM wiki WHERE id = ?", (wiki_id,)
    ).fetchone()
    assert stamped["deleted_at"] is not None


def test_delete_wiki_rejects_unknown_and_already_deleted(store, path):
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_wiki("no-such-wiki"))
    assert caught.value.field == "wiki"
    assert "no live wiki" in caught.value.reason

    asyncio.run(write.delete_wiki(WIKI))
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_wiki(WIKI))
    assert "no live wiki" in caught.value.reason

    # a rejection never drops rows (the successful delete created the root log)
    assert _count(store, "SELECT COUNT(*) FROM wiki") == 1
    assert _count(store, "SELECT COUNT(*) FROM document") == 4


def test_delete_wiki_vanishes_from_every_read(store, path):
    wiki_id = _wiki_id(store)
    alpha = _doc_id(store, "Alpha Notes")
    assert read_tools.fts_search("kestrel")["count"] == 1  # live before the delete

    asyncio.run(write.delete_wiki(WIKI))

    names = [w["name"] for w in read_tools.list_wikis()["wikis"]]
    assert WIKI not in names

    titles = [d["title"] for d in read_tools.list_documents()["documents"]]
    assert "Alpha Notes" not in titles
    assert "Alpha Progress" not in titles

    with pytest.raises(ToolError, match="no live wiki"):
        read_tools.table_search(wiki_id)

    with pytest.raises(ToolError, match="no live document"):
        read_tools.read_document(alpha)

    assert read_tools.fts_search("kestrel")["count"] == 0


# --- document --------------------------------------------------------------


def test_delete_document_stamps_sections_and_keeps_edges(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    _insert_edge(store, "Alpha Notes", "Alpha Progress")

    result = asyncio.run(write.delete_document(alpha))
    assert result["document_id"] == alpha
    assert result["title"] == "Alpha Notes"
    assert result["sections_deleted"] == 2
    assert "references_deleted" not in result
    assert result["attempts"] == 1

    doc = store.execute(
        "SELECT deleted_at, deleted_by FROM document WHERE id = ?", (alpha,)
    ).fetchone()
    assert doc["deleted_at"] is not None
    assert doc["deleted_by"] == db.AUTHORED_BY

    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document_content_section"
            " WHERE document_id = ? AND deleted_at IS NULL",
            (alpha,),
        )
        == 0
    )
    # edges are append-only: the edge added above stays, and so does the
    # seed's own edge (Alpha Log → Alpha Progress), which never involved it
    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document_cross_references"
            " WHERE source_document_id = ? OR target_document_id = ?",
            (alpha, alpha),
        )
        == 1
    )
    assert _count(store, "SELECT COUNT(*) FROM document_cross_references") == 2

    # only this document went
    progress = store.execute(
        "SELECT deleted_at FROM document WHERE id = ?", (_doc_id(store, "Alpha Progress"),)
    ).fetchone()
    assert progress["deleted_at"] is None


def test_delete_document_refuses_progress_log_and_root(store, path):
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_document(_doc_id(store, "Alpha Progress")))
    assert caught.value.field == "document_id"
    assert "insert-only" in caught.value.reason

    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_document(_doc_id(store, "Alpha Log")))
    assert "system-only" in caught.value.reason

    root, _ = _make_root_log(store)
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_document(root))
    assert "system-only" in caught.value.reason

    # none of them moved
    assert _count(store, "SELECT COUNT(*) FROM document WHERE deleted_at IS NULL") == 4


def test_delete_document_rejects_unknown_and_hidden(store, path):
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_document(99999))
    assert caught.value.field == "document_id"
    assert "no live document" in caught.value.reason

    alpha = _doc_id(store, "Alpha Notes")
    asyncio.run(write.delete_document(alpha))
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_document(alpha))
    assert "no live document" in caught.value.reason


def test_delete_document_appends_one_root_log_entry(store, path):
    from openmind import worker

    asyncio.run(write.delete_document(_doc_id(store, "Alpha Notes")))
    assert _log_bodies(store) == ["Deleted document 'Alpha Notes' with 2 section(s)."]
    assert worker.huey.pending_count() == 1


# --- section ---------------------------------------------------------------


def test_delete_section_keeps_its_slot_and_the_write_path_refills_it(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    section = _section_id(store, "Alpha Notes", 1)

    result = asyncio.run(write.delete_section(section))
    assert result["section_id"] == section
    assert result["document_id"] == alpha
    assert result["position"] == 1
    assert result["heading"] == "Overview"
    assert result["wiki_id"] == _wiki_id(store)
    assert result["attempts"] == 1

    rows = store.execute(
        "SELECT position, deleted_at FROM document_content_section"
        " WHERE document_id = ? ORDER BY position",
        (alpha,),
    ).fetchall()
    # the slot is kept, not renumbered: 1 is stamped, 2 is untouched
    assert [row["position"] for row in rows] == [1, 2]
    assert rows[0]["deleted_at"] is not None
    assert rows[1]["deleted_at"] is None

    # survivors still flow in position order
    live = read_tools.read_document(alpha)["sections"]
    assert [s["position"] for s in live] == [2]

    # and the freed slot can be claimed again through the write path
    write.commit(
        write.validate(
            {
                "wiki": WIKI,
                "document_id": alpha,
                "title": None,
                "mode": "replace_positions",
                "sections": [
                    {"position": 1, "heading": "Refilled", "body": "fresh basalt"}
                ],
                "log_entry": "Refilled section 1 of Alpha Notes.",
                "progress": {
                    "slug": "alpha-notes",
                    "sections": [
                        {"position": 1, "heading": "What changed", "body": "Refilled."}
                    ],
                },
                "references": [],
            }
        )
    )
    live = read_tools.read_document(alpha)["sections"]
    assert [(s["position"], s["heading"]) for s in live] == [
        (1, "Refilled"),
        (2, "Detail"),
    ]


def test_delete_section_rejects_unknown_log_and_hidden(store, path):
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_section(99999))
    assert caught.value.field == "section_id"
    assert "no live section" in caught.value.reason

    _, root_section = _make_root_log(store)
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_section(root_section))
    assert "system-only" in caught.value.reason

    section = _section_id(store, "Alpha Notes", 1)
    asyncio.run(write.delete_section(section))
    with pytest.raises(write.DeleteRejected) as caught:
        asyncio.run(write.delete_section(section))
    assert "no live section" in caught.value.reason


def test_delete_section_appends_one_root_log_entry(store, path):
    asyncio.run(write.delete_section(_section_id(store, "Alpha Notes", 1)))
    assert _log_bodies(store) == ["Deleted section 1 of 'Alpha Notes'."]


# --- atomicity and the tool boundary ---------------------------------------


def test_failed_log_append_rolls_the_whole_delete_back(store, path, monkeypatch):
    def boom(conn, log_id, entry, now):
        raise sqlite3.OperationalError("disk i/o error")

    monkeypatch.setattr(write, "_append_log", boom)
    with pytest.raises(write.WriteFailed):
        asyncio.run(write.delete_wiki(WIKI))

    wiki = store.execute(
        "SELECT deleted_at FROM wiki WHERE name = ?", (WIKI,)
    ).fetchone()
    assert wiki["deleted_at"] is None
    assert _count(store, "SELECT COUNT(*) FROM document WHERE deleted_at IS NULL") == 3
    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document_content_section WHERE deleted_at IS NULL",
        )
        == 3
    )
    assert _count(store, "SELECT COUNT(*) FROM document_cross_references") == 1
    assert _log_bodies(store) == []


def test_tool_adapter_maps_rejection_to_tool_error(store, path):
    from openmind.tools import write as write_tools

    with pytest.raises(ToolError, match="wiki: no live wiki named"):
        asyncio.run(write_tools.delete_wiki("no-such-wiki"))
    with pytest.raises(ToolError, match="document_id:"):
        asyncio.run(write_tools.delete_document(99999))
    with pytest.raises(ToolError, match="section_id:"):
        asyncio.run(write_tools.delete_section(99999))


# --- name slots held by deleted rows ---------------------------------------


def test_creating_a_deleted_wiki_name_says_restore_it_first(store, path):
    asyncio.run(write.delete_wiki(WIKI))
    with pytest.raises(write.WriteRejected) as caught:
        asyncio.run(write.create_wiki(WIKI))
    assert caught.value.field == "name"
    assert "restore it first" in caught.value.reason


def test_writing_a_deleted_document_title_says_restore_it_first(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    asyncio.run(write.delete_document(alpha))
    request = {
        "wiki": WIKI,
        "title": "Alpha Notes",
        "mode": "replace_all",
        "sections": [{"position": 1, "heading": "Overview", "body": "fresh kelp"}],
        "log_entry": "Wrote a new Alpha Notes.",
        "progress": {
            "slug": "alpha-notes",
            "sections": [{"position": 1, "heading": "What changed", "body": "New."}],
        },
        "references": [],
    }
    with pytest.raises(write.WriteRejected) as caught:
        asyncio.run(write.write_document(request))
    assert caught.value.field == "document.title"
    assert "restore it first" in caught.value.reason
