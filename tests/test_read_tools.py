"""Read tools: one store, no bodies where nobody asked for bodies.

Every test drives `openmind.tools.read` against the disposable store — the same
rebinding trick the write tests use — so no assertion can touch the live store.

The fixture world adds what `seed.py` deliberately omits: a second wiki, a
soft-deleted document, a document inside a soft-deleted wiki, and a root log
with two entries at different timestamps.
"""

from __future__ import annotations

import asyncio
import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db
from openmind.tools import read as read_tools

NOW_OLD = "2026-11-20T09:00:00Z"
NOW_NEW = "2026-11-21T09:00:00Z"


# --- store plumbing --------------------------------------------------------


@pytest.fixture()
def path(store, monkeypatch):
    """Rebind the read tools' connection to this test's store."""
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(read_tools.db, "connect", lambda path=None: original(resolved))
    return resolved


def _type_id(store: sqlite3.Connection, name: str) -> int:
    return store.execute("SELECT id FROM document_type WHERE name = ?", (name,)).fetchone()[0]


def _wiki(store: sqlite3.Connection, name: str) -> int:
    now = db.utcnow()
    return store.execute(
        "INSERT INTO wiki (name, created_at, created_by, updated_at, updated_by)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid


def _document(
    store: sqlite3.Connection,
    wiki_id: int | None,
    type_name: str,
    title: str,
    *,
    deleted: bool = False,
) -> int:
    now = db.utcnow()
    return store.execute(
        "INSERT INTO document (wiki_id, type_id, title,"
        "  created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            wiki_id,
            _type_id(store, type_name),
            title,
            now,
            db.AUTHORED_BY,
            now,
            db.AUTHORED_BY,
            now if deleted else None,
            db.AUTHORED_BY if deleted else None,
        ),
    ).lastrowid


def _section(
    store: sqlite3.Connection,
    document_id: int,
    position: int,
    body: str,
    *,
    heading: str = "",
    created_at: str | None = None,
) -> None:
    ts = created_at or db.utcnow()
    store.execute(
        "INSERT INTO document_content_section"
        " (document_id, position, heading, body, created_at, created_by, updated_at, updated_by)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (document_id, position, heading, body, ts, db.AUTHORED_BY, ts, db.AUTHORED_BY),
    )


def _edge(store: sqlite3.Connection, source: int, target: int, created_at: str) -> None:
    store.execute(
        "INSERT INTO document_cross_references"
        " (source_document_id, target_document_id, created_at, created_by) VALUES (?, ?, ?, ?)",
        (source, target, created_at, db.AUTHORED_BY),
    )


def _doc_id(store: sqlite3.Connection, title: str) -> int:
    return store.execute("SELECT id FROM document WHERE title = ?", (title,)).fetchone()[0]


@pytest.fixture()
def world(store):
    """Second wiki, hidden rows, and a root log whose entries carry edges."""
    second = _wiki(store, "Second Wiki")
    beta = _document(store, second, "document", "Beta Notes")
    _section(store, beta, 1, "granite ledger")

    hidden = _document(store, second, "document", "Beta Hidden", deleted=True)
    _section(store, hidden, 1, "not to be seen")

    ghost = _wiki(store, "Ghost Wiki")
    ghost_doc = _document(store, ghost, "document", "Ghost Notes")
    _section(store, ghost_doc, 1, "should never surface")
    store.execute(
        "UPDATE wiki SET deleted_at = ?, deleted_by = 'test' WHERE id = ?",
        (db.utcnow(), ghost),
    )

    alpha = _doc_id(store, "Alpha Notes")
    progress = _doc_id(store, "Alpha Progress")
    _edge(store, alpha, progress, db.utcnow())
    _edge(store, alpha, hidden, db.utcnow())  # must not surface

    log = _document(store, None, "log", "log")
    _section(store, log, 1, "Created wiki 'test-wiki'.", created_at=NOW_OLD)
    _section(store, log, 2, "Wrote 'Alpha Notes'.", created_at=NOW_NEW)
    _edge(store, log, progress, NOW_NEW)  # same transaction, same timestamp

    store.commit()
    return {
        "wiki": store.execute("SELECT id FROM wiki WHERE name = 'test-wiki'").fetchone()[0],
        "alpha": alpha,
        "progress": progress,
        "log": log,
        "hidden": hidden,
        "beta": beta,
    }


