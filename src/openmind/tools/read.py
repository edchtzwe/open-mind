"""Read and search tools: the surface an agent reads the store through.

Reads open one connection per call and never write. Every listing filters
soft-deleted rows, because a hidden document must not surface through a
reference, a count or a log entry — deletion that still leaks is not deletion.

Token discipline is part of the contract here, not an optimisation. A
reference carries `{document_id, title}` and `sections: null` unless the caller
asks for content; with the flag, bodies are inlined one level deep only, never
recursively. Following a reference is its own call, made when the body is
actually needed.
"""

from __future__ import annotations

import re
import logging
import sqlite3
from collections import defaultdict, deque
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openmind import db, telemetry
from openmind.embedding import (
    EmbeddingUnhealthy,
    blob_to_vector,
    configured_embedder,
    embedding_health,
)
from openmind.tools import mcp

_SINCE = re.compile(r"^\d{4}-\d{2}-\d{2}")


# --- plumbing --------------------------------------------------------------


def _page(limit: Any, offset: Any) -> tuple[int, int]:
    """Validate the pagination pair every capped search shares."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ToolError("limit: must be an integer >= 1 and <= 100")
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ToolError("offset: must be an integer >= 0")
    return limit, offset


def _listing(
    key: str,
    rows: list[dict[str, Any]],
    note: str = "",
    *,
    total: int | None = None,
    offset: int | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """A result set that reads as an answer even when it is empty.

    An empty list converts to NO text block on the wire — the agent saw
    `"content": []` and could not tell "nothing here" from "broken". Every
    listing is therefore an object with a count, and an empty one says why in
    `note`. The key names the rows (`wikis`, `documents`, `matches`), so the
    shape is the same for every list tool.

    A paged tool (`semantic_search`, `fts_search`, `log_recall`) passes
    `total`, `offset` and `limit`, and the payload gains the envelope:
    `full_result_count` (the whole match set after any threshold, before the
    slice), `limit`, `offset` and `next_offset`. `next_offset` is the offset to
    pass for the next page and is `null` once the set is exhausted, so an agent
    continues from the payload instead of re-deriving where it was. Targeted
    reads pass nothing and keep their flat shape.
    """
    payload: dict[str, Any] = {key: rows, "count": len(rows)}
    if offset is None:
        if note and not rows:
            payload["note"] = note
        return payload

    full = total if total is not None else len(rows)
    payload["full_result_count"] = full
    payload["limit"] = limit
    payload["offset"] = offset
    payload["next_offset"] = offset + len(rows) if offset + len(rows) < full else None
    if not rows:
        if full:
            payload["note"] = (
                f"no rows at offset {offset} — full_result_count is {full}; "
                "start again from offset 0"
            )
        elif note:
            payload["note"] = note
    return payload


def _sections(conn: sqlite3.Connection, document_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT id, position, heading, body
        FROM document_content_section
        WHERE document_id = :id AND deleted_at IS NULL
        ORDER BY position
        """,
        {"id": document_id},
    ).fetchall()
    return [
        {
            "id": row["id"],
            "position": row["position"],
            "heading": row["heading"],
            "body": row["body"],
        }
        for row in rows
    ]


def _live_document(conn: sqlite3.Connection, document_id: Any) -> sqlite3.Row:
    if not isinstance(document_id, int) or isinstance(document_id, bool):
        raise ValueError("document_id: must be an integer")
    # LEFT JOIN, not JOIN: a root document has no wiki row to join. The root
    # document is the log — the single legitimate case of wiki_id IS NULL.
    row = conn.execute(
        """
        SELECT d.id, d.title, dt.name AS type_name, d.created_at, d.updated_at,
               d.wiki_id, w.name AS wiki_name
        FROM document d
        JOIN document_type dt ON dt.id = d.type_id
        LEFT JOIN wiki w ON w.id = d.wiki_id
        WHERE d.id = :id AND d.deleted_at IS NULL
        """,
        {"id": document_id},
    ).fetchone()
    if row is None:
        raise ValueError(f"document_id: no live document with id {document_id}")
    return row


