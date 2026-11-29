"""Export tools: one renderer, two entry points, deterministic output.

Every test drives `openmind.tools.export` against the disposable store, the
same rebinding the read tests use, so no assertion can see the live store.

The page format is asserted literally — frontmatter order included — because
the format is the contract with the vault, not a detail of the implementation.
"""

from __future__ import annotations

import sqlite3

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db
from openmind.tools import export as export_tools


# --- store plumbing --------------------------------------------------------


@pytest.fixture()
def path(store, monkeypatch):
    """Rebind the export tools' connection to this test's store."""
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(export_tools.db, "connect", lambda path=None: original(resolved))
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
    deleted: bool = False,
) -> None:
    now = db.utcnow()
    store.execute(
        "INSERT INTO document_content_section"
        " (document_id, position, heading, body, created_at, created_by, updated_at, updated_by,"
        "  deleted_at, deleted_by)"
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


def _edge(store: sqlite3.Connection, source: int, target: int) -> None:
    store.execute(
        "INSERT INTO document_cross_references"
        " (source_document_id, target_document_id, created_at, created_by) VALUES (?, ?, ?, ?)",
        (source, target, db.utcnow(), db.AUTHORED_BY),
    )


@pytest.fixture()
def world(store):
    """A lead section, a hidden section, a link to a hidden document, and a
    progress record whose title follows the vault's `NN_slug` form."""
    wiki = store.execute("SELECT id FROM wiki WHERE name = 'test-wiki'").fetchone()[0]

    lead = _document(store, wiki, "document", "Lead Page")
    _section(store, lead, 1, "opens with prose, as a vault page does")
    _section(store, lead, 2, "second block", heading="Detail")
    _section(store, lead, 3, "hidden block", heading="Secret", deleted=True)

    hidden = _document(store, wiki, "document", "Hidden Page", deleted=True)
    _section(store, hidden, 1, "must never surface")
    _edge(store, lead, hidden)

    numbered = _document(store, wiki, "progress", "01_sourdough")
    _section(store, numbered, 1, "starter fed", heading="What changed")

    awkward = _document(store, wiki, "document", "A/B: Notes")
    _section(store, awkward, 1, "slash and colon in the title")

    store.commit()
    return {"wiki": wiki, "lead": lead, "hidden": hidden, "progress": numbered, "awkward": awkward}


def _doc(store: sqlite3.Connection, title: str) -> int:
    return store.execute("SELECT id FROM document WHERE title = ?", (title,)).fetchone()[0]


# --- export_document: format ----------------------------------------------


def test_export_renders_frontmatter_body_and_footer(world, path):
    page = export_tools.export_document(world["lead"])

    assert page["document_id"] == world["lead"]
    assert page["title"] == "Lead Page"
    assert page["type"] == "document"
    assert page["vault_type"] == "note"
    assert page["filename"] == "Lead Page.md"
    assert page["path"] == "test-wiki/Lead Page.md"

    lines = page["content"].splitlines()
    assert lines[0] == "---"
    assert lines[1] == "type: note"
    assert lines[2].startswith("created: ")
    assert lines[3].startswith("updated: ")
    assert lines[4] == 'tags: ["test-wiki"]'
    assert lines[5] == "---"
    assert lines[6] == ""
    assert lines[7] == "# Lead Page"
    assert lines[9] == "opens with prose, as a vault page does"
    assert "## Detail" in lines
    assert lines[-1] == f"<!-- openmind_id: {world['lead']}; wiki: test-wiki -->"


def test_export_omits_a_deleted_section(world, path):
    content = export_tools.export_document(world["lead"])["content"]

    assert "## Secret" not in content
    assert "hidden block" not in content


def test_export_lists_live_connections_sorted(world, path):
    store = db.connect(path)
    target_a = _document(store, world["wiki"], "document", "Zeta Page")
    target_b = _document(store, world["wiki"], "document", "Eta Page")
    _edge(store, world["lead"], target_a)
    _edge(store, world["lead"], target_b)
    store.commit()
    store.close()

    content = export_tools.export_document(world["lead"])["content"]

    assert "## Connections" in content
    assert content.index("- [[Eta Page]]") < content.index("- [[Zeta Page]]")
    assert "[[Hidden Page]]" not in content


def test_export_renders_a_progress_record_in_the_vault_form(world, path):
    page = export_tools.export_document(world["progress"])

    assert page["vault_type"] == "progress"
    assert page["filename"] == "01_sourdough.md"
    assert page["path"] == "test-wiki/progress/01_sourdough.md"

    lines = page["content"].splitlines()
    assert lines[1] == "type: progress"
    assert lines[2].startswith("date: ")
    assert lines[3] == f"agent: {db.AUTHORED_BY}"
    assert lines[4] == "status: done"
    assert lines[5] == 'tags: ["test-wiki"]'
    assert "# 01 — sourdough" in lines


def test_export_sanitises_a_filename_without_changing_the_heading(world, path):
    page = export_tools.export_document(world["awkward"])

    assert page["filename"] == "A-B- Notes.md"
    assert "# A/B: Notes" in page["content"]


def test_export_quotes_a_wiki_name_that_would_break_yaml(store, path):
    wiki = _wiki(store, "Notes, Vol 2")
    doc = _document(store, wiki, "document", "Comma Page")
    _section(store, doc, 1, "body")
    store.commit()

    content = export_tools.export_document(doc)["content"]

    assert 'tags: ["Notes, Vol 2"]' in content


def test_export_is_byte_deterministic(world, path):
    first = export_tools.export_document(world["lead"])["content"]
    second = export_tools.export_document(world["lead"])["content"]

    assert first == second


def test_export_rejects_a_bad_id(path):
    with pytest.raises(ToolError, match="no live document with id 9999"):
        export_tools.export_document(9999)


# --- export_wiki: the loop -------------------------------------------------


def test_export_wiki_returns_every_live_document_in_title_order(world, path):
    payload = export_tools.export_wiki("TEST-WIKI")  # case-insensitive

    assert payload["wiki"] == "test-wiki"
    assert payload["count"] == len(payload["files"])
    titles = [page["title"] for page in payload["files"]]
    assert titles == sorted(titles, key=str.lower)
    assert {"Alpha Log", "Alpha Notes", "Alpha Progress", "Lead Page"} <= set(titles)
    assert "Hidden Page" not in titles
    assert all(page["content"] for page in payload["files"])


def test_export_wiki_without_content_returns_names_only(world, path):
    payload = export_tools.export_wiki("test-wiki", include_content=False)

    assert payload["files"]
    for page in payload["files"]:
        assert "content" not in page
        assert page["path"].endswith(".md")


def test_export_wiki_dedupes_colliding_filenames(store, path):
    wiki = _wiki(store, "Clash Wiki")
    for title in ("A/B", "A:B"):
        doc = _document(store, wiki, "document", title)
        _section(store, doc, 1, "body")
    store.commit()

    files = export_tools.export_wiki("Clash Wiki")["files"]

    assert [page["filename"] for page in files] == ["A-B.md", "A-B-2.md"]


def test_export_wiki_notes_an_empty_wiki(store, path):
    _wiki(store, "Empty Wiki")
    store.commit()

    payload = export_tools.export_wiki("Empty Wiki")

    assert payload["count"] == 0
    assert "note" in payload


def test_export_wiki_rejects_an_unknown_name(path):
    with pytest.raises(ToolError, match="no live wiki named"):
        export_tools.export_wiki("No Such Wiki")


def test_export_wiki_rejects_a_non_boolean_include_content(world, path):
    with pytest.raises(ToolError, match="include_content"):
        export_tools.export_wiki("test-wiki", include_content="yes")