# --- list_wikis ------------------------------------------------------------


def test_list_wikis_counts_live_documents(world, path):
    listing = read_tools.list_wikis()
    assert listing["count"] == 2

    wikis = {row["name"]: row for row in listing["wikis"]}

    assert set(wikis) == {"test-wiki", "Second Wiki"}
    assert wikis["test-wiki"]["document_count"] == 3  # seeded notes, log, progress
    assert wikis["Second Wiki"]["document_count"] == 1  # Beta Hidden is deleted
    for row in wikis.values():
        assert {"id", "name", "created_at", "updated_at", "document_count"} <= set(row)

    assert [row["name"] for row in read_tools.list_wikis()["wikis"]] == ["Second Wiki", "test-wiki"]


# --- list_documents --------------------------------------------------------


def test_list_documents_hides_deleted_rows_and_scopes_by_wiki(world, path):
    listing = read_tools.list_documents()
    assert listing["count"] == len(listing["documents"])

    titles = [row["title"] for row in listing["documents"]]

    assert titles == sorted(titles, key=str.lower)
    assert {"Alpha Log", "Alpha Notes", "Alpha Progress", "Beta Notes", "log"} <= set(titles)
    assert "Beta Hidden" not in titles  # soft-deleted document
    assert "Ghost Notes" not in titles  # document inside a soft-deleted wiki

    scoped = read_tools.list_documents("SECOND WIKI")["documents"]  # case-insensitive match
    assert [row["title"] for row in scoped] == ["Beta Notes"]
    assert scoped[0]["wiki"] == "Second Wiki"
    assert scoped[0]["type"] == "document"
    assert "sections" not in scoped[0]

    with pytest.raises(ToolError, match="no live wiki"):
        read_tools.list_documents("Ghost Wiki")


# --- read_document ---------------------------------------------------------


def test_read_document_returns_sections_and_bare_references(world, path):
    doc = read_tools.read_document(world["alpha"])

    assert doc["document_id"] == world["alpha"]
    assert doc["title"] == "Alpha Notes"
    assert doc["type"] == "document"
    assert doc["wiki"] == {"id": world["wiki"], "name": "test-wiki"}
    assert [section["position"] for section in doc["sections"]] == [1, 2]
    assert doc["sections"][0]["body"] == "kestrel roosts on the cliff"

    assert doc["references"] == [
        {"document_id": world["progress"], "title": "Alpha Progress", "sections": None}
    ]


def test_read_document_flag_inlines_reference_sections_one_level(world, path):
    doc = read_tools.read_document(world["alpha"], include_cross_reference_content=True)

    reference = doc["references"][0]
    assert [
        {"position": s["position"], "heading": s["heading"], "body": s["body"]}
        for s in reference["sections"]
    ] == [
        {
            "position": 1,
            "heading": "Done",
            "body": "scaffold and persistence layer landed",
        }
    ]
    assert isinstance(reference["sections"][0]["id"], int)
    assert "references" not in reference  # one level only

    root_log = read_tools.read_document(world["log"], include_cross_reference_content=True)
    assert root_log["type"] == "log"
    assert root_log["wiki"] is None
    assert [section["body"] for section in root_log["sections"]] == [
        "Created wiki 'test-wiki'.",
        "Wrote 'Alpha Notes'.",
    ]
    assert root_log["references"][0]["sections"][0]["body"] == (
        "scaffold and persistence layer landed"
    )


def test_read_document_refuses_deleted_ids(world, path):
    with pytest.raises(ToolError, match="no live document"):
        read_tools.read_document(world["hidden"])

    with pytest.raises(ToolError, match="must be an integer"):
        read_tools.read_document("7")  # type: ignore[arg-type]


# --- log_recall ------------------------------------------------------------