def _wiki_id(conn: sqlite3.Connection, name: Any) -> int:
    """Resolve a wiki name case-insensitively, as every lookup in the store does."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("wiki: must be a non-empty string")
    row = conn.execute(
        """
        SELECT id FROM wiki
        WHERE name = :name COLLATE NOCASE AND deleted_at IS NULL
        LIMIT 1
        """,
        {"name": name.strip()},
    ).fetchone()
    if row is None:
        raise ValueError(f"wiki: no live wiki named {name!r}; list_wikis() has the names")
    return row["id"]


def _any_wiki_id(conn: sqlite3.Connection, name: Any) -> int:
    """Resolve a wiki name including deleted rows — deleted listings filter by
    the wiki that owns the stamped rows, which may itself be deleted."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("wiki: must be a non-empty string")
    row = conn.execute(
        "SELECT id FROM wiki WHERE name = :name COLLATE NOCASE LIMIT 1",
        {"name": name.strip()},
    ).fetchone()
    if row is None:
        raise ValueError(f"wiki: no wiki named {name!r}")
    return row["id"]


# --- tools -----------------------------------------------------------------


@mcp.tool()
def list_wikis() -> dict[str, Any]:
    """List every live wiki with its document count.

    Returns `{"wikis": [...], "count": N}`; each wiki carries `id`, `name`,
    `created_at`, `updated_at` and `document_count`. An empty store comes back
    as `count: 0` with a `note`, never as a bare empty list.

    Call this before writing into a wiki that may already exist: the write
    tools take a wiki name, and a name is only useful if the caller knows it.
    `document_count` excludes deleted documents; root-level documents belong to
    no wiki and are not counted.
    """
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT w.id, w.name, w.created_at, w.updated_at,
                   (SELECT COUNT(*) FROM document d
                    WHERE d.wiki_id = w.id AND d.deleted_at IS NULL) AS document_count
            FROM wiki w
            WHERE w.deleted_at IS NULL
            ORDER BY w.name COLLATE NOCASE
            """
        ).fetchall()
    return _listing(
        "wikis",
        [dict(row) for row in rows],
        "no wikis yet — create one with create_wiki(name)",
    )


@mcp.tool()
def list_documents(wiki: str | None = None) -> dict[str, Any]:
    """List live documents so the caller can pick an edit target.

    Returns `{"documents": [...], "count": N}`; each row carries `id`, `title`,
    `type`, `wiki` and `updated_at` — no bodies. Read one with `read_document`
    once you know which you need.

    With `wiki`, only that wiki's documents are returned and the name match
    ignores case; without it, every live wiki plus root-level documents.
    """
    try:
        with db.connection() as conn:
            rows = conn.execute(
                """
                SELECT d.id, d.title, dt.name AS type_name, d.updated_at,
                       w.name AS wiki_name
                FROM document d
                JOIN document_type dt ON dt.id = d.type_id
                LEFT JOIN wiki w ON w.id = d.wiki_id
                WHERE d.deleted_at IS NULL
                  AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
                  AND (:wiki_id IS NULL OR d.wiki_id = :wiki_id)
                ORDER BY d.title COLLATE NOCASE
                """,
                {"wiki_id": _wiki_id(conn, wiki) if wiki is not None else None},
            ).fetchall()
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc
    return _listing(
        "documents",
        [
            {
                "id": row["id"],
                "title": row["title"],
                "type": row["type_name"],
                "wiki": row["wiki_name"],
                "updated_at": row["updated_at"],
            }
            for row in rows
        ],
        f"no live documents in wiki {wiki!r}"
        if wiki is not None
        else "the store has no live documents yet",
    )


@mcp.tool()
def list_deleted_wikis() -> dict[str, Any]:
    """List soft-deleted wikis so the caller can pick a restore target.

    Returns `{"wikis": [...], "count": N}`; each row carries `id`, `name`,
    `deleted_at`, `deleted_by`, `updated_at` and `deleted_document_count`.
    Only stamped wikis appear — live ones are `list_wikis`. An empty result
    carries a `note`.

    Restore one with `restore_wiki(wiki)`. Restoring a wiki brings back every
    document in it — including documents deleted earlier on their own and its
    progress records — together with all of their sections.
    """
    with db.connection() as conn:
        rows = conn.execute(
            """
            SELECT w.id, w.name, w.deleted_at, w.deleted_by, w.updated_at,
                   (SELECT COUNT(*) FROM document d
                    WHERE d.wiki_id = w.id AND d.deleted_at IS NOT NULL)
                   AS deleted_document_count
            FROM wiki w
            WHERE w.deleted_at IS NOT NULL
            ORDER BY w.name COLLATE NOCASE
            """
        ).fetchall()
    return _listing(
        "wikis",
        [dict(row) for row in rows],
        "no deleted wikis — nothing is waiting to be restored",
    )


@mcp.tool()
def list_deleted_documents(wiki: str | None = None) -> dict[str, Any]:
    """List soft-deleted documents so the caller can pick a restore target.

    Returns `{"documents": [...], "count": N}`; each row carries `id`, `title`,
    `type`, `wiki`, `deleted_at` and `deleted_by` — no bodies.

    With `wiki`, only that wiki's deleted documents are returned (the wiki
    itself may be deleted) and the name match ignores case; without it, every
    deleted document in the store. Restore one with
    `restore_document(document_id)` — that also restores its wiki if the wiki
    is deleted, but not the wiki's sibling documents.
    """
    try:
        with db.connection() as conn:
            rows = conn.execute(
                """
                SELECT d.id, d.title, dt.name AS type_name, w.name AS wiki_name,
                       d.deleted_at, d.deleted_by
                FROM document d
                JOIN document_type dt ON dt.id = d.type_id
                LEFT JOIN wiki w ON w.id = d.wiki_id
                WHERE d.deleted_at IS NOT NULL
                  AND (:wiki_id IS NULL OR d.wiki_id = :wiki_id)
                ORDER BY d.title COLLATE NOCASE
                """,
                {"wiki_id": _any_wiki_id(conn, wiki) if wiki is not None else None},
            ).fetchall()
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc
    return _listing(
        "documents",
        [
            {
                "id": row["id"],
                "title": row["title"],
                "type": row["type_name"],
                "wiki": row["wiki_name"],
                "deleted_at": row["deleted_at"],
                "deleted_by": row["deleted_by"],
            }
            for row in rows
        ],
        f"no deleted documents in wiki {wiki!r}"
        if wiki is not None
        else "no deleted documents — nothing is waiting to be restored",
    )


@mcp.tool()
def list_deleted_sections(document_id: int | None = None) -> dict[str, Any]:
    """List soft-deleted sections so the caller can pick a restore target.

    Returns `{"sections": [...], "count": N}`; each row carries `id`,
    `document_id`, `document_title`, `wiki`, `position`, `heading`,
    `deleted_at` and `deleted_by` — no bodies.

    With `document_id`, only that document's deleted sections are returned (the
    document itself may be deleted); without it, every deleted section in the
    store. Restore one with `restore_section(section_id)` — a section restores
    only when its document is live, so restore a deleted document first.
    """
    if document_id is not None and (
        not isinstance(document_id, int) or isinstance(document_id, bool)
    ):
        raise ToolError("document_id: must be an integer")
    with db.connection() as conn:
        if document_id is not None:
            exists = conn.execute(
                "SELECT 1 FROM document WHERE id = :id", {"id": document_id}
            ).fetchone()
            if exists is None:
                raise ToolError(f"document_id: no document with id {document_id}")
        rows = conn.execute(
            """
            SELECT s.id, s.document_id, d.title AS document_title,
                   w.name AS wiki_name, s.position, s.heading,
                   s.deleted_at, s.deleted_by
            FROM document_content_section s
            JOIN document d ON d.id = s.document_id
            LEFT JOIN wiki w ON w.id = d.wiki_id
            WHERE s.deleted_at IS NOT NULL
              AND (:document_id IS NULL OR s.document_id = :document_id)
            ORDER BY d.title COLLATE NOCASE, s.position
            """,
            {"document_id": document_id},
        ).fetchall()
    return _listing(
        "sections",
        [
            {
                "id": row["id"],
                "document_id": row["document_id"],
                "document_title": row["document_title"],
                "wiki": row["wiki_name"],
                "position": row["position"],
                "heading": row["heading"],
                "deleted_at": row["deleted_at"],
                "deleted_by": row["deleted_by"],
            }
            for row in rows
        ],
        f"no deleted sections in document {document_id}"
        if document_id is not None
        else "no deleted sections — nothing is waiting to be restored",
    )


@mcp.tool()
def read_document(document_id: int, include_cross_reference_content: bool = False) -> dict[str, Any]:
    """Return one document in full: metadata, every section, its references.

    Sections come back whole and in `position` order — the section is the
    return unit and nothing is truncated. A reference is always
    `{document_id, title, sections: null}` and never disappears, so the caller
    can decide what it needs.

    `include_cross_reference_content=True` adds each referenced document's
    sections, one level deep and no further. That can multiply the payload by
    the number of references, so pass it only when every referenced body is
    needed now; otherwise call `read_document` on the id you actually want.
    """
    with db.connection() as conn:
        try:
            row = _live_document(conn, document_id)
        except ValueError as exc:  # deliberate rejection: the caller can fix it
            raise ToolError(str(exc)) from exc
        refs = conn.execute(
            """
            SELECT d.id AS document_id, d.title
            FROM document_cross_references r
            JOIN document d ON d.id = r.target_document_id
            LEFT JOIN wiki w ON w.id = d.wiki_id
            WHERE r.source_document_id = :id
              AND d.deleted_at IS NULL
              AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
            ORDER BY d.title COLLATE NOCASE
            """,
            {"id": row["id"]},
        ).fetchall()
        references = [
            {
                "document_id": ref["document_id"],
                "title": ref["title"],
                "sections": (
                    _sections(conn, ref["document_id"])
                    if include_cross_reference_content
                    else None
                ),
            }
            for ref in refs
        ]
        payload = {
            "document_id": row["id"],
            "title": row["title"],
            "type": row["type_name"],
            "wiki": (
                {"id": row["wiki_id"], "name": row["wiki_name"]}
                if row["wiki_id"] is not None
                else None
            ),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "sections": _sections(conn, row["id"]),
            "references": references,
        }
    return payload


@mcp.tool()
def log_recall(since: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    """Read the store's single log, oldest first: what every write did.

    Returns the paged envelope `{"entries": [...], "count": N,
    "full_result_count": M, "limit": L, "offset": O, "next_offset": P}`.
    `since` is an ISO-8601 date or timestamp (`2026-11-22` works); `limit`
    caps the returned entries and keeps the newest ones (default 50, max 100);
    `offset` pages forward and `next_offset` is the offset to continue with —
    `null` when the log is exhausted. Each entry carries its progress document
    as `{document_id, title, wiki}` — read that document for the detail. Every
    write now owns exactly one progress record; only entries older than that
    invariant carry `null`. This is the session's opening read.
    """
    _page(limit, offset)
    if since is not None:
        if not isinstance(since, str) or not _SINCE.match(since.strip()):
            raise ToolError("since: must be an ISO-8601 date or timestamp, e.g. 2026-11-22")

    with db.connection() as conn:
        log = conn.execute(
            """
            SELECT d.id FROM document d
            JOIN document_type dt ON dt.id = d.type_id
            WHERE d.wiki_id IS NULL AND dt.name = 'log' AND d.deleted_at IS NULL
            ORDER BY d.id
            LIMIT 1
            """
        ).fetchone()
        if log is None:
            return _listing(
                "entries",
                [],
                "the store has no log yet — nothing has been written",
                total=0,
                offset=offset,
                limit=limit,
            )

        since_value = since.strip() if since else None
        total = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM document_content_section
            WHERE document_id = :id
              AND deleted_at IS NULL
              AND (:since IS NULL OR created_at >= :since)
            """,
            {"id": log["id"], "since": since_value},
        ).fetchone()["n"]

        rows = conn.execute(
            """
            SELECT position, body, created_at
            FROM document_content_section
            WHERE document_id = :id
              AND deleted_at IS NULL
              AND (:since IS NULL OR created_at >= :since)
            ORDER BY created_at DESC, position DESC
            LIMIT :limit OFFSET :offset
            """,
            {
                "id": log["id"],
                "since": since_value,
                "limit": limit,
                "offset": offset,
            },
        ).fetchall()

        edges = conn.execute(
            """
            SELECT r.target_document_id, r.created_at, d.title, w.name AS wiki_name
            FROM document_cross_references r
            JOIN document d ON d.id = r.target_document_id
            LEFT JOIN wiki w ON w.id = d.wiki_id
            WHERE r.source_document_id = :id
              AND d.deleted_at IS NULL
              AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
            ORDER BY r.id
            """,
            {"id": log["id"]},
        ).fetchall()

    # A write appends its entry and its edge in one transaction, so they share
    # `created_at`. Pairing per timestamp keeps an entry with no edge (wiki
    # creation) empty, and stays correct when several writes land in one second.
    by_time: dict[str, deque[sqlite3.Row]] = defaultdict(deque)
    for edge in edges:
        by_time[edge["created_at"]].append(edge)

    entries: list[dict[str, Any]] = []
    for row in reversed(rows):
        queue = by_time.get(row["created_at"])
        progress = None
        if queue:
            edge = queue.popleft()
            progress = {
                "document_id": edge["target_document_id"],
                "title": edge["title"],
                "wiki": edge["wiki_name"],
            }
        entries.append(
            {
                "created_at": row["created_at"],
                "entry": row["body"],
                "progress": progress,
            }
        )
    return _listing(
        "entries",
        entries,
        f"no log entries since {since.strip()}" if since else "the log is empty",
        total=total,
        offset=offset,
        limit=limit,
    )


# --- search: not implemented yet -------------------------------------------
# These three stay advertised so the surface does not silently shrink; each
# raises rather than returning an empty result that would read as "no matches".


@mcp.tool()
def semantic_search(
    query: str,
    wiki: str | None = None,
    limit: int = 10,
    offset: int = 0,
    min_score: float | None = None,
) -> dict[str, Any]:
    """Vector match over section embeddings — the default search.

    Returns the paged envelope `{"matches": [...], "count": N,
    "full_result_count": M, "limit": L, "offset": O, "next_offset": P}`, best
    match first; each match is a whole section carrying its document and wiki
    so the caller can follow up with `read_document`. `count` is this page
    (default 10, max 100), `full_result_count` is every match after
    `min_score`, and `next_offset` is the offset to continue with — `null`
    once the set is exhausted. `min_score` (cosine, -1..1) drops weaker matches
    before the page is cut, so paging stays stable under a threshold.
    `count: 0` comes with a `note` that says whether the store has no
    embeddings yet or the worker is still catching up.

    The health gate runs first: vectors from a different model than the one
    configured are not comparable, so model drift refuses loudly with the
    three ways out (reembed, clear `openrouter_model`, don't use semantic
    search) instead of quietly returning matches against the wrong space.
    Sections mid-embed are simply absent — the vectors that exist are valid,
    and the worker finishes the rest.

    Cosine similarity is computed over every live vector in Python: at
    document-edit volume brute force beats an index, and it keeps the store
    free of extensions.
    """
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query: must be a non-empty string")
    _page(limit, offset)
    if min_score is not None:
        if isinstance(min_score, bool) or not isinstance(min_score, (int, float)):
            raise ToolError("min_score: must be a number between -1 and 1")
        if not -1.0 <= float(min_score) <= 1.0:
            raise ToolError("min_score: must be a number between -1 and 1")

    try:
        with db.connection() as conn:
            health = embedding_health(conn)
            if health["broken"]:
                raise EmbeddingUnhealthy(
                    f"{health['broken']} section(s) have a corrupted embedding record "
                    "(vector, model and text must be all set or all empty); semantic "
                    "search is unsafe — reconcile with your user (doctor)"
                )
            if health["stale"]:
                raise EmbeddingUnhealthy(
                    f"{health['stale']} section(s) are embedded with a model other than "
                    f"{health['model']!r} (model drift); vectors from two models are not "
                    "comparable. Choose: reembed the store, clear [embedding] "
                    "openrouter_model, or don't use semantic search"
                )

            wiki_id = _wiki_id(conn, wiki) if wiki is not None else None
            rows = conn.execute(
                """
                SELECT s.id, s.position, s.heading, s.body, s.embedding, s.document_id,
                       d.title AS document_title, w.name AS wiki_name
                FROM document_content_section s
                JOIN document d ON d.id = s.document_id
                LEFT JOIN wiki w ON w.id = d.wiki_id
                WHERE s.deleted_at IS NULL
                  AND s.embedding IS NOT NULL
                  AND d.deleted_at IS NULL
                  AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
                  AND (:wiki_id IS NULL OR d.wiki_id = :wiki_id)
                """,
                {"wiki_id": wiki_id},
            ).fetchall()

        if not rows:
            if wiki is not None:
                note = f"no embedded section in wiki {wiki!r}"
            elif health["pending"]:
                note = (
                    f"{health['pending']} live section(s) have no vector yet — the embed "
                    "worker has not caught up; search again once it has"
                )
            else:
                note = (
                    "no section in the store is embedded yet — write a document and the "
                    "worker will embed it"
                )
            return _listing("matches", [], note, total=0, offset=offset, limit=limit)

        query_vector = _embed_query(query.strip())
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            vector = _row_vector(row)
            if len(vector) != len(query_vector):
                # A dimension mismatch means the stored vector came from a model
                # with a different width than the configured one under the same
                # name — treat it as drift, not as a zero score.
                raise EmbeddingUnhealthy(
                    f"section {row['id']} carries a {len(vector)}-dimension vector; "
                    f"{health['model']!r} produces {len(query_vector)} — model drift, "
                    "reembed or clear openrouter_model"
                )
            scored.append((_cosine(query_vector, vector), row))
    except (EmbeddingUnhealthy, ValueError) as exc:
        # Deliberate rejections — gate, drift, unknown wiki name — must reach
        # the agent with their text. Anything else stays a crash with its
        # traceback in the server log.
        raise ToolError(str(exc)) from exc

    scored.sort(key=lambda pair: pair[0], reverse=True)
    if min_score is not None:
        scored = [pair for pair in scored if pair[0] >= min_score]
        note = "" if scored else f"no section scored >= {min_score}"
    else:
        note = ""
    page = scored[offset : offset + limit]
    return _listing(
        "matches",
        [
            {
                "section_id": row["id"],
                "score": float(round(score, 6)),
                "document_id": row["document_id"],
                "document_title": row["document_title"],
                "wiki": row["wiki_name"],
                "position": row["position"],
                "heading": row["heading"],
                "body": row["body"],
            }
            for score, row in page
        ],
        note,
        total=len(scored),
        offset=offset,
        limit=limit,
    )


