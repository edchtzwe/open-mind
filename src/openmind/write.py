"""The write path: one transaction per attempt, retried only when transient.

`write_document` is not five writes that happen to run together. It is one
request validated at the boundary, then committed as a single transaction:
the document, its sections, its progress record, the root log entry and the
cross-reference edges all land or none of them do. A rolled-back write leaves
no trace in the store by design, which is why failures go to telemetry
(stderr/JSON) instead of the log document.

`delete_wiki`, `delete_document` and `delete_section` follow the same rule:
one request, one transaction, one root log entry. Deletion is soft — the
rows are stamped, not dropped — so reads (which filter `deleted_at`) hide
them immediately while the data stays recoverable and the section position
slot stays free.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import unicodedata
import uuid
from typing import Any

from openmind import db, telemetry
from openmind.config import get

# SQLite errors that a second attempt can survive. Anything else is
# deterministic and fails on the first attempt: retrying cannot help and
# costs the caller the backoff for nothing.
_TRANSIENT_MESSAGES = (
    "database is locked",
    "database table is locked",
    "disk i/o error",
    "disk full",
    "unable to open database file",
)

_SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

_CREATE_DOCUMENT = """
    INSERT INTO document (wiki_id, type_id, title, created_at, created_by, updated_at, updated_by)
    VALUES (
        :wiki_id,
        (SELECT id FROM document_type WHERE name = 'document'),
        :title, :now, :by, :now, :by
    )
"""

_INSERT_PROGRESS = """
    INSERT INTO document (wiki_id, type_id, title, created_at, created_by, updated_at, updated_by)
    VALUES (
        :wiki_id,
        (SELECT id FROM document_type WHERE name = 'progress'),
        :title, :now, :by, :now, :by
    )
"""

_INSERT_SECTION = """
    INSERT INTO document_content_section
        (document_id, position, heading, body, created_at, created_by, updated_at, updated_by)
    VALUES (:document_id, :position, :heading, :body, :now, :by, :now, :by)
"""

_INSERT_EDGE = """
    INSERT OR IGNORE INTO document_cross_references
        (source_document_id, target_document_id, created_at, created_by)
    VALUES (:source, :target, :now, :by)
"""


class WriteRejected(Exception):
    """Deterministic failure — the same request cannot succeed on a retry."""

    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


class WriteFailed(Exception):
    """Retries exhausted. Carries every attempt's error so the model can act."""

    def __init__(self, attempts: int, errors: list[str]) -> None:
        self.attempts = attempts
        self.errors = errors
        super().__init__(f"write failed after {attempts} attempt(s): " + "; ".join(errors))


# --- wiki creation --------------------------------------------------------


def validate_wiki_name(value: Any, field: str = "name") -> str:
    """Normalise the name; casing is preserved exactly as given.

    NFKC + trim fix the invisible variants (combining marks, stray spaces);
    control characters are rejected outright. Matching elsewhere is
    `COLLATE NOCASE`, so `Open-Mind` and `open-mind` cannot coexist.
    """
    name = unicodedata.normalize("NFKC", _text(value, field))
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise WriteRejected(field, "must not contain control characters")
    return name


def _wiki_name_clash(conn: sqlite3.Connection, name: str) -> sqlite3.Row | None:
    """The row holding a wiki name, live or deleted. `wiki.name` is UNIQUE held
    by deleted rows too: a deleted wiki keeps its slot until it is restored."""
    return conn.execute(
        "SELECT id, deleted_at FROM wiki WHERE name = :name COLLATE NOCASE LIMIT 1",
        {"name": name},
    ).fetchone()


def _wiki_clash_reason(row: sqlite3.Row, name: str) -> str:
    if row["deleted_at"] is not None:
        return f"a deleted wiki named {name!r} still holds that name; restore it first"
    return f"a live wiki named {name!r} already exists"


_SLUG_UNSAFE = re.compile(r"[^a-z0-9]+")


def _wiki_slug(name: str) -> str:
    """A progress slug for a wiki's founding record: the name lowercased, with
    runs of anything else collapsed to '-'.

    The wiki name keeps its casing and spelling — that is its identity. This is
    only the title fragment of the progress document, which follows the same
    slug rules every other progress record does.
    """
    return _SLUG_UNSAFE.sub("-", name.lower()).strip("-") or "wiki"


