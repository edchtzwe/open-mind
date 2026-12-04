"""Deferred embedding: the write path never talks to a model.

Sections land in SQLite with NULL vectors inside the write transaction; the
enqueue happens *after* COMMIT, on purpose — the document is durable before
any partner integration runs, so a slow or dead OpenRouter can never hold up
or roll back a write. The crash in the gap between COMMIT and enqueue is the
one hole, and it is covered: those sections still have NULL vectors, which is
exactly what `embedding_health()` counts as pending and what `doctor
--reconcile` re-enqueues.

The Huey instance is module-level state, like `config.py`'s mtime memo and
`tools/__init__`'s MCPServer: the task registry must exist before anything
can enqueue, and a consumer process needs one stable task object to run.
Tests swap `embed_sections`, not the queue.

Consumer: `python -m openmind.worker` — embed batches and queued export jobs.
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from huey import SqliteHuey

from openmind import db, telemetry
from openmind.db import JOB_DONE, JOB_FAILED, JOB_RUNNING
from openmind.config import get
from openmind.embedding import configured_embedder, vector_to_blob

QUEUE_NAME = "openmind-embed"
DEFAULT_QUEUE_PATH = "huey.sqlite3"
DEFAULT_MAX_RETRIES = 5
DEFAULT_RETRY_DELAY_SECONDS = 15
DEFAULT_EXPORT_ROOT = "exports"
# One task per write; inside it, embed in batches so a document of ten
# sections costs one network round trip, not ten.
BATCH = 64


def section_text(heading: str, body: str) -> str:
    """The exact text a vector is computed over — written back into
    `embedding_text` so an audit can re-run the same string and prove what
    the vector was made from."""
    return f"{heading}\n{body}" if heading else body


huey = SqliteHuey(
    QUEUE_NAME,
    filename=str(get("worker", "queue_path") or DEFAULT_QUEUE_PATH),
    results=False,  # no task ever returns a value anyone reads
)


def _retries() -> int:
    return max(0, int(get("worker", "max_retries") or DEFAULT_MAX_RETRIES))


def _retry_delay() -> int:
    return max(1, int(get("worker", "retry_delay_seconds") or DEFAULT_RETRY_DELAY_SECONDS))


# The queue key is `"<class __module__>.<class __name__>"`, and both halves are
# pinned below. They have to be: `python -m openmind.worker` loads this file as
# `__main__`, so an unpinned task keyed itself `__main__.embed_sections` while
# the server enqueued `openmind.worker.embed_sections` — every queued task died
# in deserialisation with `not found in TaskRegistry` and nothing embedded.
TASK_MODULE = "openmind.worker"
TASK_NAME = "embed_sections"
EXPORT_TASK_NAME = "export_wiki_job"


@huey.task(name=TASK_NAME, __module__=TASK_MODULE, retries=_retries(), retry_delay=_retry_delay())
def embed_sections(section_ids: list[int]) -> None:
    """Backfill vectors for the given sections. Returns None: Huey stores no
    result row, so the queue table holds pending tasks only.

    Each row is re-read at run time — a section deleted or already embedded
    since enqueue is skipped, never re-written. The `embedding IS NULL`
    predicate is the contract: a stale vector (model drift) is deliberately
    left alone; drift is the operator's to fix by reembedding, not something
    this worker loops over.
    """
    if not section_ids:
        return
    embedder = configured_embedder()
    # One local snapshot BEFORE any network call: each row is written back
    # only if it is still pending and its content is unchanged (the
    # `body IS :body` guard), so an edit racing between embed and write can
    # never have fresh content stamped with a vector of the stale text —
    # the fresh row just stays pending and gets enqueued again.
    with db.connection() as conn:
        # json_each, not a string-built placeholder list: the id set is
        # parameterised like every other query (RULES.md A03), however
        # untrusted the count ever is.
        rows = conn.execute(
            """
            SELECT id, document_id, position, heading, body
            FROM document_content_section
            WHERE id IN (SELECT value FROM json_each(:ids))
              AND embedding IS NULL AND deleted_at IS NULL
            """,
            {"ids": json.dumps(section_ids)},
        ).fetchall()
    if not rows:
        return
    snapshot = {row["id"]: (row["heading"], row["body"]) for row in rows}

    # The embed call happens OUTSIDE every transaction and outside the
    # connection above: a slow or dead provider must never hold SQLite's
    # writer lock, and a failure here leaves nothing half-written — the task
    # retries (or the reconciler re-enqueues) with the rows still pending.
    for start in range(0, len(rows), BATCH):
        batch = rows[start : start + BATCH]
        texts = [section_text(row["heading"], row["body"]) for row in batch]
        vectors = embedder.embed(texts)
        if len(vectors) != len(batch):
            # Fewer vectors than texts would silently pair the wrong vector
            # with a row via zip. Refuse the batch; rows stay pending.
            raise RuntimeError(
                f"embedder returned {len(vectors)} vector(s) for "
                f"{len(batch)} text(s) — refusing the batch, rows stay pending"
            )
        with db.connection() as conn:
            _store(conn, embedder.model_name, batch, texts, vectors, snapshot)


def _store(
    conn: Any,
    model_name: str,
    rows: list[Any],
    texts: list[str],
    vectors: list[list[float]],
    snapshot: dict[int, tuple[str, str]],
) -> None:
    """Write the vectors. One transaction for the batch; a row is won only
    if it is still pending, still live, and byte-identical to the snapshot
    the vector was computed from — otherwise it stays NULL for a fresh job.

    `updated_at`/`updated_by` move with the vector on purpose — the doc-edit
    timestamp doubles as the embed audit trail: a fault window in the logs
    maps straight onto rows whose updated_at falls in it, tagged with the
    worker as author, so you comb logs by time and get the touched rows back.
    """
    now = db.utcnow()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for row, text, vector in zip(rows, texts, vectors):
            snapshot_heading, snapshot_body = snapshot[row["id"]]
            conn.execute(
                """
                UPDATE document_content_section
                SET embedding = :embedding, embedding_model = :model,
                    embedding_text = :text, updated_at = :now, updated_by = :by
                WHERE id = :id AND embedding IS NULL AND deleted_at IS NULL
                  AND heading IS :snap_heading AND body IS :snap_body
                """,
                {
                    "embedding": vector_to_blob(vector),
                    "model": model_name,
                    "text": text,
                    "now": now,
                    "by": db.WORKER,
                    "id": row["id"],
                    "snap_heading": snapshot_heading,
                    "snap_body": snapshot_body,
                },
            )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    telemetry.log_event(
        "embed.backfill",
        source="worker",
        model=model_name,
        sections=len(rows),
        document_ids=sorted({row["document_id"] for row in rows}),
        section_ids=[row["id"] for row in rows],
    )


def enqueue(section_ids: list[int]) -> bool:
    """Queue one backfill task. Called after COMMIT, never inside the write
    transaction: the document is already durable, so an enqueue failure must
    not undo it. Returns False when the queue refuses — the sections keep
    their NULL vectors and `doctor --reconcile` picks them up.

    Enqueueing ids that were never written (or already embedded) is harmless:
    the task's WHERE filters them out.
    """
    if not section_ids:
        return False
    try:
        embed_sections(section_ids)
    except Exception as exc:  # noqa: BLE001 — logged, then downgraded
        telemetry.log_event(
            "embed.enqueue_failed",
            level=logging.WARNING,
            error_type=type(exc).__name__,
            error_message=str(exc),
            section_ids=section_ids,
        )
        return False
    return True


def pending_section_ids(conn: Any, limit: int = 1000) -> list[int]:
    """The reconciler's query: live sections with no vector, oldest first.

    Backed by the partial index on (document_id) WHERE embedding IS NULL —
    the same count `embedding_health()` reports, so what doctor counts is
    exactly what reconcile enqueues.
    """
    rows = conn.execute(
        """
        SELECT id FROM document_content_section
        WHERE embedding IS NULL AND deleted_at IS NULL
        ORDER BY id
        LIMIT :limit
        """,
        {"limit": limit},
    ).fetchall()
    return [row["id"] for row in rows]


# --- queued wiki exports ---------------------------------------------------
# The export_job row is the truth; Huey carries only the job id. The queue
# cannot say "queued" between put and dequeue — that window, and every state
# a status caller needs, lives in the row instead.


def _export_root() -> Path:
    """Where finished export folders land, relative to the process's CWD."""
    return Path(str(get("export", "root") or DEFAULT_EXPORT_ROOT))


