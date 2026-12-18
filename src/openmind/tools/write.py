"""Write-domain tools: thin MCP adapters over `openmind.write`.

Signatures and docstrings are the model's contract; the transactional
logic lives in the domain module. Exceptions map to `ToolError` here and
nowhere else: the SDK replaces the message of any other exception with
`Error executing tool <name>`, so an anticipated failure must be a
`ToolError` or the agent never learns what to fix.
"""

from __future__ import annotations

import logging

from mcp.server.mcpserver.exceptions import ToolError

from openmind import telemetry
from openmind.tools import mcp
from openmind.write import DeleteRejected, WriteFailed, WriteRejected
from openmind.write import create_wiki as commit_wiki
from openmind.write import delete_document as commit_delete_document
from openmind.write import delete_section as commit_delete_section
from openmind.write import delete_wiki as commit_delete_wiki
from openmind.write import write_document as commit_document


@mcp.tool()
async def create_wiki(name: str) -> dict:
    """Create a wiki before writing its first document.

    `name` is the wiki's permanent identity: casing is preserved as given,
    lookup everywhere else is case-insensitive, so send it back exactly as
    returned. One transaction creates the wiki, its founding progress record
    (`01_<slug>`) and the root log entry pointing at that record, and returns
    all three ids. A duplicate name or a failed write leaves nothing behind.
    """
    try:
        return await commit_wiki(name)
    except WriteRejected as exc:
        telemetry.log_event(
            "create_wiki.rejected",
            level=logging.WARNING,
            tool="create_wiki",
            error_type="WriteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def delete_wiki(wiki: str | int) -> dict:
    """Soft-delete one wiki: it, its documents and their sections, atomically.

    `wiki` is a name (case-insensitive) or a positive integer id. One
    transaction stamps the wiki and every live document under it and every
    live section of those documents, and appends one root log entry naming
    what was deleted. Cross-reference edges are append-only and stay in place:
    their liveness follows the stamped endpoints. Progress
    and log documents under the wiki go with it — only the root log itself is
    untouchable. The rows stay in the store, so nothing is unrecoverable;
    reads stop showing them immediately. Every failure rolls the whole
    deletion back.
    """
    try:
        return await commit_delete_wiki(wiki)
    except DeleteRejected as exc:
        telemetry.log_event(
            "delete_wiki.rejected",
            level=logging.WARNING,
            tool="delete_wiki",
            error_type="DeleteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def delete_document(document_id: int) -> dict:
    """Soft-delete one document and all of its sections, atomically.

    `document_id` is a positive integer id (from list_documents or a write).
    One transaction stamps the document and every live section under it and
    appends one root log entry. Cross-reference edges are append-only and stay
    in place: their liveness follows the stamped endpoints.
    Progress documents are insert-only and the root log is system-only, so
    both are refused with the reason; a root document cannot be deleted.
    The id must be live — a hidden document is already deleted. Every
    failure rolls the whole deletion back.
    """
    try:
        return await commit_delete_document(document_id)
    except DeleteRejected as exc:
        telemetry.log_event(
            "delete_document.rejected",
            level=logging.WARNING,
            tool="delete_document",
            error_type="DeleteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def delete_section(section_id: int) -> dict:
    """Soft-delete one section, atomically.

    `section_id` is a positive integer id (from read_document, a search or
    table_search). One transaction stamps only that section and appends one
    root log entry — nothing else is touched, and sections carry no
    references of their own. Its position is kept as a free slot: survivors
    are not renumbered, reads flow straight over the gap, the section can be
    restored into place, and a new section may claim the same position.
    Sections of the root log are untouchable; the log is system-only. Every
    failure rolls the whole deletion back.
    """
    try:
        return await commit_delete_section(section_id)
    except DeleteRejected as exc:
        telemetry.log_event(
            "delete_section.rejected",
            level=logging.WARNING,
            tool="delete_section",
            error_type="DeleteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def write_document(
    wiki: str | dict,
    sections: list[dict],
    log_entry: str,
    progress: dict,
    title: str | None = None,
    document_id: int | None = None,
    references: list[dict] | None = None,
    mode: str = "replace_all",
) -> dict:
    """Write one document with its progress record and log entry, atomically.

    `wiki` is a name string, or {"id", "title"}: pass the id returned by a
    prior write to target an existing wiki, or {"id": null, "title": "..."}
    to create the wiki in this same transaction — a duplicate title
    rejects, so send the id back once you have it.
    Give `title` to create, `document_id` to edit an existing document in the
    same wiki. `sections` is [{"position", "heading", "body"}], positions 1-based
    and unique; `mode` is "replace_all" (delete the document's sections first) or
    "replace_positions" (replace only the positions supplied).
    `log_entry` is one sentence; the server appends it to the root log.
    `progress` is {"slug", "sections"} — the server numbers the title.
    `references` lists {"wiki", "title"} of documents this one links to.
    Progress is insert-only, the root log is system-only, and a root document
    cannot be written or deleted. Every failure rolls the whole write back.
    """
    try:
        return await commit_document(
            {
                "wiki": wiki,
                "title": title,
                "document_id": document_id,
                "sections": sections,
                "mode": mode,
                "log_entry": log_entry,
                "progress": progress,
                "references": references,
            }
        )
    except WriteRejected as exc:
        telemetry.log_event(
            "write_document.rejected",
            level=logging.WARNING,
            tool="write_document",
            error_type="WriteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc
