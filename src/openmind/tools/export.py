"""Export: the store rendered as vault pages, and nothing written to disk
here.

A document is a page. The page format is the one both vaults this project
grew out of enforce: YAML frontmatter, an H1 matching the filename, lead
prose and `##` sections in position order. Cross-references stay in the
store: they are store data, and a page carries what was written, not a
second copy of the graph.

`export_document` renders one page and stops there — text in, text out, the
synchronous unit of this tool. `export_wiki` never renders: a wiki can be
large, and a tool call blocks an agent for the whole payload, so it queues
one job row and returns immediately; the worker renders to disk and
`export_wiki_status` reads the row. Placing files in a vault is still the
caller's act — the worker writes a folder for the caller (or a future
transport such as open-pigeon) to take away, never into a vault directly.

One renderer feeds both paths: `export_document` and the worker's
`render_wiki_pages` run the same code, so two implementations can never
disagree about the format — and the disagreement would be silent.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openmind import db
from openmind.db import JOB_DONE, JOB_FAILED, JOB_QUEUED
from openmind.tools import mcp
from openmind.tools.read import _live_document, _sections, _wiki_id

# Document types the store seeds, and the vault type each one becomes. There
# is deliberately no entry for `log`: it is the audit trail at the root, and
# nothing in a vault's page schema is that thing. A missing key is a refusal,
# never a closest guess.
TYPE_DOCUMENT = "document"
TYPE_PROGRESS = "progress"
TYPE_LOG = "log"
VAULT_NOTE = "note"
VAULT_PROGRESS = "progress"
VAULT_TYPE = {TYPE_DOCUMENT: VAULT_NOTE, TYPE_PROGRESS: VAULT_PROGRESS}

PROGRESS_FOLDER = "progress/"

# Characters the vault contracts forbid in filenames, plus the ones a path
# separator would break. Replaced with '-', not deleted, so words stay apart.
_FILENAME_UNSAFE = re.compile(r'[\[\]{}|#^/\\:*?"<>]')
_SLUG_TITLE = re.compile(r"^(\d+)_(.+)$")
_WHITESPACE = re.compile(r"\s+")


def _safe_name(text: str, fallback: str = "Untitled") -> str:
    """A filename-safe form of `text`, matching the page's H1 as closely as
    the vault's forbidden-character list allows."""
    cleaned = _FILENAME_UNSAFE.sub("-", text)
    cleaned = "".join(ch for ch in cleaned if ord(ch) >= 0x20 and ch != "\x7f")
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .-")
    return cleaned or fallback


def _heading(title: str, vault_type: str) -> str:
    """The H1. A progress record is `NN — slug`, the vault's progress form;
    every other page's H1 is its title."""
    if vault_type == VAULT_PROGRESS:
        match = _SLUG_TITLE.match(title)
        if match:
            return f"{match.group(1)} — {match.group(2)}"
    return title


def _created_by(conn, document_id: int) -> str:
    """The author stamp, read separately because `_live_document` does not
    carry it and only progress pages need it in frontmatter."""
    row = conn.execute(
        "SELECT created_by FROM document WHERE id = :id", {"id": document_id}
    ).fetchone()
    return row["created_by"]


def _frontmatter(row, vault_type: str) -> list[str]:
    """Frontmatter in fixed order, so two exports of one store are identical.

    No `openmind_id` here: both vault contracts reject unknown frontmatter
    keys, and `lint.py` enforces that. Identity travels in the footer comment
    instead.
    """
    created = row["created_at"][:10]
    lines = ["---", f"type: {vault_type}"]
    if vault_type == VAULT_PROGRESS:
        lines += [
            f"date: {created}",
            f"agent: {row['created_by']}",
            # A progress record exists because a write committed. `done` is
            # the only status the store can honestly claim; there is no
            # in-progress state to read.
            "status: done",
        ]
    else:
        lines += [f"created: {created}", f"updated: {row['updated_at'][:10]}"]
    if row["wiki_name"]:
        # JSON string escaping is valid YAML double-quoting and survives a
        # wiki name containing a comma, bracket or quote.
        lines.append(f"tags: [{json.dumps(row['wiki_name'])}]")
    lines.append("---")
    return lines


def _body(row, sections: list[dict[str, Any]], vault_type: str) -> str:
    lines = [f"# {_heading(row['title'], vault_type)}", ""]
    for section in sections:
        if section["heading"]:
            lines += [f"## {section['heading']}", "", section["body"].strip(), ""]
        else:
            # The lead section: prose directly under the H1, as every vault
            # page opens. Headingless sections later still land as prose.
            lines += [section["body"].strip(), ""]
    footer = f"<!-- openmind_id: {row['id']}"
    if row["wiki_name"]:
        footer += f"; wiki: {row['wiki_name']}"
    lines.append(footer + " -->")
    return "\n".join(lines).rstrip() + "\n"