def _load_job(job_id: int) -> sqlite3.Row | None:
    """The job with its wiki name, or None when there is nothing to run:
    a soft-deleted row, a job whose subject is not a wiki, or a job whose
    wiki is gone from the join (an orphan — doctor's to find)."""
    with db.connection() as conn:
        return conn.execute(
            """
            SELECT j.id, j.status, w.name AS wiki_name
            FROM export_job j
            JOIN wiki w ON w.id = j.subject_id
                         AND j.subject_type = :subject_type
            WHERE j.id = :id AND j.deleted_at IS NULL
            """,
            {"id": job_id, "subject_type": db.SubjectType.WIKI},
        ).fetchone()


def _mark_job_running(job_id: int) -> None:
    """queued/failed -> running. Refuses a row that is gone rather than
    reporting a flip that never happened: rowcount 0 is a lie detector."""
    with db.connection() as conn:
        cursor = conn.execute(
            """
            UPDATE export_job SET status = :status, updated_at = :now, updated_by = :by
            WHERE id = :id AND deleted_at IS NULL
            """,
            {"status": JOB_RUNNING, "now": db.utcnow(), "by": db.WORKER, "id": job_id},
        )
        if cursor.rowcount == 0:
            raise ValueError(f"export job {job_id} no longer exists — not marking it running")
        conn.commit()


