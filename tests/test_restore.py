"""Restores and deleted listings: the inverse of soft delete, one transaction
and one root log entry each.

The settled semantics these tests pin:

- `restore_wiki` clears every stamp in the wiki's subtree — documents deleted
  individually earlier, progress and log documents, their sections.
- `restore_document` clears the document, its sections and its wiki's stamp
  when the wiki is deleted; the wiki's sibling documents stay deleted.
- `restore_section` restores one section only when its document (and wiki) is
  live — a deleted document says "restore the document first".
- `list_deleted_*` mirror the live listings for stamped rows only, carrying
  `deleted_at` and `deleted_by`.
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


def _section_id(store, title: str, position: int) -> int:
    return store.execute(
        "SELECT s.id FROM document_content_section s"
        " JOIN document d ON d.id = s.document_id"
        " WHERE d.title = ? AND s.position = ?",
        (title, position),
    ).fetchone()[0]


def _log_bodies(store) -> list[str]:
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


# --- deleted listings ------------------------------------------------------


def test_deleted_listings_are_empty_with_notes(store, path):
    assert read_tools.list_deleted_wikis() == {
        "wikis": [],
        "count": 0,
        "note": "no deleted wikis — nothing is waiting to be restored",
    }
    assert read_tools.list_deleted_documents()["count"] == 0
    assert read_tools.list_deleted_sections()["count"] == 0


def test_deleted_listings_mirror_the_live_lists(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    section = _section_id(store, "Alpha Notes", 1)
    asyncio.run(write.delete_section(section))
    asyncio.run(write.delete_document(alpha))

    wikis = read_tools.list_deleted_wikis()["wikis"]
    assert wikis == []  # the wiki itself is still live

    docs = read_tools.list_deleted_documents()["documents"]
    assert [(d["id"], d["title"], d["type"], d["wiki"]) for d in docs] == [
        (alpha, "Alpha Notes", "document", WIKI)
    ]
    assert docs[0]["deleted_at"] is not None
    assert docs[0]["deleted_by"] == db.AUTHORED_BY

    sections = read_tools.list_deleted_sections()["sections"]
    assert [(s["id"], s["document_id"], s["document_title"], s["position"], s["heading"])
            for s in sections] == [
        (section, alpha, "Alpha Notes", 1, "Overview"),
        (_section_id(store, "Alpha Notes", 2), alpha, "Alpha Notes", 2, "Detail"),
    ]
    assert all(s["deleted_at"] and s["deleted_by"] == db.AUTHORED_BY for s in sections)

    # filters narrow by document / wiki, including when that parent is deleted
    assert read_tools.list_deleted_sections(alpha)["count"] == 2
    assert read_tools.list_deleted_documents(WIKI)["count"] == 1
    with pytest.raises(ToolError, match="no wiki named"):
        read_tools.list_deleted_documents("no-such-wiki")
    with pytest.raises(ToolError, match="no document with id"):
        read_tools.list_deleted_sections(99999)

    asyncio.run(write.delete_wiki(WIKI))
    wikis = read_tools.list_deleted_wikis()["wikis"]
    assert [(w["id"], w["name"]) for w in wikis] == [(_wiki_id(store), WIKI)]
    assert wikis[0]["deleted_at"] is not None
    assert wikis[0]["deleted_by"] == db.AUTHORED_BY
    assert wikis[0]["deleted_document_count"] == 3
    assert read_tools.list_deleted_documents()["count"] == 3
    assert read_tools.list_deleted_documents(WIKI)["count"] == 3


# --- restore_wiki ----------------------------------------------------------


def test_restore_wiki_restores_the_whole_subtree(store, path):
    from openmind import worker

    alpha = _doc_id(store, "Alpha Notes")
    section = _section_id(store, "Alpha Notes", 1)
    _insert_edge(store, "Alpha Notes", "Alpha Progress")
    # Two individual deletes first: a section and then a whole document. The
    # wiki delete follows; restoring the wiki brings all of it back.
    asyncio.run(write.delete_section(section))
    asyncio.run(write.delete_document(alpha))
    asyncio.run(write.delete_wiki(WIKI))
    pending_before = worker.huey.pending_count()

    result = asyncio.run(write.restore_wiki(WIKI))
    assert result["wiki"] == WIKI
    assert result["wiki_id"] == _wiki_id(store)
    assert result["documents_restored"] == 3
    assert result["sections_restored"] == 3
    assert result["attempts"] == 1
    assert result["write_id"]

    wiki = store.execute(
        "SELECT deleted_at, deleted_by FROM wiki WHERE id = ?", (result["wiki_id"],)
    ).fetchone()
    assert wiki["deleted_at"] is None
    assert wiki["deleted_by"] is None
    assert _count(store, "SELECT COUNT(*) FROM document WHERE wiki_id = ?"
                         " AND deleted_at IS NOT NULL", (result["wiki_id"],)) == 0
    assert _count(store, "SELECT COUNT(*) FROM document_content_section s"
                         " JOIN document d ON d.id = s.document_id"
                         " WHERE d.wiki_id = ? AND s.deleted_at IS NOT NULL",
                  (result["wiki_id"],)) == 0

    titles = {d["title"] for d in read_tools.list_documents(WIKI)["documents"]}
    assert titles == {"Alpha Notes", "Alpha Log", "Alpha Progress"}
    assert [s["position"] for s in read_tools.read_document(alpha)["sections"]] == [1, 2]
    assert [s["document_id"] for s in read_tools.list_deleted_sections()["sections"]] == []

    # restored text is searchable again; no re-embed was needed
    assert read_tools.fts_search("kestrel")["count"] == 1
    assert worker.huey.pending_count() == pending_before + 1  # only the log entry

    assert _log_bodies(store)[-1] == (
        "Restored wiki 'test-wiki' with 3 document(s) and 3 section(s)."
    )


def test_restore_wiki_by_id_and_refusals(store, path):
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_wiki(WIKI))
    assert caught.value.field == "wiki"
    assert "already live" in caught.value.reason

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_wiki("no-such-wiki"))
    assert "no wiki named" in caught.value.reason

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_wiki(99999))
    assert caught.value.field == "wiki.id"
    assert "no wiki with id" in caught.value.reason

    wiki_id = _wiki_id(store)
    asyncio.run(write.delete_wiki(wiki_id))
    asyncio.run(write.restore_wiki(wiki_id))
    assert read_tools.list_wikis()["count"] == 1

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_wiki(wiki_id))
    assert "already live" in caught.value.reason


# --- restore_document ------------------------------------------------------


def test_restore_document_restores_its_wiki_but_not_siblings(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    asyncio.run(write.delete_wiki(WIKI))

    result = asyncio.run(write.restore_document(alpha))
    assert result["document_id"] == alpha
    assert result["title"] == "Alpha Notes"
    assert result["wiki_id"] == _wiki_id(store)
    assert result["wiki"] == WIKI
    assert result["wiki_restored"] is True
    assert result["sections_restored"] == 2

    # the document and its sections are live again, as is the wiki row
    assert read_tools.list_wikis()["count"] == 1
    assert [s["position"] for s in read_tools.read_document(alpha)["sections"]] == [1, 2]
    assert [d["title"] for d in read_tools.list_documents(WIKI)["documents"]] == [
        "Alpha Notes"
    ]

    # siblings stay deleted, sections included
    for title in ("Alpha Log", "Alpha Progress"):
        row = store.execute(
            "SELECT deleted_at FROM document WHERE id = ?", (_doc_id(store, title),)
        ).fetchone()
        assert row["deleted_at"] is not None
    assert read_tools.list_deleted_documents()["count"] == 2
    assert read_tools.list_deleted_sections()["count"] == 1

    assert _log_bodies(store)[-1] == (
        "Restored document 'Alpha Notes' with 2 section(s) and its wiki 'test-wiki'."
    )


def test_restore_document_with_a_live_wiki_leaves_the_wiki_alone(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    asyncio.run(write.delete_document(alpha))

    result = asyncio.run(write.restore_document(alpha))
    assert result["wiki_restored"] is False
    assert result["sections_restored"] == 2
    assert _log_bodies(store) == [
        "Deleted document 'Alpha Notes' with 2 section(s).",
        "Restored document 'Alpha Notes' with 2 section(s).",
    ]


def test_restore_document_refuses_progress_log_and_live(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_document(alpha))
    assert "already live" in caught.value.reason

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_document(99999))
    assert caught.value.field == "document_id"
    assert "no document with id" in caught.value.reason

    asyncio.run(write.delete_wiki(WIKI))
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_document(_doc_id(store, "Alpha Progress")))
    assert "history" in caught.value.reason
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_document(_doc_id(store, "Alpha Log")))
    assert "system-only" in caught.value.reason

    root, _ = _make_root_log(store)
    store.execute(
        "UPDATE document SET deleted_at = ?, deleted_by = ? WHERE id = ?",
        (db.utcnow(), db.AUTHORED_BY, root),
    )
    store.commit()
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_document(root))
    assert "root" in caught.value.reason


# --- restore_section -------------------------------------------------------


def test_restore_section_lands_back_in_its_slot(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    section = _section_id(store, "Alpha Notes", 1)
    asyncio.run(write.delete_section(section))

    result = asyncio.run(write.restore_section(section))
    assert result["section_id"] == section
    assert result["document_id"] == alpha
    assert result["position"] == 1
    assert result["heading"] == "Overview"
    assert result["wiki_id"] == _wiki_id(store)

    live = read_tools.read_document(alpha)["sections"]
    assert [(s["position"], s["heading"]) for s in live] == [
        (1, "Overview"),
        (2, "Detail"),
    ]
    assert _log_bodies(store) == [
        "Deleted section 1 of 'Alpha Notes'.",
        "Restored section 1 of 'Alpha Notes'.",
    ]


def test_restore_section_refuses_hidden_document_and_wiki(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    section = _section_id(store, "Alpha Notes", 1)
    asyncio.run(write.delete_section(section))

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_section(_section_id(store, "Alpha Notes", 2)))
    assert "already live" in caught.value.reason

    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_section(99999))
    assert caught.value.field == "section_id"
    assert "no section with id" in caught.value.reason

    asyncio.run(write.delete_document(alpha))
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_section(section))
    assert caught.value.field == "section_id"
    assert "restore the document first" in caught.value.reason

    # restoring the document brings every stamped section with it
    asyncio.run(write.restore_document(alpha))
    assert len(read_tools.read_document(alpha)["sections"]) == 2

    # a deleted wiki blocks a section restore behind its document
    asyncio.run(write.delete_wiki(WIKI))
    with pytest.raises(write.RestoreRejected) as caught:
        asyncio.run(write.restore_section(section))
    assert "restore the document first" in caught.value.reason


# --- reads, search, log and atomicity --------------------------------------


def test_restore_returns_references_to_reads(store, path):
    alpha = _doc_id(store, "Alpha Notes")
    _insert_edge(store, "Alpha Notes", "Alpha Progress")
    asyncio.run(write.delete_wiki(WIKI))
    asyncio.run(write.restore_wiki(WIKI))

    refs = read_tools.read_document(alpha)["references"]
    assert [ref["title"] for ref in refs] == ["Alpha Progress"]


def test_failed_log_append_rolls_the_whole_restore_back(store, path, monkeypatch):
    asyncio.run(write.delete_wiki(WIKI))

    def boom(conn, log_id, entry, now):
        raise sqlite3.OperationalError("disk i/o error")

    monkeypatch.setattr(write, "_append_log", boom)
    with pytest.raises(write.WriteFailed):
        asyncio.run(write.restore_wiki(WIKI))

    wiki = store.execute(
        "SELECT id, deleted_at FROM wiki WHERE name = ?", (WIKI,)
    ).fetchone()
    assert wiki["deleted_at"] is not None
    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document WHERE wiki_id = ? AND deleted_at IS NULL",
            (wiki["id"],),
        )
        == 0
    )
    assert (
        _count(
            store,
            "SELECT COUNT(*) FROM document_content_section s"
            " JOIN document d ON d.id = s.document_id"
            " WHERE d.wiki_id = ? AND s.deleted_at IS NULL",
            (wiki["id"],),
        )
        == 0
    )
    # only the delete's own entry; the restore's entry never landed
    assert _log_bodies(store) == ["Deleted wiki 'test-wiki' with 3 document(s)."]


def test_tool_adapters_map_restore_rejections(store, path):
    from openmind.tools import write as write_tools

    with pytest.raises(ToolError, match="wiki: wiki .* is already live"):
        asyncio.run(write_tools.restore_wiki(WIKI))
    with pytest.raises(ToolError, match="document_id:"):
        asyncio.run(write_tools.restore_document(99999))
    with pytest.raises(ToolError, match="section_id:"):
        asyncio.run(write_tools.restore_section(99999))