def test_log_recall_orders_entries_and_resolves_progress(world, path):
    entries = read_tools.log_recall()["entries"]

    assert [entry["entry"] for entry in entries] == [
        "Created wiki 'test-wiki'.",
        "Wrote 'Alpha Notes'.",
    ]
    # Hand-seeded rows have no edge; log_recall reports that as null rather
    # than inventing a target. Real writes always own one.
    assert entries[0]["progress"] is None
    assert entries[1]["progress"] == {
        "document_id": world["progress"],
        "title": "Alpha Progress",
        "wiki": "test-wiki",
    }
    assert entries[1]["created_at"] == NOW_NEW


def test_log_recall_filters_by_since_and_limit(world, path):
    assert [entry["entry"] for entry in read_tools.log_recall(since="2026-11-21")["entries"]] == [
        "Wrote 'Alpha Notes'."
    ]
    assert [entry["entry"] for entry in read_tools.log_recall(limit=1)["entries"]] == [
        "Wrote 'Alpha Notes'."
    ]

    with pytest.raises(ToolError, match="ISO-8601"):
        read_tools.log_recall(since="yesterday")
    with pytest.raises(ToolError, match=">= 1"):
        read_tools.log_recall(limit=0)


def test_two_writes_in_one_second_keep_their_own_progress_records(path, monkeypatch):
    """The live defect: the log entry and the edge that points at its progress
    document are written to different tables and joined only by a second.

    A wiki creation that wrote no record left one entry edgeless in that second,
    so the pairing handed the write's record to the creation. Now every entry
    owns exactly one edge, both sequences follow write order, and the two rows
    stay apart even with the clock frozen."""
    from openmind import write

    monkeypatch.setattr(write.db, "utcnow", lambda: "2026-11-29T07:31:18Z")

    asyncio.run(write.create_wiki("sourdough", write_id="t1"))
    asyncio.run(
        write.write_document(
            {
                "wiki": "sourdough",
                "title": "Sourdough Starter",
                "sections": [{"position": 1, "heading": "Feeding", "body": "flour and water"}],
                "log_entry": "Wrote the sourdough starter note.",
                "progress": {
                    "slug": "sourdough-starter",
                    "sections": [{"position": 1, "heading": "What changed", "body": "New page."}],
                },
            },
            write_id="t2",
        )
    )

    same_second = [e for e in read_tools.log_recall()["entries"]
                   if e["created_at"] == "2026-11-29T07:31:18Z"]
    assert [e["entry"] for e in same_second] == [
        "Created wiki 'sourdough'.",
        "Wrote the sourdough starter note.",
    ]
    assert [e["progress"]["title"] for e in same_second] == [
        "01_sourdough",
        "02_sourdough-starter",
    ]
    assert all(e["progress"] is not None for e in same_second)


def test_log_recall_on_a_store_without_a_root_log(store, path):
    assert read_tools.log_recall() == {
        "entries": [],
        "count": 0,
        "full_result_count": 0,
        "limit": 50,
        "offset": 0,
        "next_offset": None,
        "note": "the store has no log yet — nothing has been written",
    }


def test_log_recall_pages_through_the_envelope(world, path):
    listing = read_tools.log_recall(limit=1)

    assert listing["count"] == 1
    assert listing["full_result_count"] == 2
    assert listing["offset"] == 0
    assert listing["next_offset"] == 1
    # The newest entry comes first; paging forward reaches the older one.
    assert listing["entries"][0]["entry"] == "Wrote 'Alpha Notes'."

    second = read_tools.log_recall(limit=1, offset=1)
    assert second["entries"][0]["entry"] == "Created wiki 'test-wiki'."
    assert second["next_offset"] is None

    past = read_tools.log_recall(limit=1, offset=5)
    assert past["entries"] == []
    assert past["full_result_count"] == 2
    assert "offset 5" in past["note"]


def test_log_recall_rejects_a_page_it_cannot_honour(world, path):
    with pytest.raises(ToolError, match="limit"):
        read_tools.log_recall(limit=101)
    with pytest.raises(ToolError, match="limit"):
        read_tools.log_recall(limit=0)
    with pytest.raises(ToolError, match="offset"):
        read_tools.log_recall(offset=-1)