def _embed_query(text: str) -> list[float]:
    """Embed the search query, translating provider failures into our
    vocabulary. Nothing is swallowed: the original error is chained and
    attached to the log line, so a 401 or a dead network reads as
    `embedding the query failed: ...` instead of an openai stack trace.
    """
    try:
        return configured_embedder().embed([text])[0]
    except Exception as exc:  # noqa: BLE001 — translated, logged, re-raised
        telemetry.log_event(
            "semantic_search.embed_failed",
            level=logging.WARNING,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )
        raise ToolError(
            f"embedding the query failed ({type(exc).__name__}: {exc}) — "
            "check [embedding] openrouter_model, your OPENROUTER_API_KEY, "
            "and network access"
        ) from exc


def _row_vector(row: sqlite3.Row) -> list[float]:
    """Decode one stored vector, translating a corrupt blob into the same
    loud vocabulary. The CHECK constraint guarantees all-or-nothing columns,
    not blob validity — a truncated vector is `broken` the hard way.
    """
    try:
        return blob_to_vector(row["embedding"])
    except Exception as exc:  # noqa: BLE001 — translated, logged, re-raised
        telemetry.log_event(
            "semantic_search.corrupt_vector",
            level=logging.WARNING,
            error_type=type(exc).__name__,
            section_id=row["id"],
        )
        raise EmbeddingUnhealthy(
            f"section {row['id']} carries an unreadable embedding blob "
            f"({type(exc).__name__}); semantic search is unsafe — "
            "reconcile with your user (doctor)"
        ) from exc


