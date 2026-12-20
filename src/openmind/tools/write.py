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
from openmind.write import DeleteRejected, RenameRejected, RestoreRejected, WriteFailed, WriteRejected
from openmind.write import create_wiki as commit_wiki
from openmind.write import delete_document as commit_delete_document
from openmind.write import delete_section as commit_delete_section
from openmind.write import delete_wiki as commit_delete_wiki
from openmind.write import rename_document as commit_rename_document
from openmind.write import rename_wiki as commit_rename_wiki
from openmind.write import restore_document as commit_restore_document
from openmind.write import restore_section as commit_restore_section
from openmind.write import restore_wiki as commit_restore_wiki
from openmind.write import write_document as commit_document


@mcp.tool()
async def create_wiki(name: str) -> dict:
    """Create a wiki before writing its first document.

    `name` is the wiki's identity: casing is preserved as given, lookup
    everywhere else is case-insensitive, so send it back exactly as returned.
    It can be changed later with `rename_wiki` — exports already written keep
    the old filename. One transaction creates the wiki, its founding progress
    record (`01_<slug>`) and the root log entry pointing at that record, and
    returns all three ids. A duplicate name or a failed write leaves nothing
    behind.
    """
    try:
        return await commit_wiki(name)
    except WriteRejected as exc:
        telemetry.log_event(
            "create_wiki.rejected",
            level=logging.WARNING,
            tool="create_wiki",
            wiki=name,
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
            wiki=wiki,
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
            document_id=document_id,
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
            section_id=section_id,
            error_type="DeleteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def restore_wiki(wiki: str | int) -> dict:
    """Restore one soft-deleted wiki: it, every stamped document under it and
    their sections, atomically.

    Tell your user how this behaves before calling: restoring a wiki brings
    back every document in it — including documents that were deleted earlier
    on their own, and its progress records — along with all of their sections.
    There is no partial wiki restore; restore documents one at a time with
    `restore_document` for that.

    `wiki` is a name (case-insensitive) or a positive integer id; a deleted
    wiki keeps its name until it is restored. One transaction clears the
    stamps on the wiki, every stamped document under it (progress and log
    documents included) and every stamped section of those documents, and
    appends one root log entry. A live wiki is refused as nothing to restore.
    Restored rows keep their embeddings — nothing is embedded again. Every
    failure rolls the whole restore back.
    """
    try:
        return await commit_restore_wiki(wiki)
    except RestoreRejected as exc:
        telemetry.log_event(
            "restore_wiki.rejected",
            level=logging.WARNING,
            tool="restore_wiki",
            wiki=wiki,
            error_type="RestoreRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def restore_document(document_id: int) -> dict:
    """Restore one soft-deleted document and its sections, atomically.

    Tell your user how this behaves before calling: restoring a document also
    restores its wiki if the wiki is deleted, but none of the wiki's sibling
    documents — those stay deleted until restored on their own or with the
    wiki.

    `document_id` is a positive integer id (from list_deleted_documents or a
    prior write). One transaction clears the stamps on the document and every
    stamped section under it, clears the wiki's stamp when the wiki is
    deleted, and appends one root log entry. Progress documents and log
    documents are refused with the reason: they restore only with their wiki.
    A live document is refused as nothing to restore. Restored rows keep their
    embeddings — nothing is embedded again. Every failure rolls the whole
    restore back.
    """
    try:
        return await commit_restore_document(document_id)
    except RestoreRejected as exc:
        telemetry.log_event(
            "restore_document.rejected",
            level=logging.WARNING,
            tool="restore_document",
            document_id=document_id,
            error_type="RestoreRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def restore_section(section_id: int) -> dict:
    """Restore one soft-deleted section, atomically.

    `section_id` is a positive integer id (from list_deleted_sections, a read
    or a search). One transaction clears the stamp on that one section — its
    position slot was never given away, so it lands back in place — and
    appends one root log entry. A section restores only when its document is
    live: a deleted document is refused with "restore the document first" (and
    a deleted wiki likewise). Sections of the root log are system-only. A live
    section is refused as nothing to restore. Every failure rolls the whole
    restore back.
    """
    try:
        return await commit_restore_section(section_id)
    except RestoreRejected as exc:
        telemetry.log_event(
            "restore_section.rejected",
            level=logging.WARNING,
            tool="restore_section",
            section_id=section_id,
            error_type="RestoreRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def rename_wiki(wiki: str | int, new_name: str) -> dict:
    """Rename one live wiki. Title only — nothing is moved or rewritten.

    `wiki` is a name (case-insensitive) or a positive integer id; `new_name`
    is normalised like `create_wiki` (NFKC, trimmed). One transaction changes
    the wiki's name and audit columns and appends one root log entry (old →
    new). Sending the same name is a no-op with no log entry; a case-only
    change is a real rename. A name held by a live or deleted wiki is refused
    with the reason. Documents, progress records and exports keep their own
    titles; archives already exported keep the old filename. Every failure
    rolls the whole rename back.
    """
    try:
        return await commit_rename_wiki(wiki, new_name)
    except RenameRejected as exc:
        telemetry.log_event(
            "rename_wiki.rejected",
            level=logging.WARNING,
            tool="rename_wiki",
            wiki=wiki,
            error_type="RenameRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
async def rename_document(document_id: int, new_title: str) -> dict:
    """Rename one live document. Title only — sections, embeddings and
    references are untouched.

    `document_id` is a positive integer id (from list_documents or a write);
    `new_title` is trimmed like a write title. One transaction changes the
    document's title and audit columns and appends one root log entry (old →
    new). Sending the same title is a no-op with no log entry; a title held by
    a live or deleted document in the same wiki is refused with the reason.
    Progress documents are history and log documents are system-only, so both
    are refused, as is the root log. Every failure rolls the whole rename
    back.
    """
    try:
        return await commit_rename_document(document_id, new_title)
    except RenameRejected as exc:
        telemetry.log_event(
            "rename_document.rejected",
            level=logging.WARNING,
            tool="rename_document",
            document_id=document_id,
            error_type="RenameRejected",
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
            document_id=document_id,
            error_type="WriteRejected",
            error_message=str(exc),
        )
        raise ToolError(f"{exc.field}: {exc.reason}") from exc
    except WriteFailed as exc:
        raise ToolError(str(exc)) from exc