def _finish_job(
    job_id: int,
    status: str,
    *,
    path: str | None = None,
    files_json: str | None = None,
    error: str | None = None,
) -> None:
    """queued/running -> done|failed, the one place path/files/error are
    written. `done` carries the folder and its file list and clears any
    error; `failed` carries the message and leaves the (still NULL) folder
    alone. A retry that fails again overwrites `error`, so it always holds
    the last attempt's message. Also used by the enqueue path, where the
    row is still `queued` when the queue refuses the job."""
    with db.connection() as conn:
        cursor = conn.execute(
            """
            UPDATE export_job
            SET status = :status, path = :path, files_json = :files_json,
                error = :error, updated_at = :now, updated_by = :by
            WHERE id = :id AND deleted_at IS NULL
            """,
            {
                "status": status,
                "path": path,
                "files_json": files_json,
                "error": error,
                "now": db.utcnow(),
                "by": db.WORKER,
                "id": job_id,
            },
        )
        if cursor.rowcount == 0:
            raise ValueError(f"export job {job_id} no longer exists — not marking it {status}")
        conn.commit()


def _discard_tmp(tmp: Path, job_id: int) -> None:
    """Remove a failed attempt's temp folder. Cleanup never raises: it must
    not replace the exception that actually failed the job; a cleanup that
    itself fails is logged (RULES.md: no swallowed errors)."""
    try:
        if tmp.exists():
            shutil.rmtree(tmp)
    except OSError as exc:
        telemetry.log_event(
            "export_job.cleanup_failed",
            level=logging.WARNING,
            job_id=job_id,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )


@huey.task(name=EXPORT_TASK_NAME, __module__=TASK_MODULE, retries=_retries(), retry_delay=_retry_delay())
def export_wiki_job(job_id: int) -> None:
    """Run one queued wiki export to completion, or fail it honestly.

    Every attempt re-reads the row: `done` returns untouched (a duplicate
    delivery is harmless), an absent job is logged and dropped, anything
    else moves to `running` first — so a crash mid-flight shows as `running`
    until the next attempt re-enters here, never as silent success.

    Pages render into `<root>/.tmp-<job_id>` and are renamed to
    `<root>/job-<job_id>` only after every file is written: the final path
    exists if and only if the export succeeded, and a retried job replaces
    its own folder wholesale rather than stacking files into it. A failed
    attempt records `failed` + the error on the row, discards its temp
    folder, then re-raises so Huey can decide whether to try again.
    """
    job = _load_job(job_id)
    if job is None:
        telemetry.log_event("export_job.absent", job_id=job_id)
        return
    if job["status"] == JOB_DONE:
        return
    _mark_job_running(job_id)

    root = _export_root()
    tmp = root / f".tmp-{job_id}"
    final = root / f"job-{job_id}"
    try:
        root.mkdir(parents=True, exist_ok=True)
        if tmp.exists():
            # Left by an attempt that died mid-write. Same job, same folder:
            # ours to clear, never to merge from.
            shutil.rmtree(tmp)
        tmp.mkdir(parents=True)
        # Lazy: the MCP surface is not this process's business until a job runs.
        from openmind.tools.export import render_wiki_pages

        with db.connection() as conn:
            pages = render_wiki_pages(conn, job["wiki_name"])
        for page in pages:
            target = tmp / page["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(page["content"], encoding="utf-8")
        if final.exists():
            # A prior attempt renamed then died before the flip: the folder is
            # this job's own, so it is replaced wholesale — never merged into.
            shutil.rmtree(final)
        tmp.rename(final)
        files = [page["path"] for page in pages]
        _finish_job(job_id, JOB_DONE, path=str(final), files_json=json.dumps(files))
        telemetry.log_event(
            "export_job.done", job_id=job_id, wiki=job["wiki_name"], files=len(files)
        )
    except BaseException as exc:
        telemetry.log_event(
            "export_job.failed",
            level=logging.WARNING,
            job_id=job_id,
            wiki=job["wiki_name"],
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        try:
            _finish_job(job_id, JOB_FAILED, error=f"{type(exc).__name__}: {exc}")
        except Exception as flip_exc:  # the real failure outranks the status write
            telemetry.log_event(
                "export_job.status_write_failed",
                level=logging.WARNING,
                job_id=job_id,
                error_type=type(flip_exc).__name__,
                error_message=str(flip_exc),
            )
        _discard_tmp(tmp, job_id)
        raise


def enqueue_export(job_id: int) -> bool:
    """Queue one export job. Called after the row is committed, never inside
    its transaction — a refused queue must not undo the row: it records
    `failed` with the reason and returns False, a truth the status tool can
    report instead of a job stuck at `queued` forever."""
    try:
        export_wiki_job(job_id)
    except Exception as exc:  # noqa: BLE001 — recorded on the row, then downgraded
        telemetry.log_event(
            "export.enqueue_failed",
            level=logging.WARNING,
            job_id=job_id,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        try:
            _finish_job(
                job_id,
                JOB_FAILED,
                error=f"the queue refused the job: {type(exc).__name__}: {exc}",
            )
        except Exception as flip_exc:  # the refusal itself is already logged above
            telemetry.log_event(
                "export_job.status_write_failed",
                level=logging.WARNING,
                job_id=job_id,
                error_type=type(flip_exc).__name__,
                error_message=str(flip_exc),
            )
        return False
    return True


def main() -> None:
    """Run the consumer. Blocking forever: embed batches and export jobs,
    one task per dequeue."""
    telemetry.configure()
    telemetry.log_event(
        "worker.starting",
        queue=huey.name,
        queue_path=str(get("worker", "queue_path") or DEFAULT_QUEUE_PATH),
    )
    huey.create_consumer().run()


if __name__ == "__main__":
    main()
