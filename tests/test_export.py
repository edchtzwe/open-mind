"""Export tools: one renderer, three surfaces, deterministic output.

Every test drives `openmind.tools.export` against the disposable store, the
same rebinding the read tests use, so no assertion can see the live store.

The page format is asserted literally — frontmatter order included — because
the format is the contract with the vault, not a detail of the implementation.
Wiki export is queued: the tool's job is the row, the worker's job is the
folder, and `export_wiki_status` reads the row — never the queue.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db, worker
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


def test_export_carries_no_connections_section(world, path):
    """Cross-references are store data. A page is what was written."""
    content = export_tools.export_document(world["lead"])["content"]

    assert "## Connections" not in content
    assert "[[" not in content


def test_export_refuses_the_log_document(store, path):
    log = _doc(store, "Alpha Log")

    with pytest.raises(ToolError, match="audit trail"):
        export_tools.export_document(log)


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


# --- export_wiki: the queue, the row, the folder ---------------------------


def test_export_wiki_enqueues_one_task_and_returns_queued(world, path):
    payload = export_tools.export_wiki("TEST-WIKI")  # case-insensitive

    assert payload["wiki"] == "test-wiki"
    assert payload["status"] == "queued"
    assert isinstance(payload["job_id"], int)
    # One task, carrying only the job id — the queue never carries pages.
    assert worker.huey.pending_count() == 1
    task = worker.huey.dequeue()
    assert task is not None and type(task) is worker.export_wiki_job.task_class
    assert task.args == (payload["job_id"],)
    worker.huey.flush()


def test_export_wiki_stores_the_subject_not_a_wiki_fk(world, store, path):
    """v4 magic FK: the row carries subject_type + subject_id, and no
    wiki_id column exists for a future subject type to collide with."""
    payload = export_tools.export_wiki("test-wiki")

    row = store.execute(
        "SELECT subject_type, subject_id FROM export_job WHERE id = ?",
        (payload["job_id"],),
    ).fetchone()
    assert row["subject_type"] == db.SubjectType.WIKI
    assert row["subject_id"] == world["wiki"]
    columns = {
        r["name"]
        for r in store.execute("PRAGMA table_info(export_job)").fetchall()
    }
    assert "wiki_id" not in columns
    assert {"subject_type", "subject_id"} <= columns


def test_status_before_the_worker_runs_says_queued(world, path):
    job_id = export_tools.export_wiki("test-wiki")["job_id"]

    status = export_tools.export_wiki_status(job_id)

    assert status["status"] == "queued"
    assert "path" not in status and "files" not in status and "error" not in status


def test_export_wiki_rejects_an_unknown_name(path):
    with pytest.raises(ToolError, match="no live wiki named"):
        export_tools.export_wiki("No Such Wiki")


def test_export_wiki_rejects_an_empty_name(path):
    with pytest.raises(ToolError, match="wiki: must be a non-empty string"):
        export_tools.export_wiki("   ")


def test_export_wiki_status_rejects_unknown_and_malformed_ids(path):
    with pytest.raises(ToolError, match="no export job with id 999999"):
        export_tools.export_wiki_status(999999)
    with pytest.raises(ToolError, match="job_id"):
        export_tools.export_wiki_status("1")
    with pytest.raises(ToolError, match="job_id"):
        export_tools.export_wiki_status(True)


def test_render_wiki_pages_returns_exportable_pages_in_title_order(world, store):
    pages = export_tools.render_wiki_pages(store, "TEST-WIKI")

    titles = [page["title"] for page in pages]
    assert titles == sorted(titles, key=str.lower)
    assert {"Alpha Notes", "Alpha Progress", "Lead Page", "01_sourdough"} <= set(titles)
    assert "Hidden Page" not in titles
    assert "Alpha Log" not in titles  # the audit trail is not a page
    assert all(page["content"] for page in pages)


def test_render_wiki_pages_dedupes_colliding_filenames(store):
    wiki = _wiki(store, "Clash Wiki")
    for title in ("A/B", "A:B"):
        doc = _document(store, wiki, "document", title)
        _section(store, doc, 1, "body")
    store.commit()

    pages = export_tools.render_wiki_pages(store, "Clash Wiki")

    assert [page["filename"] for page in pages] == ["A-B.md", "A-B-2.md"]


def _run_job(job_id: int) -> None:
    """The worker's body, executed the way test_worker runs embeds — no
    consumer, no model, no network."""
    worker.export_wiki_job.call_local(job_id)


def test_export_job_renders_the_folder_and_status_reports_it(world, path, tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_export_root", lambda: tmp_path)
    job_id = export_tools.export_wiki("test-wiki")["job_id"]

    _run_job(job_id)

    status = export_tools.export_wiki_status(job_id)
    assert status["status"] == "done"
    folder = Path(status["path"])
    assert folder == tmp_path / f"job-{job_id}"
    for relative in status["files"]:
        assert (folder / relative).is_file()
    # Byte-for-byte what export_document returns: one renderer, two paths.
    on_disk = (folder / "test-wiki/Lead Page.md").read_text(encoding="utf-8")
    assert on_disk == export_tools.export_document(world["lead"])["content"]
    assert not (tmp_path / f".tmp-{job_id}").exists()  # renamed away, not left behind


def test_export_job_on_an_empty_wiki_is_done_with_a_note(store, path, tmp_path, monkeypatch):
    _wiki(store, "Empty Wiki")
    store.commit()
    monkeypatch.setattr(worker, "_export_root", lambda: tmp_path)

    job_id = export_tools.export_wiki("Empty Wiki")["job_id"]
    _run_job(job_id)

    status = export_tools.export_wiki_status(job_id)
    assert status["status"] == "done"
    assert status["files"] == []
    assert "note" in status  # "nothing to export" must not read as "the job broke"


def test_export_job_fails_honestly_when_the_wiki_vanishes(world, store, path, tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "_export_root", lambda: tmp_path)
    job_id = export_tools.export_wiki("test-wiki")["job_id"]
    store.execute(
        "UPDATE wiki SET deleted_at = ?, deleted_by = ? WHERE name = 'test-wiki'",
        (db.utcnow(), db.AUTHORED_BY),
    )
    store.commit()

    with pytest.raises(ValueError, match="no live wiki"):
        _run_job(job_id)  # the attempt raises so Huey can retry; the row records it

    status = export_tools.export_wiki_status(job_id)
    assert status["status"] == "failed"
    assert "no live wiki" in status["error"]
    assert not (tmp_path / f"job-{job_id}").exists()
    assert not (tmp_path / f".tmp-{job_id}").exists()  # the failed attempt cleaned up


def test_a_reentered_job_replaces_its_folder_whole(world, path, tmp_path, monkeypatch):
    """The crash window: the rename landed, the flip to `done` did not. The
    retry re-enters a row still `running` and must rebuild the folder, never
    stack files into it."""
    monkeypatch.setattr(worker, "_export_root", lambda: tmp_path)
    job_id = export_tools.export_wiki("test-wiki")["job_id"]
    _run_job(job_id)
    folder = tmp_path / f"job-{job_id}"
    stale = folder / "stale-from-a-previous-attempt.md"
    stale.write_text("left behind by the crash\n", encoding="utf-8")

    # Back to the crash window: not done, final folder already present.
    with db.connection() as conn:
        conn.execute(
            "UPDATE export_job SET status = 'running' WHERE id = :id", {"id": job_id}
        )
        conn.commit()
    _run_job(job_id)

    assert not stale.exists()  # replaced wholesale, never merged into
    status = export_tools.export_wiki_status(job_id)
    assert status["status"] == "done"
    assert len(status["files"]) == len(list(folder.rglob("*.md")))


def test_enqueue_refusal_is_recorded_on_the_row_not_just_logged(world, path, monkeypatch):
    """A refused queue must leave a row the status tool can report — a job
    stuck at `queued` forever would be a lie."""
    def boom(job_id):
        raise OSError("queue file is gone")

    monkeypatch.setattr(worker, "export_wiki_job", boom)
    job_id = export_tools.export_wiki("test-wiki")["job_id"]  # noqa: F841 — assigned for clarity

    status = export_tools.export_wiki_status(job_id)

    assert status["status"] == "failed"
    assert "queue file is gone" in status["error"]