def _cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity. Zero-norm vectors (a degenerate embed) score 0 —
    matching nothing beats dividing by zero."""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


@mcp.tool()
def fts_search(
    query: str,
    wiki: str | None = None,
    limit: int = 10,
    offset: int = 0,
) -> dict[str, Any]:
    """Exact-token match over section heading+body via FTS5.

    Returns the paged envelope `{"matches": [...], "count": N,
    "full_result_count": M, "limit": L, "offset": O, "next_offset": P}`;
    each match carries `section_id`, `document_id`, `document_title`, `wiki`,
    `position`, `heading`, `body` and `score` — the negated bm25 rank, so a
    higher score is a better match. Sections come back whole, the same unit
    `semantic_search` returns. `count` is this page (default 10, max 100),
    `full_result_count` is every match, and `next_offset` is the offset to
    continue with — `null` once the set is exhausted.

    `query` is FTS5 query syntax: bare words, `"quoted phrases"`, `AND`/`OR`/
    `NOT`. Punctuation that FTS5 cannot parse comes back as
    `query: <parser message>` rather than as a bare tool failure, so quote the
    text when it contains brackets, quotes or hyphens.

    `wiki` narrows to one live wiki by name, case-insensitive; without it every
    live section is searched. An empty result carries a `note` saying whether
    nothing matched or nothing has been written yet.
    """
    if not isinstance(query, str) or not query.strip():
        raise ToolError("query: must be a non-empty string")
    _page(limit, offset)

    try:
        with db.connection() as conn:
            wiki_id = _wiki_id(conn, wiki) if wiki is not None else None
            try:
                rows = conn.execute(
                    """
                    SELECT s.id AS section_id, s.document_id, s.position,
                           s.heading, s.body, d.title AS document_title,
                           w.name AS wiki_name, bm25(section_fts) AS rank
                    FROM section_fts
                    JOIN document_content_section s ON s.id = section_fts.rowid
                    JOIN document d ON d.id = s.document_id
                    LEFT JOIN wiki w ON w.id = d.wiki_id
                    WHERE section_fts MATCH :query
                      AND s.deleted_at IS NULL
                      AND d.deleted_at IS NULL
                      AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
                      AND (:wiki_id IS NULL OR d.wiki_id = :wiki_id)
                    ORDER BY rank
                    """,
                    {"query": query.strip(), "wiki_id": wiki_id},
                ).fetchall()
            except sqlite3.OperationalError as exc:
                # The query runs through FTS5's own grammar, so user text can be
                # a syntax error. That is a bad argument, not a broken server:
                # name the field and let the caller fix its wording.
                raise ToolError(
                    f"query: {exc} — FTS5 reads bare words and quoted phrases; "
                    "quote text that contains punctuation"
                ) from exc

            if not rows:
                if wiki is not None:
                    note = f"no live section in wiki {wiki!r} matches {query!r}"
                elif (
                    conn.execute(
                        "SELECT 1 FROM document_content_section"
                        " WHERE deleted_at IS NULL LIMIT 1"
                    ).fetchone()
                    is None
                ):
                    note = "the store has no live sections yet — nothing to match"
                else:
                    note = f"no live section matches {query!r}"
                return _listing("matches", [], note, total=0, offset=offset, limit=limit)
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc

    page = rows[offset : offset + limit]
    return _listing(
        "matches",
        [
            {
                "section_id": row["section_id"],
                "document_id": row["document_id"],
                "document_title": row["document_title"],
                "wiki": row["wiki_name"],
                "position": row["position"],
                "heading": row["heading"],
                "body": row["body"],
                "score": float(round(-row["rank"], 6)),
            }
            for row in page
        ],
        "",
        total=len(rows),
        offset=offset,
        limit=limit,
    )


@mcp.tool()
def table_search(wiki_id: int, contains: str | None = None) -> dict[str, Any]:
    r"""Crawl wiki → documents → sections as plain rows; optional substring filter.

    This is the direct read: it takes an id, because the caller already knows
    its target — `list_wikis()` hands out the ids. It makes no attempt to
    interpret language, unlike `fts_search` and `semantic_search`.

    Returns `{"rows": [...], "count": N}`; each row carries `document_id`,
    `document_title`, `type`, `section_id`, `position`, `heading` and `body`,
    ordered by document title then position. Live rows only: a soft-deleted wiki, document
    or section never appears.

    `contains` is a literal, case-insensitive substring over heading+body —
    `%`, `_` and `\` match themselves, not as wildcards. An empty result carries
    a `note` saying whether the wiki is empty or the filter matched nothing.
    """
    if not isinstance(wiki_id, int) or isinstance(wiki_id, bool):
        raise ToolError("wiki_id: must be an integer; list_wikis() has the ids")
    if contains is not None and not isinstance(contains, str):
        raise ToolError("contains: must be a string")

    with db.connection() as conn:
        wiki_row = conn.execute(
            "SELECT id, name FROM wiki WHERE id = :id AND deleted_at IS NULL",
            {"id": wiki_id},
        ).fetchone()
        if wiki_row is None:
            raise ToolError(
                f"wiki_id: no live wiki with id {wiki_id}; list_wikis() has the ids"
            )

        pattern = None
        if contains is not None:
            escaped = (
                contains.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            pattern = f"%{escaped}%"

        rows = conn.execute(
            """
            SELECT d.id AS document_id, d.title AS document_title,
                   dt.name AS type_name, s.id AS section_id, s.position,
                   s.heading, s.body
            FROM document d
            JOIN document_type dt ON dt.id = d.type_id
            JOIN document_content_section s ON s.document_id = d.id
            WHERE d.wiki_id = :wiki_id
              AND d.deleted_at IS NULL
              AND s.deleted_at IS NULL
              AND (
                    :pattern IS NULL
                    OR s.heading LIKE :pattern ESCAPE '\\'
                    OR s.body LIKE :pattern ESCAPE '\\'
                  )
            ORDER BY d.title COLLATE NOCASE, s.position
            """,
            {"wiki_id": wiki_id, "pattern": pattern},
        ).fetchall()

    note = (
        f"no live section in wiki {wiki_row['name']!r} contains {contains!r}"
        if contains is not None
        else f"wiki {wiki_row['name']!r} has no live sections yet"
    )
    return _listing(
        "rows",
        [
            {
                "document_id": row["document_id"],
                "document_title": row["document_title"],
                "type": row["type_name"],
                "section_id": row["section_id"],
                "position": row["position"],
                "heading": row["heading"],
                "body": row["body"],
            }
            for row in rows
        ],
        note,
    )
