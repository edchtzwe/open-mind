"""doctor: counts, the suggestion, and the refusals — never auto-reconcile.

The CLI's exit code is the contract a wake script branches on: 0 healthy,
1 anything to act on. `--reconcile` enqueues; it never consumes.
"""

from __future__ import annotations

import pytest

from openmind import db, doctor, embedding, worker


@pytest.fixture()
def path(store, monkeypatch):
    resolved = __import__("conftest").resolve_test_db()
    original = db.connect
    monkeypatch.setattr(db, "connect", lambda path=None: original(resolved))
    monkeypatch.setattr(worker.db, "connect", lambda path=None: original(resolved))
    return resolved


def _set_stale(store, section_id):
    store.execute(
        "UPDATE document_content_section SET embedding = ?, embedding_model = 'old-model',"
        " embedding_text = 'text' WHERE id = ?",
        (embedding.vector_to_blob([1.0]), section_id),
    )
    store.commit()


def test_healthy_exit_is_zero_when_everything_is_embedded(store, path, capsys):
    # Embed every live section with the configured model.
    for row in store.execute(
        "SELECT id FROM document_content_section WHERE embedding IS NULL"
    ).fetchall():
        store.execute(
            "UPDATE document_content_section SET embedding = ?, embedding_model = ?,"
            " embedding_text = 'text' WHERE id = ?",
            (embedding.vector_to_blob([0.1]), embedding.configured_model_name(), row["id"]),
        )
    store.commit()

    assert doctor.main([]) == 0
    out = capsys.readouterr().out
    assert "healthy" in out
    assert worker.huey.pending_count() == 0  # diagnosis only


def test_pending_suggests_reconcile_and_exits_one(store, path, capsys):
    assert doctor.main([]) == 1
    out = capsys.readouterr().out
    assert "pending" in out
    assert "--reconcile" in out
    assert worker.huey.pending_count() == 0  # suggestion, not action


def test_reconcile_enqueues_pending_then_recounts(store, path, capsys):
    before = len(worker.pending_section_ids(store))

    assert doctor.main(["--reconcile"]) == 1  # pending goes to 0, but was unhealthy
    out = capsys.readouterr().out
    assert f"queued {before} section(s)" in out
    assert worker.huey.pending_count() == 1  # one batch task for all ids


def test_stale_is_loud_and_names_the_choices(store, path, capsys):
    _set_stale(store, worker.pending_section_ids(store)[0])
    # Embed the rest so 'stale' is the only complaint.
    for row in store.execute(
        "SELECT id FROM document_content_section WHERE embedding IS NULL"
    ).fetchall():
        store.execute(
            "UPDATE document_content_section SET embedding = ?, embedding_model = ?,"
            " embedding_text = 'text' WHERE id = ?",
            (embedding.vector_to_blob([0.1]), embedding.configured_model_name(), row["id"]),
        )
    store.commit()

    assert doctor.main([]) == 1
    out = capsys.readouterr().out
    assert "reembed" in out and "openrouter_model" in out
    assert worker.huey.pending_count() == 0  # reconcile never fixes drift


def test_broken_records_are_named_as_an_architecture_fault(store, path, capsys, monkeypatch):
    """The CHECK makes a broken row impossible to write through the API, so
    the counter itself is asserted clean above; the report path is driven
    directly to prove the loud refusal fires."""
    monkeypatch.setattr(
        doctor, "report", lambda conn: {"pending": 0, "stale": 0, "broken": 2, "model": "m"}
    )
    assert doctor.main([]) == 1
    out = capsys.readouterr().out
    assert "corrupted embedding record" in out
    assert "semantic search is unsafe" in out
    assert worker.huey.pending_count() == 0  # broken is not reconcilable