def test_listings_on_an_empty_store_say_so(tmp_path, monkeypatch):
    """The defect this fixes: an empty list serialised to NO text block, so the
    agent saw `"content": []` and could not tell empty from broken."""
    empty = tmp_path / "empty-test.db"
    conn = db.connect(empty)
    assert db.bootstrap(conn) is True
    conn.close()
    original = db.connect
    monkeypatch.setattr(read_tools.db, "connect", lambda path=None: original(empty))

    assert read_tools.list_wikis() == {
        "wikis": [],
        "count": 0,
        "note": "no wikis yet — create one with create_wiki(name)",
    }
    assert read_tools.list_documents() == {
        "documents": [],
        "count": 0,
        "note": "the store has no live documents yet",
    }
    assert read_tools.log_recall()["count"] == 0
    assert read_tools.semantic_search("anything")["note"] == (
        "no section in the store is embedded yet — write a document and the "
        "worker will embed it"
    )


# --- db.connection ---------------------------------------------------------


def test_db_connection_bootstraps_and_closes(tmp_path):
    with db.connection(tmp_path / "connection-test.db") as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM document_type").fetchone()[0] == 3

    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")


# --- fts_search ------------------------------------------------------------


def _section_row(
    conn: sqlite3.Connection,
    document_id: int,
    position: int,
    heading: str,
    body: str,
    *,
    deleted: bool = False,
) -> None:
    """Insert one section; the FTS triggers index it inside the same write.

    `deleted` sets the soft-delete pair after the insert, exactly as a cascade
    would — the FTS row survives, which is what makes the filter test honest.
    """
    now = db.utcnow()
    conn.execute(
        "INSERT INTO document_content_section (document_id, position, heading, body,"
        " created_at, created_by, updated_at, updated_by, deleted_at, deleted_by)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            document_id,
            position,
            heading,
            body,
            now,
            db.AUTHORED_BY,
            now,
            db.AUTHORED_BY,
            now if deleted else None,
            db.AUTHORED_BY if deleted else None,
        ),
    )
    conn.commit()


def test_fts_search_matches_a_token(store, path):
    result = read_tools.fts_search("kestrel")

    assert result["count"] == 1
    match = result["matches"][0]
    assert match["heading"] == "Overview"
    assert match["document_title"] == "Alpha Notes"
    assert match["wiki"] == "test-wiki"
    assert match["body"] == "kestrel roosts on the cliff"
    assert isinstance(match["score"], float)


def test_fts_search_phrase_requires_the_words_in_order(store, path):
    assert read_tools.fts_search('"kestrel roosts"')["count"] == 1

    miss = read_tools.fts_search('"kestrel basalt"')
    assert miss["count"] == 0
    assert "no live section matches" in miss["note"]


def test_fts_search_wiki_filter_ignores_case(store, path):
    other = _wiki(store, "other-wiki")
    document_id = _document(store, other, "document", "Other Notes")
    _section_row(store, document_id, 1, "Elsewhere", "kestrel flies elsewhere")

    assert read_tools.fts_search("kestrel")["count"] == 2
    assert read_tools.fts_search("kestrel", wiki="other-wiki")["count"] == 1
    assert read_tools.fts_search("kestrel", wiki="TEST-WIKI")["count"] == 1


def test_fts_search_names_an_unknown_wiki(store, path):
    with pytest.raises(ToolError, match="wiki: no live wiki named 'nosuch'"):
        read_tools.fts_search("kestrel", wiki="nosuch")


def test_fts_search_turns_syntax_errors_into_query_errors(store, path):
    with pytest.raises(ToolError, match="^query:"):
        read_tools.fts_search("kestrel (")


def test_fts_search_rejects_an_empty_query(store, path):
    with pytest.raises(ToolError, match="query: must be a non-empty string"):
        read_tools.fts_search("   ")