def _render(conn, document_id: int) -> dict[str, Any]:
    """One document as one vault page. Raises ValueError on a bad id, so the
    tool layer can name the field the caller must fix."""
    row = _live_document(conn, document_id)
    vault_type = VAULT_TYPE.get(row["type_name"])
    if vault_type is None:
        raise ValueError(
            f"document_id: a {row['type_name']!r} document has no vault page form"
            " — the log is the store's audit trail, not a page"
        )
    if vault_type == VAULT_PROGRESS:
        # Left-joined onto the row dict would mean editing read's query; the
        # stamp is only needed here, so read it here.
        row = dict(row)
        row["created_by"] = _created_by(conn, row["id"])
    filename = f"{_safe_name(row['title'])}.md"
    folder = PROGRESS_FOLDER if vault_type == VAULT_PROGRESS else ""
    path = (
        f"{_safe_name(row['wiki_name'], 'wiki')}/{folder}{filename}"
        if row["wiki_name"]
        else filename
    )
    content = "\n".join(
        [
            *_frontmatter(row, vault_type),
            "",
            _body(row, _sections(conn, row["id"]), vault_type),
        ]
    )
    return {
        "document_id": row["id"],
        "title": row["title"],
        "type": row["type_name"],
        "vault_type": vault_type,
        "filename": filename,
        "path": path,
        "content": content,
    }


def _unique(path: str, used: set[str]) -> str:
    """Two titles can sanitise to one filename (`A/B` and `A:B`). A suffix
    keeps the second from overwriting the first when the caller writes files."""
    if path not in used:
        used.add(path)
        return path
    stem = path[:-3] if path.endswith(".md") else path
    n = 2
    while f"{stem}-{n}.md" in used:
        n += 1
    candidate = f"{stem}-{n}.md"
    used.add(candidate)
    return candidate


def render_wiki_pages(conn, wiki: str) -> list[dict[str, Any]]:
    """Every exportable page of one wiki, in title order — the shared body
    of `export_document`'s single page and the worker's queued job.

    Raises ValueError on an unknown wiki or a log document that slipped into
    the query (a log is refused by `_render`, never guessed at), so the tool
    layer maps deliberate rejections to ToolError and the worker records
    them as a failed job.

    Progress records are included — they are how a wiki carries its history
    into a vault, and the `progress/` subfolder keeps them out of the page
    list. A log document is excluded here: it is the store's audit trail and
    has no vault page form. `wiki` matches case-insensitively.
    """
    name = conn.execute(
        "SELECT name FROM wiki WHERE name = :name COLLATE NOCASE"
        " AND deleted_at IS NULL LIMIT 1",
        {"name": wiki},
    ).fetchone()
    if name is None:
        raise ValueError(f"wiki: no live wiki named {wiki!r}; list_wikis() has the names")
    rows = conn.execute(
        """
        SELECT id
        FROM document
        WHERE wiki_id = (SELECT id FROM wiki WHERE name = :name COLLATE NOCASE)
          AND deleted_at IS NULL
          AND type_id <> (SELECT id FROM document_type WHERE name = :log_type)
        ORDER BY title COLLATE NOCASE
        """,
        {"name": name["name"], "log_type": TYPE_LOG},
    ).fetchall()

    used: set[str] = set()
    pages: list[dict[str, Any]] = []
    for row in rows:
        page = _render(conn, row["id"])
        page["path"] = _unique(page["path"], used)
        page["filename"] = page["path"].rsplit("/", 1)[-1]
        pages.append(page)
    return pages


@mcp.tool()
def export_document(document_id: int) -> dict[str, Any]:
    """Render one document as a vault page: frontmatter, H1, sections.

    Returns `{"document_id", "title", "type", "vault_type", "filename",
    "path", "content"}`. `content` is the whole file, ready to write; `path`
    is the vault-relative suggestion (`<wiki>/<Title>.md`, or
    `<wiki>/progress/NN_slug.md` for a progress record).

    The format is the one the obsidian wiki contracts enforce: `type`,
    `created`/`updated` (progress records use `date`, `agent`, `status`),
    `tags`, an H1 and `##` sections in position order. Cross-references stay
    in the store: a page is what was written, not a copy of the graph.
    Soft-deleted documents and sections are absent — an export never
    resurrects hidden content.

    Nothing is written to disk. Place the page yourself: that is what makes
    an export a proposal rather than a second copy of the store. Identity for
    a future import is the trailing `<!-- openmind_id: N -->` comment, because
    neither vault accepts extra frontmatter keys.
    """
    try:
        with db.connection() as conn:
            page = _render(conn, document_id)
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc
    return page


@mcp.tool()
def export_wiki(wiki: str) -> dict[str, Any]:
    """Queue an export of a whole wiki and return immediately.

    A wiki can be large; rendering it inside the tool call would hold the
    agent for the whole payload. This returns `{"job_id", "wiki", "status"}`
    with `status: "queued"` in milliseconds — the work happens in the
    worker process, writing one folder per job under `[export] root`
    (relative to the server's working directory).

    Poll `export_wiki_status(job_id)` until `status` is `"done"`, then take
    the folder at `path`: every live document as its own vault page, in
    title order. Progress records are included (under `progress/`); a log
    document is skipped — it is the store's audit trail and has no vault
    page form.

    `wiki` is a name, matched case-insensitively. If the queue refuses the
    job the row is still recorded, with `status: "failed"` and the reason —
    status never lies about work that will not happen.
    """
    if not isinstance(wiki, str) or not wiki.strip():
        raise ToolError("wiki: must be a non-empty string")
    try:
        with db.connection() as conn:
            wiki_id = _wiki_id(conn, wiki)
            now = db.utcnow()
            cursor = conn.execute(
                """
                INSERT INTO export_job
                    (subject_type, subject_id, status,
                     created_at, created_by, updated_at, updated_by)
                VALUES (:subject_type, :subject_id, :queued, :now, :by, :now, :by)
                """,
                {
                    "subject_type": db.SubjectType.WIKI,
                    "subject_id": wiki_id,
                    "queued": JOB_QUEUED,
                    "now": now,
                    "by": db.AUTHORED_BY,
                },
            )
            job_id = cursor.lastrowid
            name = conn.execute(
                "SELECT name FROM wiki WHERE id = :id", {"id": wiki_id}
            ).fetchone()["name"]
            conn.commit()
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc

    # After COMMIT: the job row is durable before the queue sees it, so a
    # refusal cannot roll anything back — it lands in `enqueue_export`,
    # which records the reason on the row the status tool reads.
    from openmind import worker

    worker.enqueue_export(job_id)
    # Re-read instead of assuming "queued": a fast worker may already have
    # finished, and a refused queue already recorded `failed`. The row is the
    # truth — report what it says.
    with db.connection() as conn:
        status = conn.execute(
            "SELECT status FROM export_job WHERE id = :id AND deleted_at IS NULL",
            {"id": job_id},
        ).fetchone()["status"]
    return {"job_id": job_id, "wiki": name, "status": status}


@mcp.tool()
def export_wiki_status(job_id: int) -> dict[str, Any]:
    """Read one export job: `queued`, `running`, `done`, or `failed`.

    Returns `{"job_id", "wiki", "status"}` always; `path` and `files` (the
    finished folder and its pages, relative to it) once `status` is `"done"`;
    `error` once it is `"failed"`. Poll after `export_wiki` returns — the
    row, not the queue, is the truth, so a crashed worker shows as a job
    still `running` rather than a silent disappearance.

    `queued` means the row exists and no worker has picked it up; `running`
    means an attempt is in flight (a crash mid-flight leaves the job here
    until a retry re-enters it — that is what the status means, not a
    promise of progress).
    """
    if not isinstance(job_id, int) or isinstance(job_id, bool):
        raise ToolError("job_id: must be an integer; export_wiki() returns one")
    with db.connection() as conn:
        row = conn.execute(
            """
            SELECT j.id, j.status, j.path, j.files_json, j.error, w.name AS wiki_name
            FROM export_job j
            JOIN wiki w ON w.id = j.subject_id
                         AND j.subject_type = :subject_type
            WHERE j.id = :id AND j.deleted_at IS NULL
            """,
            {"id": job_id, "subject_type": db.SubjectType.WIKI},
        ).fetchone()
    if row is None:
        raise ToolError(f"job_id: no export job with id {job_id}; export_wiki() returns one")

    payload: dict[str, Any] = {
        "job_id": row["id"],
        "wiki": row["wiki_name"],
        "status": row["status"],
    }
    if row["status"] == JOB_DONE:
        payload["path"] = row["path"]
        payload["files"] = json.loads(row["files_json"]) if row["files_json"] else []
        if not payload["files"]:
            # The listing convention: an empty answer says why in `note`,
            # so "nothing to export" never reads as "the job broke".
            payload["note"] = f"wiki {row['wiki_name']!r} has no live documents — nothing was written"
    elif row["status"] == JOB_FAILED:
        payload["error"] = row["error"] or "failed with no recorded error"
    return payload