def _embed_everything(store):
    for row in store.execute(
        "SELECT id FROM document_content_section WHERE embedding IS NULL"
    ).fetchall():
        store.execute(
            "UPDATE document_content_section SET embedding = ?, embedding_model = ?,"
            " embedding_text = 'text' WHERE id = ?",
            (embedding.vector_to_blob([0.1]), embedding.configured_model_name(), row["id"]),
        )
    store.commit()


def _make_wiki(store, name: str) -> int:
    """A wiki with no documents, so a hard DELETE clears it (no FK from
    export_job at v4, and nothing else references it)."""
    now = db.utcnow()
    return store.execute(
        "INSERT INTO wiki (name, created_at, created_by, updated_at, updated_by)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid


def _queue_export(store, wiki_id: int) -> int:
    now = db.utcnow()
    return store.execute(
        "INSERT INTO export_job (subject_type, subject_id, created_at, created_by,"
        " updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?)",
        (db.SubjectType.WIKI, wiki_id, now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid


def test_orphaned_export_jobs_are_reported_not_pruned(store, path, capsys):
    """A hard-deleted subject leaves an unjoinable job. Report-only by
    default: the doctor suggests, never prescribes. (A soft-deleted wiki is
    not an orphan — the row still exists, and the worker fails that job
    honestly with 'no live wiki'.)"""
    ghost = _make_wiki(store, "ghost-wiki")
    job_id = _queue_export(store, ghost)
    store.execute("DELETE FROM wiki WHERE id = ?", (ghost,))
    store.commit()
    _embed_everything(store)  # jobs are the only complaint

    assert doctor.main([]) == 1
    out = capsys.readouterr().out
    assert "orphaned export jobs:     1" in out
    assert "--prune-orphans" in out
    # Still there: diagnosis only.
    assert store.execute(
        "SELECT deleted_at FROM export_job WHERE id = ?", (job_id,)
    ).fetchone()["deleted_at"] is None


def test_prune_orphans_soft_deletes_only_orphans(store, path, capsys):
    """One orphan, one live job: pruning must clear the first and leave the
    second — a careless query would take both."""
    ghost = _make_wiki(store, "ghost-wiki")
    orphan = _queue_export(store, ghost)
    store.execute("DELETE FROM wiki WHERE id = ?", (ghost,))
    live = _queue_export(store, store.execute("SELECT id FROM wiki LIMIT 1").fetchone()["id"])
    store.commit()
    _embed_everything(store)

    assert doctor.main(["--prune-orphans"]) == 0  # prune lands; store is then healthy
    out = capsys.readouterr().out
    assert "cleared 1 export job(s)" in out
    pruned = store.execute(
        "SELECT deleted_at, deleted_by FROM export_job WHERE id = ?", (orphan,)
    ).fetchone()
    assert pruned["deleted_at"] is not None and pruned["deleted_by"] == db.WORKER
    kept = store.execute(
        "SELECT deleted_at FROM export_job WHERE id = ?", (live,)
    ).fetchone()
    assert kept["deleted_at"] is None
    assert doctor.export_job_health(store) == {"orphans": [], "unknown": []}


def test_unknown_subject_type_is_reported_and_never_pruned(store, path, capsys):
    """No CHECK means a stray type can exist (a future code path, a manual
    write). It cannot be joined, so the doctor names it and leaves it —
    only a code change can classify it."""
    now = db.utcnow()
    job_id = store.execute(
        "INSERT INTO export_job (subject_type, subject_id, created_at, created_by,"
        " updated_at, updated_by) VALUES ('document', 1, ?, ?, ?, ?)",
        (now, db.AUTHORED_BY, now, db.AUTHORED_BY),
    ).lastrowid
    store.commit()
    _embed_everything(store)

    assert doctor.main(["--prune-orphans"]) == 1  # prune touches orphans only
    out = capsys.readouterr().out
    assert "unknown subject types:    1" in out
    assert "outside the code registry" in out
    assert store.execute(
        "SELECT deleted_at FROM export_job WHERE id = ?", (job_id,)
    ).fetchone()["deleted_at"] is None