def test_fts_search_hides_a_deleted_section(store, path):
    document_id = _document(store, 1, "document", "Deleted Notes")
    _section_row(store, document_id, 1, "Gone", "kestrel secret", deleted=True)

    assert read_tools.fts_search("kestrel")["count"] == 1


def test_fts_search_says_the_store_is_empty(store, path):
    store.execute("DELETE FROM document_content_section")
    store.commit()

    result = read_tools.fts_search("kestrel")

    assert result["count"] == 0
    assert "no live sections yet" in result["note"]


# --- table_search ----------------------------------------------------------


def test_table_search_crawls_the_whole_wiki(store, path):
    result = read_tools.table_search(1)

    assert result["count"] == 3
    assert [row["document_title"] for row in result["rows"]] == [
        "Alpha Notes",
        "Alpha Notes",
        "Alpha Progress",
    ]
    assert [row["position"] for row in result["rows"]] == [1, 2, 1]
    assert result["rows"][0]["type"] == "document"


def test_table_search_contains_is_case_insensitive(store, path):
    result = read_tools.table_search(1, contains="BASALT")

    assert result["count"] == 1
    assert result["rows"][0]["heading"] == "Detail"


def test_table_search_contains_treats_wildcards_literally(store, path):
    document_id = _document(store, 1, "document", "Stats Notes")
    _section_row(store, document_id, 1, "Load", "100% basalt load")

    assert read_tools.table_search(1, contains="%")["count"] == 1
    assert read_tools.table_search(1, contains="_")["count"] == 0


def test_table_search_hides_a_deleted_section(store, path):
    document_id = _document(store, 1, "document", "Deleted Notes")
    _section_row(store, document_id, 1, "Gone", "basalt gone", deleted=True)

    assert read_tools.table_search(1)["count"] == 3


def test_table_search_names_an_unknown_wiki_id(store, path):
    with pytest.raises(ToolError, match="wiki_id: no live wiki with id 9999"):
        read_tools.table_search(9999)


def test_table_search_rejects_a_non_integer_id(store, path):
    with pytest.raises(ToolError, match="wiki_id: must be an integer"):
        read_tools.table_search("test-wiki")


def test_fts_search_notes_an_empty_filter_result(store, path):
    result = read_tools.table_search(1, contains="wombat")

    assert result["count"] == 0
    assert "contains 'wombat'" in result["note"]


# --- search envelope --------------------------------------------------------


def _seed_fts_sections(store, n: int) -> None:
    document_id = _document(store, 1, "document", "Paging Notes")
    for position in range(1, n + 1):
        _section_row(store, document_id, position, "Paging", f"wombat section {position}")


def test_fts_search_pages_with_the_envelope(store, path):
    _seed_fts_sections(store, 12)

    first = read_tools.fts_search("wombat", limit=10)
    assert first["count"] == 10
    assert first["full_result_count"] == 12
    assert first["limit"] == 10
    assert first["offset"] == 0
    assert first["next_offset"] == 10

    second = read_tools.fts_search("wombat", limit=10, offset=10)
    assert second["count"] == 2
    assert second["next_offset"] is None
    first_ids = {m["section_id"] for m in first["matches"]}
    assert first_ids.isdisjoint(m["section_id"] for m in second["matches"])

    past = read_tools.fts_search("wombat", limit=10, offset=20)
    assert past["matches"] == []
    assert past["full_result_count"] == 12
    assert "offset 20" in past["note"]


def test_fts_search_validates_the_page(store, path):
    with pytest.raises(ToolError, match="limit"):
        read_tools.fts_search("kestrel", limit=101)
    with pytest.raises(ToolError, match="limit"):
        read_tools.fts_search("kestrel", limit=0)
    with pytest.raises(ToolError, match="offset"):
        read_tools.fts_search("kestrel", offset=-1)


def test_targeted_reads_stay_unpaged(store, path):
    """table_search is a direct read by id: no envelope, everything returned."""
    listing = read_tools.table_search(1)
    assert "next_offset" not in listing
    assert "full_result_count" not in listing
    assert listing["count"] == len(listing["rows"])
