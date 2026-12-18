# PHASE — deleted reads and restore

Status: planned, not started. Written 2026-12-18 after the deletion journey run.
Read this before starting the restore phase — the decisions below are settled and
do not need re-litigating.

Scope split: PR #19 (`feat/deletions`) is deletion-only. This phase starts in a
new session on a new branch cut from `develop` once #19 merges, as its own PR.
First decision to settle there: whether `restore_wiki` revives every stamped
row under it, including documents deleted individually before the wiki delete,
or only the wiki's own cascade.

## What is already shipped (branch `feat/deletions`, PR #19)

`delete_wiki`, `delete_document`, `delete_section`. Soft delete: stamp
`deleted_at`/`deleted_by`, cascade to live children, one root-log entry, one
`BEGIN IMMEDIATE` transaction.

- Section delete keeps its position slot; survivors are not renumbered.
- Refusals: the root log and its sections are system-only; progress documents are
  insert-only.
- Corrected by the journey run (see "Decisions 3"): deletion currently hard-deletes
  `document_cross_references` rows. That is reversed in the restore phase.

## Locked decisions

1. **Soft delete everywhere; restore nulls the stamps down the chain.** Restore
   sets `deleted_at = NULL` and `deleted_by = NULL` on the wiki and on everything
   stamped under it — documents (progress records included) and their sections.
   Restoring the wiki brings the whole chain back.
2. **Progress documents are history.** They are never deleted on their own — a
   direct delete is refused and says why (history, insert-only). A wiki delete
   stamps them along with the wiki; a wiki restore brings them back.
3. **References are append-only.** `document_cross_references` gets no
   `deleted_at` flag and rows are never deleted. Liveness derives from the
   endpoints — `read_document` and `log_recall` already filter on the target
   document and its wiki. No tool reads references without an owning live
   document, so a deleted owner returns none, and a restored owner gets its edges
   back with no edge work at all. Record of who removed a link goes in the root
   log entry, not the table.
   - Consequence: `delete_wiki` / `delete_document` stop issuing
     `DELETE FROM document_cross_references` (currently in `write.py`), and
     `references_deleted` leaves the delete responses — a count of rows kept
     would be a lie.
4. **Positions are never renumbered.** A stamped row keeps its `UNIQUE` slot:
   `UNIQUE (document_id, position)`, `UNIQUE (wiki_id, title)`, `wiki.name`.
   A new write cannot take a deleted row's slot; restore is the only way back.
5. **One root-log entry per delete and per restore**, naming wiki → document →
   section.

## Tools to add (this phase)

### Deleted reads — mirror `read.py`, deleted rows only

Same paged envelope as the live lists; include `deleted_at` and `deleted_by` in
each row so the agent can see when and by whom.

- `list_deleted_wikis`
- `list_deleted_documents`
- `list_deleted_sections`

`list_deleted_references` was dropped: references carry no flag, and a "deleted
reference" is just an edge whose endpoint is deleted — `list_deleted_documents`
already shows that.

### Restore — counterpart to the `write.py` deletes

Same shape: one transaction, one root-log entry.

- `restore_wiki` — nulls the stamps on the wiki and every stamped document
  (progress included) and section under it.
- `restore_document` — document and its sections. Refuses a progress or log
  document, and a document whose wiki is deleted.
- `restore_section` — the one section. Refuses when its document or wiki is
  deleted.

### Refusals — every one names its reason (field: reason)

- restore document whose wiki is deleted → restore the wiki first
- restore section whose document is deleted → restore the document first
- restore something already live → says so
- unknown id → no deleted row with that id
- direct delete of a progress document → history; not deletable

## Doctor checks

Doctor currently reports embedding pending/stale/broken. Add consistency
findings (a report, never auto-fix):

- cross-reference edge whose source or target row is missing entirely (dangling
  edge — should never exist once edges are append-only)
- live document under a deleted wiki (cascade missed)
- live section under a deleted document or deleted wiki (cascade missed)

A stamped row under a live parent is normal (document delete, section delete)
and must not be flagged.

## Tests and journey

- Update `tests/test_delete.py`: retained edges stay in the table after delete;
  `references_deleted` is gone from responses.
- New tests: deleted listings, restore round-trip (restore wiki restores the
  whole chain including progress records), restored rows visible to FTS and
  semantic search again, one log entry per delete and per restore.
- Journey 11: delete a chain, `list_deleted_*` shows it, restore the wiki,
  reads/list/search show everything back, `log_recall` shows the entries.
- Soft delete leaves embeddings intact, so restore needs no re-embedding work.

## Carried over — approved but not yet landed on `feat/deletions`

- `read_document` sections lack `id`, `table_search` rows lack `section_id`; the
  `delete_section` docstring already says ids come from those reads. Add both.
- Reword the progress-document refusal to state the reason plainly (history).
- Delete responses duplicate `content[0].text` and `structuredContent` — same
  object twice, pre-existing, real token cost on every call.
- Journey 10 and the `delete_*` journey wrappers sit uncommitted in the working
  tree.

## Known traps

- Malformed MCP arguments surface a raw pydantic dump rather than a sentence.
- `delete_wiki` stamps progress documents already; do not "fix" that — it is
  decision 2.
- The root log document and its sections stay system-only in both directions:
  they cannot be deleted, so they have nothing to restore.