def _commit_wiki(name: str) -> dict[str, Any]:
    """One attempt: one wiki, its founding progress record, one root log entry
    and the edge that ties the entry to that record. Caller owns retries.

    The progress record is not decoration. `log_recall` pairs a log entry with
    the progress document it wrote by timestamp, which is only sound when every
    entry owns exactly one edge — a wiki creation without a record made the
    pairing a guess, and two writes in the same second swapped their records.
    """
    conn = db.connect()
    conn.isolation_level = None  # explicit BEGIN IMMEDIATE, explicit COMMIT
    try:
        db.bootstrap(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = db.utcnow()
        clash = _wiki_name_clash(conn, name)
        if clash is not None:
            raise WriteRejected("name", _wiki_clash_reason(clash, name))
        wiki_id = _insert_wiki_row(conn, name, now)
        progress_id, progress_title, progress_sections = _insert_progress(
            conn,
            wiki_id,
            {
                "progress_slug": _wiki_slug(name),
                "progress_sections": [
                    {
                        "position": 1,
                        "heading": "What changed",
                        "body": f"Created the wiki {name!r}.",
                    }
                ],
            },
            now,
        )
        log_id = _root_log(conn, now)
        log_position, log_section_id = _append_log(conn, log_id, f"Created wiki {name!r}.", now)
        _link(conn, log_id, progress_id, now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    # Post-commit: the wiki is durable; embedding it is the worker's job.
    from openmind import worker

    worker.enqueue([log_section_id, *progress_sections])

    return {
        "wiki": name,
        "wiki_id": wiki_id,
        "progress_document_id": progress_id,
        "progress_title": progress_title,
        "log_document_id": log_id,
        "log_position": log_position,
    }


async def create_wiki(request: Any, *, write_id: str | None = None) -> dict[str, Any]:
    """Validate once, then commit one wiki plus its root log entry, retried
    only when transient. Raises on failure."""
    name = validate_wiki_name(request)
    write_id = write_id or uuid.uuid4().hex[:12]
    attempts = _attempts()
    errors: list[str] = []

    for attempt in range(1, attempts + 1):
        try:
            result = _commit_wiki(name)
            result["write_id"] = write_id
            result["attempts"] = attempt
            telemetry.log_event(
                "create_wiki.committed",
                write_id=write_id,
                tool="create_wiki",
                wiki=name,
                attempt=attempt,
            )
            return result
        except WriteRejected:
            raise
        except Exception as exc:  # noqa: BLE001 — classified below
            errors.append(f"attempt {attempt}: {type(exc).__name__}: {exc}")
            transient = _is_transient(exc)
            telemetry.log_event(
                "create_wiki.retry" if transient and attempt < attempts else "create_wiki.failed",
                level=logging.WARNING,
                write_id=write_id,
                tool="create_wiki",
                wiki=name,
                attempt=attempt,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            if not transient or attempt == attempts:
                raise WriteFailed(attempt, errors) from exc
            await asyncio.sleep(_backoff())
    raise WriteFailed(attempts, errors)  # unreachable; keeps the type honest


# --- deletions --------------------------------------------------------------
#
# Soft delete, one transaction each: stamp `deleted_at`/`deleted_by` on the
# target and cascade to whatever is live beneath it, then append one root-log
# entry naming what went. Reads filter on `deleted_at`, so a stamped row is
# gone from every listing, search and reference — the row itself survives so
# nothing is unrecoverable and the position slot stays free to restore into.
# Cross-reference edges are append-only and never deleted: liveness derives from
# the stamped endpoints, so a restored row gets its edges back untouched.

_DELETE_WIKI = """
    UPDATE wiki
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE id = :id AND deleted_at IS NULL
"""

_DELETE_WIKI_DOCUMENTS = """
    UPDATE document
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE wiki_id = :id AND deleted_at IS NULL
"""

_DELETE_SECTIONS_BY_DOCUMENT = """
    UPDATE document_content_section
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE document_id IN (SELECT id FROM document WHERE wiki_id = :id)
       AND deleted_at IS NULL
"""

_DELETE_DOCUMENT = """
    UPDATE document
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE id = :id AND deleted_at IS NULL
"""

_DELETE_SECTIONS_OF_DOCUMENT = """
    UPDATE document_content_section
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE document_id = :id AND deleted_at IS NULL
"""

_DELETE_SECTION = """
    UPDATE document_content_section
       SET deleted_at = :now, deleted_by = :by, updated_at = :now, updated_by = :by
     WHERE id = :id AND deleted_at IS NULL
"""


class DeleteRejected(Exception):
    """Deterministic refusal — the same request cannot succeed on a retry."""

    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"{field}: {reason}")


def _target_int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise DeleteRejected(field, "must be a positive integer")
    return value


def _count(conn: sqlite3.Connection, sql: str, params: dict[str, Any]) -> int:
    return conn.execute(sql, params).fetchone()["n"]


async def delete_wiki(request: Any, *, write_id: str | None = None) -> dict[str, Any]:
    """Validate once, then commit one wiki deletion, retried only when
    transient. Raises on failure.

    `request` is a name string or {"id": int}. A name resolves
    case-insensitively; a wiki id resolves directly. The transaction stamps
    the wiki, every live document under it and every live section of those
    documents, hard-deletes their cross-reference edges, and appends one root
    log entry. Progress and log documents under the wiki go with it — only
    the root log itself is untouchable. Nothing is embedded again.
    """
    return await _delete_request(request, "delete_wiki", _commit_delete_wiki)


async def delete_document(request: Any, *, write_id: str | None = None) -> dict[str, Any]:
    """Validate once, then commit one document deletion, retried only when
    transient. Raises on failure.

    `request` is a positive integer document id. The transaction stamps the
    document and every live section under it, hard-deletes its cross-reference
    edges, and appends one root log entry. Progress and log documents are
    refused: progress is insert-only, the root log is system-only, and a root
    document is no one's to delete. The id must be live — a hidden document
    is already deleted.
    """
    return await _delete_request(request, "delete_document", _commit_delete_document)


async def delete_section(request: Any, *, write_id: str | None = None) -> dict[str, Any]:
    """Validate once, then commit one section deletion, retried only when
    transient. Raises on failure.

    `request` is a positive integer section id. The transaction stamps only
    that section — its position is kept as a free slot, so survivors are not
    renumbered, the section can be restored into place, and a new section can
    claim the same position — and appends one root log entry. Sections have
    no references of their own; nothing else is touched. Sections on the root
    log are untouchable: the log is system-only.
    """
    return await _delete_request(request, "delete_section", _commit_delete_section)


async def _delete_request(
    request: Any, tool: str, commit_fn: Any
) -> dict[str, Any]:
    write_id = uuid.uuid4().hex[:12]
    attempts = _attempts()
    errors: list[str] = []

    for attempt in range(1, attempts + 1):
        try:
            result = commit_fn(request)
            log_section_id = result.pop("_log_section_id")
            # The log entry this deletion appended is new section text with no
            # vector yet — enqueue it the way every write enqueues its sections,
            # after COMMIT, never inside the transaction.
            from openmind import worker

            worker.enqueue([log_section_id])
            telemetry.log_event(
                f"{tool}.committed",
                write_id=write_id,
                tool=tool,
                attempt=attempt,
                **result,
            )
            result["write_id"] = write_id
            result["attempts"] = attempt
            return result
        except DeleteRejected:
            raise
        except Exception as exc:  # noqa: BLE001 — classified below
            errors.append(f"attempt {attempt}: {type(exc).__name__}: {exc}")
            transient = _is_transient(exc)
            telemetry.log_event(
                f"{tool}.retry" if transient and attempt < attempts else f"{tool}.failed",
                level=logging.WARNING,
                write_id=write_id,
                tool=tool,
                attempt=attempt,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            if not transient or attempt == attempts:
                raise WriteFailed(attempt, errors) from exc
            await asyncio.sleep(_backoff())
    raise WriteFailed(attempts, errors)  # unreachable; keeps the type honest


def _resolve_delete_wiki(conn: sqlite3.Connection, request: Any) -> tuple[int, str]:
    if isinstance(request, str):
        try:
            name = validate_wiki_name(request)
        except WriteRejected as exc:  # same refusal, this path's vocabulary
            raise DeleteRejected(exc.field, exc.reason) from exc
        row = conn.execute(
            "SELECT id, name FROM wiki WHERE name = :name COLLATE NOCASE"
            " AND deleted_at IS NULL",
            {"name": name},
        ).fetchone()
        if row is None:
            raise DeleteRejected("wiki", f"no live wiki named {request!r}")
        return row["id"], row["name"]
    wiki_id = _target_int(request, "wiki.id")
    row = conn.execute(
        "SELECT id, name FROM wiki WHERE id = :id AND deleted_at IS NULL",
        {"id": wiki_id},
    ).fetchone()
    if row is None:
        raise DeleteRejected("wiki.id", f"no live wiki with id {wiki_id}")
    return row["id"], row["name"]


def _commit_delete_wiki(request: Any) -> dict[str, Any]:
    conn = db.connect()
    conn.isolation_level = None  # explicit BEGIN IMMEDIATE, explicit COMMIT
    try:
        db.bootstrap(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = db.utcnow()
        wiki_id, wiki_name = _resolve_delete_wiki(conn, request)
        cursor = conn.execute(_DELETE_WIKI, {"id": wiki_id, "now": now, "by": db.AUTHORED_BY})
        if cursor.rowcount != 1:
            raise DeleteRejected("wiki.id", "that wiki is already deleted")
        documents = conn.execute(
            _DELETE_WIKI_DOCUMENTS, {"id": wiki_id, "now": now, "by": db.AUTHORED_BY}
        ).rowcount
        sections = conn.execute(
            _DELETE_SECTIONS_BY_DOCUMENT, {"id": wiki_id, "now": now, "by": db.AUTHORED_BY}
        ).rowcount
        log_id = _root_log(conn, now)
        log_position, log_section_id = _append_log(
            conn, log_id, f"Deleted wiki {wiki_name!r} with {documents} document(s).", now
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {
        "wiki_id": wiki_id,
        "wiki": wiki_name,
        "documents_deleted": documents,
        "sections_deleted": sections,
        "log_document_id": log_id,
        "log_position": log_position,
        "_log_section_id": log_section_id,
    }


def _commit_delete_document(request: Any) -> dict[str, Any]:
    document_id = _target_int(request, "document_id")
    conn = db.connect()
    conn.isolation_level = None
    try:
        db.bootstrap(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = db.utcnow()
        row = conn.execute(
            """
            SELECT d.id, d.title, dt.name AS type_name
            FROM document d JOIN document_type dt ON dt.id = d.type_id
            WHERE d.id = :id AND d.deleted_at IS NULL
            """,
            {"id": document_id},
        ).fetchone()
        if row is None:
            raise DeleteRejected(
                "document_id", f"no live document with id {document_id}"
            )
        if row["type_name"] == "log":
            raise DeleteRejected(
                "document_id", "log documents are system-only; no tool can delete one"
            )
        if row["type_name"] == "progress":
            raise DeleteRejected(
                "document_id", "progress documents are insert-only; they cannot be deleted"
            )
        cursor = conn.execute(
            _DELETE_DOCUMENT, {"id": document_id, "now": now, "by": db.AUTHORED_BY}
        )
        if cursor.rowcount != 1:
            raise DeleteRejected("document_id", "that document is already deleted")
        sections = conn.execute(
            _DELETE_SECTIONS_OF_DOCUMENT,
            {"id": document_id, "now": now, "by": db.AUTHORED_BY},
        ).rowcount
        log_id = _root_log(conn, now)
        log_position, log_section_id = _append_log(
            conn, log_id, f"Deleted document {row['title']!r} with {sections} section(s).", now
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {
        "document_id": document_id,
        "title": row["title"],
        "sections_deleted": sections,
        "log_document_id": log_id,
        "log_position": log_position,
        "_log_section_id": log_section_id,
    }


def _commit_delete_section(request: Any) -> dict[str, Any]:
    section_id = _target_int(request, "section_id")
    conn = db.connect()
    conn.isolation_level = None
    try:
        db.bootstrap(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = db.utcnow()
        row = conn.execute(
            """
            SELECT s.id, s.position, s.heading, s.document_id, d.title,
                   d.wiki_id, dt.name AS type_name
            FROM document_content_section s
            JOIN document d ON d.id = s.document_id
            JOIN document_type dt ON dt.id = d.type_id
            WHERE s.id = :id AND s.deleted_at IS NULL
            """,
            {"id": section_id},
        ).fetchone()
        if row is None:
            raise DeleteRejected("section_id", f"no live section with id {section_id}")
        if row["type_name"] == "log":
            raise DeleteRejected(
                "section_id", "log documents are system-only; their sections cannot be deleted"
            )
        cursor = conn.execute(
            _DELETE_SECTION, {"id": section_id, "now": now, "by": db.AUTHORED_BY}
        )
        if cursor.rowcount != 1:
            raise DeleteRejected("section_id", "that section is already deleted")
        log_id = _root_log(conn, now)
        log_position, log_section_id = _append_log(
            conn, log_id, f"Deleted section {row['position']} of {row['title']!r}.", now
        )
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    return {
        "section_id": section_id,
        "document_id": row["document_id"],
        "title": row["title"],
        "position": row["position"],
        "heading": row["heading"],
        "wiki_id": row["wiki_id"],
        "log_document_id": log_id,
        "log_position": log_position,
        "_log_section_id": log_section_id,
    }


# --- boundary validation ---------------------------------------------------


def _text(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise WriteRejected(field, "must be a string")
    text = value.strip()
    if not text and not allow_empty:
        raise WriteRejected(field, "must not be empty")
    return text


def _sections(value: Any, field: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise WriteRejected(field, "must be a non-empty array")
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for index, raw in enumerate(value):
        where = f"{field}[{index}]"
        if not isinstance(raw, dict):
            raise WriteRejected(where, "must be an object")
        position = raw.get("position")
        if not isinstance(position, int) or isinstance(position, bool) or position < 1:
            raise WriteRejected(f"{where}.position", "must be an integer >= 1")
        if position in seen:
            raise WriteRejected(f"{where}.position", f"duplicate position {position}")
        seen.add(position)
        out.append(
            {
                "position": position,
                "heading": _text(raw.get("heading"), f"{where}.heading", allow_empty=True),
                "body": _text(raw.get("body"), f"{where}.body"),
            }
        )
    return sorted(out, key=lambda section: section["position"])


def _references(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise WriteRejected("references", "must be an array of {wiki, title} objects")
    out: list[dict[str, str]] = []
    for index, raw in enumerate(value):
        where = f"references[{index}]"
        if not isinstance(raw, dict):
            raise WriteRejected(where, "must be an object")
        out.append(
            {
                "wiki": _text(raw.get("wiki"), f"{where}.wiki"),
                "title": _text(raw.get("title"), f"{where}.title"),
            }
        )
    return out


def _wiki_spec(value: Any) -> dict[str, Any]:
    """A wiki is a name string, or {"id", "title"}.

    A string resolves by name (case-insensitive, must exist). In the object
    form, `id: null` plus a title means "create this wiki inside the same
    transaction"; a supplied id must resolve to a live wiki or the write dies.
    """
    if isinstance(value, str):
        return {"id": None, "title": validate_wiki_name(value, "wiki"), "create": False}
    if not isinstance(value, dict):
        raise WriteRejected("wiki", "must be a name string or an {id, title} object")
    wiki_id = value.get("id")
    if wiki_id is not None and (
        not isinstance(wiki_id, int) or isinstance(wiki_id, bool) or wiki_id < 1
    ):
        raise WriteRejected("wiki.id", "must be null or a positive integer")
    title = value.get("title")
    if title is not None:
        title = validate_wiki_name(title, "wiki.title")
    if wiki_id is None and title is None:
        raise WriteRejected("wiki", "give wiki.id for an existing wiki, or wiki.title to create one")
    if wiki_id is not None and title is None:
        raise WriteRejected("wiki.title", "a wiki id must come with the title it was created with")
    return {"id": wiki_id, "title": title, "create": wiki_id is None}


def validate(request: Any) -> dict[str, Any]:
    """Normalise the request. Every rejection names the field to fix."""
    if not isinstance(request, dict):
        raise WriteRejected("request", "must be an object")

    wiki = _wiki_spec(request.get("wiki"))
    document_id = request.get("document_id")
    title = request.get("title")
    if document_id is None and title is None:
        raise WriteRejected("title", "give a title for a new document or a document_id for an edit")
    if document_id is not None:
        if not isinstance(document_id, int) or isinstance(document_id, bool) or document_id < 1:
            raise WriteRejected("document_id", "must be a positive integer")
    if title is not None:
        title = _text(title, "title")

    mode = request.get("mode", "replace_all")
    if mode not in ("replace_all", "replace_positions"):
        raise WriteRejected("mode", "must be 'replace_all' or 'replace_positions'")

    progress = request.get("progress")
    if not isinstance(progress, dict):
        raise WriteRejected("progress", "must be an object with slug and sections")
    slug = _text(progress.get("slug"), "progress.slug")
    if not _SLUG.match(slug):
        raise WriteRejected("progress.slug", "use lowercase letters, digits, _ or -")

    return {
        "wiki": wiki,
        "document_id": document_id,
        "title": title,
        "mode": mode,
        "sections": _sections(request.get("sections"), "sections"),
        "log_entry": _text(request.get("log_entry"), "log_entry"),
        "progress_slug": slug,
        "progress_sections": _sections(progress.get("sections"), "progress.sections"),
        "references": _references(request.get("references")),
    }


# --- resolution inside the transaction -------------------------------------


def _row(conn: sqlite3.Connection, sql: str, params: dict[str, Any], field: str, reason: str):
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise WriteRejected(field, reason)
    return row


def _resolve_wiki(conn: sqlite3.Connection, name: str) -> int:
    row = _row(
        conn,
        "SELECT id FROM wiki WHERE name = :name COLLATE NOCASE AND deleted_at IS NULL",
        {"name": name},
        "wiki",
        f"no live wiki named {name!r}",
    )
    return row["id"]


def _insert_wiki_row(conn: sqlite3.Connection, name: str, now: str) -> int:
    cursor = conn.execute(
        "INSERT INTO wiki (name, created_at, created_by, updated_at, updated_by)"
        " VALUES (:name, :now, :by, :now, :by)",
        {"name": name, "now": now, "by": db.AUTHORED_BY},
    )
    return cursor.lastrowid


def _resolve_wiki_spec(conn: sqlite3.Connection, spec: dict[str, Any], now: str) -> tuple[int, bool]:
    """Return (wiki_id, created). String form resolves by name; an id must
    resolve to a live wiki whose name matches; `create: True` inserts the
    wiki inside this transaction."""
    if spec["create"]:
        clash = _wiki_name_clash(conn, spec["title"])
        if clash is not None:
            reason = _wiki_clash_reason(clash, spec["title"])
            if clash["deleted_at"] is None:
                reason += "; supply its wiki.id"
            raise WriteRejected("wiki.id", reason)
        return _insert_wiki_row(conn, spec["title"], now), True
    if spec["id"] is not None:
        row = _row(
            conn,
            "SELECT id, name FROM wiki WHERE id = :id AND deleted_at IS NULL",
            {"id": spec["id"]},
            "wiki.id",
            f"no live wiki with id {spec['id']}",
        )
        if row["name"].casefold() != spec["title"].casefold():
            raise WriteRejected(
                "wiki.title",
                f"wiki id {spec['id']} is named {row['name']!r}, not {spec['title']!r}",
            )
        return row["id"], False
    return _resolve_wiki(conn, spec["title"]), False


def _resolve_document(conn, wiki_id: int, request: dict) -> tuple[int, bool]:
    """Return (document_id, created). Edits may not target progress or log."""
    if request["document_id"] is None:
        row = conn.execute(
            "SELECT id FROM document WHERE wiki_id = :wiki AND title = :title AND deleted_at IS NULL",
            {"wiki": wiki_id, "title": request["title"]},
        ).fetchone()
        if row is None:
            # `UNIQUE (wiki_id, title)` is held by deleted rows too: refuse in a
            # sentence instead of letting the INSERT raise a raw constraint error.
            hidden = conn.execute(
                "SELECT id FROM document WHERE wiki_id = :wiki AND title = :title",
                {"wiki": wiki_id, "title": request["title"]},
            ).fetchone()
            if hidden is not None:
                raise WriteRejected(
                    "document.title",
                    f"a deleted document titled {request['title']!r} still holds that title"
                    " in this wiki; restore it first",
                )
            cursor = conn.execute(
                _CREATE_DOCUMENT,
                {
                    "wiki_id": wiki_id,
                    "title": request["title"],
                    "now": db.utcnow(),
                    "by": db.AUTHORED_BY,
                },
            )
            return cursor.lastrowid, True
        request["document_id"] = row["id"]

    row = _row(
        conn,
        """
        SELECT d.id, dt.name AS type_name, d.wiki_id
        FROM document d JOIN document_type dt ON dt.id = d.type_id
        WHERE d.id = :id AND d.deleted_at IS NULL
        """,
        {"id": request["document_id"]},
        "document_id",
        f"no live document with id {request['document_id']}",
    )
    if row["wiki_id"] != wiki_id:
        raise WriteRejected("document_id", "that document belongs to a different wiki")
    if row["type_name"] != "document":
        raise WriteRejected(
            "document_id",
            f"target is a {row['type_name']} document; progress is insert-only and log is system-only",
        )
    return row["id"], False


def _write_sections(conn, document_id: int, sections: list[dict], mode: str, now: str) -> list[int]:
    """Position-addressed replacement. Mode decides the blast radius.
    Returns the ids of the sections this write inserted — the caller enqueues
    their embedding after COMMIT, never inside the transaction."""
    if mode == "replace_all":
        conn.execute(
            "DELETE FROM document_content_section WHERE document_id = :id",
            {"id": document_id},
        )
    else:
        for section in sections:
            conn.execute(
                "DELETE FROM document_content_section WHERE document_id = :id AND position = :position",
                {"id": document_id, "position": section["position"]},
            )
    inserted: list[int] = []
    for section in sections:
        cursor = conn.execute(
            _INSERT_SECTION,
            {"document_id": document_id, **section, "now": now, "by": db.AUTHORED_BY},
        )
        inserted.append(cursor.lastrowid)
    return inserted


def _insert_progress(conn, wiki_id: int, request: dict, now: str) -> tuple[int, str, list[int]]:
    count = conn.execute(
        """
        SELECT COUNT(*) AS n FROM document
        WHERE wiki_id = :wiki
          AND type_id = (SELECT id FROM document_type WHERE name = 'progress')
        """,
        {"wiki": wiki_id},
    ).fetchone()["n"]
    title = f"{count + 1:02d}_{request['progress_slug']}"
    cursor = conn.execute(
        _INSERT_PROGRESS,
        {"wiki_id": wiki_id, "title": title, "now": now, "by": db.AUTHORED_BY},
    )
    progress_id = cursor.lastrowid
    inserted: list[int] = []
    for section in request["progress_sections"]:
        section_cursor = conn.execute(
            _INSERT_SECTION,
            {"document_id": progress_id, **section, "now": now, "by": db.AUTHORED_BY},
        )
        inserted.append(section_cursor.lastrowid)
    return progress_id, title, inserted


def _root_log(conn, now: str) -> int:
    """The single root log document. System-created; no tool can reach it."""
    row = conn.execute(
        """
        SELECT d.id FROM document d JOIN document_type dt ON dt.id = d.type_id
        WHERE d.wiki_id IS NULL AND dt.name = 'log' AND d.deleted_at IS NULL
        LIMIT 1
        """
    ).fetchone()
    if row is not None:
        return row["id"]
    cursor = conn.execute(
        """
        INSERT INTO document (wiki_id, type_id, title, created_at, created_by, updated_at, updated_by)
        VALUES (NULL, (SELECT id FROM document_type WHERE name = 'log'), 'log', :now, :by, :now, :by)
        """,
        {"now": now, "by": db.AUTHORED_BY},
    )
    return cursor.lastrowid


def _append_log(conn, log_id: int, entry: str, now: str) -> tuple[int, int]:
    """Append one root-log entry. Returns (position, section_id) — the section
    id joins the embedding queue like any other; the log is searchable text too."""
    row = conn.execute(
        "SELECT COALESCE(MAX(position), 0) AS top FROM document_content_section WHERE document_id = :id",
        {"id": log_id},
    ).fetchone()
    position = row["top"] + 1
    cursor = conn.execute(
        _INSERT_SECTION,
        {
            "document_id": log_id,
            "position": position,
            "heading": "",
            "body": entry,
            "now": now,
            "by": db.AUTHORED_BY,
        },
    )
    return position, cursor.lastrowid


def _link(conn, source: int, target: int, now: str) -> None:
    if source == target:
        return
    conn.execute(
        _INSERT_EDGE,
        {"source": source, "target": target, "now": now, "by": db.AUTHORED_BY},
    )


def _link_references(conn, document_id: int, wiki_id: int, references: list[dict], now: str) -> int:
    for ref in references:
        target_wiki = _resolve_wiki(conn, ref["wiki"])
        if target_wiki != wiki_id:
            raise WriteRejected(
                f"references[{ref['title']}]",
                f"{ref['wiki']!r} is a different wiki; a reference stays inside its own wiki",
            )
        row = _row(
            conn,
            "SELECT id FROM document WHERE wiki_id = :wiki AND title = :title AND deleted_at IS NULL",
            {"wiki": wiki_id, "title": ref["title"]},
            f"references[{ref['title']}]",
            "no live document with that title in this wiki",
        )
        if row["id"] == document_id:
            raise WriteRejected(f"references[{ref['title']}]", "a document cannot reference itself")
        _link(conn, document_id, row["id"], now)
    return len(references)


# --- the transaction -------------------------------------------------------


def commit(request: dict[str, Any]) -> dict[str, Any]:
    """One attempt. Caller owns retries.

    Embedding is deferred: the transaction writes sections with NULL vectors
    and returns their ids, and the enqueue runs after COMMIT — the document
    is durable before any model is touched. A crash between the two leaves
    pending sections, which is exactly what `doctor --reconcile` re-enqueues.
    """
    conn = db.connect()
    conn.isolation_level = None  # explicit BEGIN IMMEDIATE, explicit COMMIT
    try:
        db.bootstrap(conn)
        conn.execute("BEGIN IMMEDIATE")
        now = db.utcnow()
        wiki_id, wiki_created = _resolve_wiki_spec(conn, request["wiki"], now)
        document_id, created = _resolve_document(conn, wiki_id, request)
        section_ids = _write_sections(conn, document_id, request["sections"], request["mode"], now)
        progress_id, progress_title, progress_section_ids = _insert_progress(
            conn, wiki_id, request, now
        )
        _link(conn, progress_id, document_id, now)
        _link_references(conn, document_id, wiki_id, request["references"], now)
        log_id = _root_log(conn, now)
        log_position, log_section_id = _append_log(conn, log_id, request["log_entry"], now)
        _link(conn, log_id, progress_id, now)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()

    # Post-commit: one task for every section this write inserted. The queue
    # is on its own file, so this can never reopen the transaction above.
    from openmind import worker

    worker.enqueue(section_ids + progress_section_ids + [log_section_id])

    return {
        "wiki": request["wiki"]["title"],
        "wiki_id": wiki_id,
        "wiki_created": wiki_created,
        "document_id": document_id,
        "created": created,
        "progress_document_id": progress_id,
        "progress_title": progress_title,
        "log_document_id": log_id,
        "log_position": log_position,
    }


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, sqlite3.OperationalError):
        message = str(exc).lower()
        return any(fragment in message for fragment in _TRANSIENT_MESSAGES)
    return isinstance(exc, (TimeoutError, ConnectionError))


def _attempts() -> int:
    return max(1, int(get("write", "max_document_write_attempts") or 3))


def _backoff() -> float:
    return max(0.0, float(get("write", "retry_backoff_seconds") or 1))


async def write_document(request: Any, *, write_id: str | None = None) -> dict[str, Any]:
    """Validate once, then commit with bounded retries. Raises on failure."""
    request = validate(request)
    write_id = write_id or uuid.uuid4().hex[:12]
    attempts = _attempts()
    errors: list[str] = []

    for attempt in range(1, attempts + 1):
        try:
            result = commit(request)
            result["write_id"] = write_id
            result["attempts"] = attempt
            telemetry.log_event(
                "write_document.committed",
                write_id=write_id,
                tool="write_document",
                wiki=request["wiki"]["title"],
                document_id=result["document_id"],
                attempt=attempt,
            )
            return result
        except WriteRejected:
            raise
        except Exception as exc:  # noqa: BLE001 — classified below
            errors.append(f"attempt {attempt}: {type(exc).__name__}: {exc}")
            transient = _is_transient(exc)
            telemetry.log_event(
                "write_document.retry" if transient and attempt < attempts else "write_document.failed",
                level=logging.WARNING,
                write_id=write_id,
                tool="write_document",
                wiki=request["wiki"]["title"],
                attempt=attempt,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            if not transient or attempt == attempts:
                raise WriteFailed(attempt, errors) from exc
            await asyncio.sleep(_backoff())
    raise WriteFailed(attempts, errors)  # unreachable; keeps the type honest
