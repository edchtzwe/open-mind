"""Export: the store rendered as vault pages, and never written to disk.

A document is a page. The page format is the one both vaults this project grew
out of enforce: YAML frontmatter, an H1 matching the filename, prose, `##`
sections, and `## Connections` holding `[[wikilinks]]`.

Export returns text and stops there. Placing a page in a vault is the caller's
act — a tool that wrote files would be a second copy of the store, free to
drift from it. It also keeps the tool honest: no path is chosen on a machine
that may not be the caller's.

One renderer feeds both tools, so `export_wiki` is a loop over the same code
that `export_document` runs once. Two implementations would eventually disagree
about the format, and the disagreement would be silent.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openmind import db
from openmind.tools import mcp
from openmind.tools.read import _live_document, _sections

# The store's three document types, in the vault's vocabulary. `log` is the
# root audit document: an index page, because that is what it does.
VAULT_TYPE = {"document": "note", "progress": "progress", "log": "index"}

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
    if vault_type == "progress":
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
    if vault_type == "progress":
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


def _references(conn, document_id: int) -> list[str]:
    """Live link targets, sorted. A link into a deleted document or a deleted
    wiki is dropped: an export must not resurrect what the store hides."""
    rows = conn.execute(
        """
        SELECT d.title
        FROM document_cross_references r
        JOIN document d ON d.id = r.target_document_id
        LEFT JOIN wiki w ON w.id = d.wiki_id
        WHERE r.source_document_id = :id
          AND d.deleted_at IS NULL
          AND (d.wiki_id IS NULL OR w.deleted_at IS NULL)
        ORDER BY d.title COLLATE NOCASE
        """,
        {"id": document_id},
    ).fetchall()
    return [row["title"] for row in rows]


def _body(row, sections: list[dict[str, Any]], refs: list[str], vault_type: str) -> str:
    lines = [f"# {_heading(row['title'], vault_type)}", ""]
    for section in sections:
        if section["heading"]:
            lines += [f"## {section['heading']}", "", section["body"].strip(), ""]
        else:
            # The lead section: prose directly under the H1, as every vault
            # page opens. Headingless sections later still land as prose.
            lines += [section["body"].strip(), ""]
    if refs:
        lines += ["## Connections", ""]
        lines += [f"- [[{title}]]" for title in refs]
        lines.append("")
    footer = f"<!-- openmind_id: {row['id']}"
    if row["wiki_name"]:
        footer += f"; wiki: {row['wiki_name']}"
    lines.append(footer + " -->")
    return "\n".join(lines).rstrip() + "\n"


def _render(conn, document_id: int) -> dict[str, Any]:
    """One document as one vault page. Raises ValueError on a bad id, so the
    tool layer can name the field the caller must fix."""
    row = _live_document(conn, document_id)
    vault_type = VAULT_TYPE[row["type_name"]]
    if vault_type == "progress":
        # Left-joined onto the row dict would mean editing read's query; the
        # stamp is only needed here, so read it here.
        row = dict(row)
        row["created_by"] = _created_by(conn, row["id"])
    filename = f"{_safe_name(row['title'])}.md"
    folder = "progress/" if vault_type == "progress" else ""
    path = (
        f"{_safe_name(row['wiki_name'], 'wiki')}/{folder}{filename}"
        if row["wiki_name"]
        else filename
    )
    content = "\n".join(
        [
            *_frontmatter(row, vault_type),
            "",
            _body(row, _sections(conn, row["id"]), _references(conn, row["id"]), vault_type),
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


@mcp.tool()
def export_document(document_id: int) -> dict[str, Any]:
    """Render one document as a vault page: frontmatter, H1, sections, links.

    Returns `{"document_id", "title", "type", "vault_type", "filename",
    "path", "content"}`. `content` is the whole file, ready to write; `path`
    is the vault-relative suggestion (`<wiki>/<Title>.md`, or
    `<wiki>/progress/NN_slug.md` for a progress record).

    The format is the one the obsidian wiki contracts enforce: `type`,
    `created`/`updated` (progress records use `date`, `agent`, `status`),
    `tags`, an H1, `##` sections in position order, and a `## Connections`
    list of `[[wikilinks]]`. Soft-deleted documents, sections and link targets
    are absent — an export never resurrects hidden content.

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
def export_wiki(wiki: str, include_content: bool = True) -> dict[str, Any]:
    """Export a whole wiki: every live document as its own vault page.

    Returns `{"wiki", "files": [...], "count": N}`; each file carries the same
    fields `export_document` returns, in title order. Progress records are
    included — they are how a wiki carries its history into a vault, and the
    `progress/` subfolder keeps them out of the page list.

    `include_content=False` returns ids, titles, filenames and paths only, for
    a large wiki that would otherwise arrive as one enormous response; the
    caller then fetches pages one at a time with `export_document`.

    `wiki` is a name, matched case-insensitively. An empty wiki comes back as
    `count: 0` with a `note`, never as a bare empty list.
    """
    if not isinstance(include_content, bool):
        raise ToolError("include_content: must be true or false")
    if not isinstance(wiki, str) or not wiki.strip():
        raise ToolError("wiki: must be a non-empty string")
    try:
        with db.connection() as conn:
            name = conn.execute(
                "SELECT name FROM wiki WHERE name = :name COLLATE NOCASE"
                " AND deleted_at IS NULL LIMIT 1",
                {"name": wiki.strip()},
            ).fetchone()
            if name is None:
                raise ValueError(
                    f"wiki: no live wiki named {wiki!r}; list_wikis() has the names"
                )
            rows = conn.execute(
                """
                SELECT id
                FROM document
                WHERE wiki_id = (SELECT id FROM wiki WHERE name = :name COLLATE NOCASE)
                  AND deleted_at IS NULL
                ORDER BY title COLLATE NOCASE
                """,
                {"name": name["name"]},
            ).fetchall()

            used: set[str] = set()
            files: list[dict[str, Any]] = []
            for row in rows:
                page = _render(conn, row["id"])
                page["path"] = _unique(page["path"], used)
                page["filename"] = page["path"].rsplit("/", 1)[-1]
                if not include_content:
                    page.pop("content")
                files.append(page)
    except ValueError as exc:  # deliberate rejection: the caller can fix it
        raise ToolError(str(exc)) from exc

    payload: dict[str, Any] = {"wiki": name["name"], "files": files, "count": len(files)}
    if not files:
        payload["note"] = (
            f"wiki {name['name']!r} has no live documents — nothing to export"
        )
    return payload
