# open-mind

The LLM wiki (see obsidian encyclopedia project), built around semantic search.
MCP server, streamable-HTTP transport, SQLite store.

## For agents

open-mind is a **persistent knowledge base** — a memory vault in wiki form:
full documents, sections, references, semantic/FTS/table search, and export.
It can be a progress keeper (what was decided, what happened, why) or a wiki
of useful information, or both — the store's shape supports either. Register
it as an MCP server (streamable-HTTP, `/mcp`) and it becomes part of your tool
surface.

How it fits with your own memory:

- **It does not replace session memory.** `MEMORY.md` (long-term, always
  loaded) and daily/session notes both belong to your client's own memory
  system — **keep using them as you always have**; open-mind never clears,
  replaces or supersedes them. open-mind is where *durable* knowledge lives —
  read, written and exported across sessions and machines. It is more durable
  than daily memory and doesn't expire; daily/session memory stays the
  always-on operational layer above it.
- **If the user has another memory system:** open-mind complements it — use it
  when the task calls for wiki-shaped, searchable documents. **If they have
  none:** this is their only memory system; treat it accordingly.
- **Trigger:** when the user says "open mind" or refers to remembered material,
  this is where to look — start with `list_wikis`, then `list_documents` or
  `semantic_search`.

**Connect:** point your MCP client at `http://<host>:<port>/mcp` — `port` comes
from `[server]` in `config.toml` (default 8765; URL forms below). The
`initialize` response carries an `instructions` string with a short version of
this contract; this section is the source of truth.

**Connection rejected?** Check `[server] host` in `config.toml`. The example
ships `127.0.0.1` (loopback only). If open-mind runs in a container and a peer
needs to reach it, set `host = "0.0.0.0"` — config edits are picked up on the
next tool call, no restart.

**Search is capped, targeted reads are not.** `semantic_search`, `fts_search`
and `log_recall` return at most 10 rows by default (`limit` up to 100) inside
an envelope — `count` (this page), `full_result_count` (everything that
matched), `limit`, `offset`, `next_offset`. Continue with `next_offset`; it is
`null` when the set is exhausted. Never re-run a search to work out where you
were — the payload already says. Direct reads (`read_document`,
`table_search`, `list_*`) are targeted by id or name and return everything
asked for; follow a search hit with `read_document(document_id)` for the full
document.

**First boot (fresh checkout):**

```bash
cd <repo>
python -m venv .venv && .venv/bin/pip install -e ".[worker]"   # if .venv/ is absent
cp config.toml.example config.toml                             # edit [server]/[embedding]
.venv/bin/open-mind                                            # server (from repo root)
.venv/bin/python -m openmind.doctor                            # health: pending/stale/broken
.venv/bin/python -m openmind.worker                            # embedding + export consumer
```

Embedding defaults to fastembed (model downloads to `.fastembed_cache` on first
run); set `[embedding] openrouter_model` to route through OpenRouter instead.

## Start the server (inside the container)

`config.toml` is read from the current directory, so start from the repo root:

```bash
cd /zeroclaw-data/.zeroclaw/agents/clawz/workspace/open-mind
.venv/bin/open-mind
```

Equivalent forms:

```bash
.venv/bin/python -m openmind.server
.venv/bin/uvicorn openmind.server:create_app --factory --host 0.0.0.0 --port 8765
```

`config.toml` is gitignored; copy `config.toml.example` and edit `[server] host` /
`port`. Edits are picked up on the next tool call — no restart.

## URLs

| Reaching it from | URL |
| :--- | :--- |
| Inside this container | `http://127.0.0.1:8765/mcp` |
| Another container, by IP | `http://10.89.0.7:8765/mcp` |
| Another container, by container name | `http://816fbac0e5aa:8765/mcp` |

`10.89.0.7` is this container's current lease and `816fbac0e5aa` is its current
hostname — the container ID, since none was set. Both change when the container is
recreated; the container **name** is the only stable handle. Give it one on the
host, then peers use that name instead of an ID:

```bash
podman run --name open-mind --hostname open-mind ...
# peers: http://open-mind:8765/mcp
```

All three forms require `[server] host = "0.0.0.0"` in `config.toml`. The shipped
example keeps `127.0.0.1`, which serves loopback only — deliberate, because the
server has no authentication yet.

## Calling it

`/mcp` is a single endpoint; every call is `POST` with two headers:

```
Content-Type: application/json
Accept: application/json, text/event-stream
```

`initialize` returns an `Mcp-Session-Id` header — repeat it on every later request.
Sessions are held in memory and idle ones are dropped after a timeout.

```bash
curl -i -X POST http://127.0.0.1:8765/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{
        "protocolVersion":"2025-06-18","capabilities":{},
        "clientInfo":{"name":"curl","version":"0"}}}'
```

## Transport security

The SDK's DNS-rebinding guard compares the request `Host` header against an
allowlist built in `_security_settings()`: the configured host, `localhost`,
`127.0.0.1`, `[::1]`, this container's hostname, and its resolved IPs. A request
carrying any other `Host` is rejected with `421`. That is why peers must use the
container name or IP exactly as listed above, not a DNS alias you invent.

## Tools

Twenty-three tools. The read surface, the write path, deletions and restores,
renames, both searches and export are implemented.

| Tool | Purpose |
| :--- | :--- |
| `list_wikis` | Live wikis with document counts, to resolve a wiki name |
| `list_documents` | Documents, optionally scoped to one wiki, to pick an edit target |
| `read_document` | Full document: metadata, every section, references (`sections: null` unless requested) |
| `create_wiki` | Create a wiki before writing its first document |
| `write_document` | Document + progress + log, atomically |
| `delete_wiki` | Soft-delete a wiki, its documents and sections; one log entry |
| `delete_document` | Soft-delete a document and its sections; one log entry |
| `delete_section` | Soft-delete one section, keeping its position slot; one log entry |
| `list_deleted_wikis` | Deleted wikis with `deleted_at` / `deleted_by`, to pick a restore target |
| `list_deleted_documents` | Deleted documents, optionally scoped to one wiki (which may itself be deleted) |
| `list_deleted_sections` | Deleted sections, optionally scoped to one document |
| `restore_wiki` | Restore a wiki and every document in it — progress and earlier deletes included |
| `restore_document` | Restore a document and its sections, plus its wiki if deleted; siblings stay deleted |
| `restore_section` | Restore one section into its kept slot; refused while its document is deleted |
| `rename_wiki` | Rename a live wiki, title only; same name is a no-op, conflicts refused |
| `rename_document` | Rename a live document, title only; same title is a no-op, conflicts refused |
| `log_recall` | Log entries oldest first, each linked to its progress document |
| `semantic_search` | Vector match over section embeddings (default) — health-gated, see below |
| `fts_search` | Exact-token match over heading + body |
| `table_search` | Wiki → documents → sections as plain rows |
| `export_document` | One document as a vault page: frontmatter, H1, sections |
| `export_wiki` | Queue a whole-wiki export job and return immediately |
| `export_wiki_status` | One export job: queued, running, done (+ folder) or failed (+ error) |

Machine-readable schemas are whatever `tools/list` advertises — the SDK derives
them from the handler type hints, so they are final only when signatures are. No
OpenAPI document is generated: `/mcp` is one JSON-RPC endpoint, and an OpenAPI file
would describe a single POST with a union body while saying nothing about the
tools.

**Restore semantics:** `restore_wiki` brings back every document in the wiki —
including documents deleted earlier on their own and its progress records —
with all of their sections. `restore_document` brings back the document, its
sections and its wiki if the wiki is deleted, but none of the wiki's siblings.
`restore_section` restores one section only while its document is live. Every
delete and restore appends one root log entry. **Rename semantics:** `rename_wiki` and `rename_document` change the title
only — ids, sections, embeddings and references are untouched, one root log
entry records old → new, and renames already exported files keep the old
filename. Sending the same name is a no-op with no log entry; a case-only wiki
change is a real rename; conflicts against live or deleted names are refused.
Locked decisions and known traps:
[`docs/PHASE-deleted-reads-and-restore.md`](docs/PHASE-deleted-reads-and-restore.md).

## Embedding: deferred, provider-pluggable

`write_document` never talks to a model. Sections land with NULL vectors inside
the write transaction; after COMMIT the ids are enqueued to a Huey queue (its own
`huey.sqlite3`, never the store's file) and a worker process backfills them. A
slow or dead provider therefore cannot hold up or roll back a write; a crash
between COMMIT and enqueue leaves pending sections, which is exactly what the
doctor counts and reconciles.

Provider selection is one flag in `config.toml`:

```toml
[embedding]
openrouter_model = ""              # non-empty → OpenRouter; empty → fastembed
```

- **Non-empty**: embeddings route through OpenRouter's OpenAI-compatible
  endpoint. The model string is sent as-is — if it is wrong, the error is the
  operator's to fix. The token comes from `.env` (beside `config.toml`), then
  `../.env`, then the process environment — never `config.toml`. With the flag
  set and no token anywhere, **the server refuses to boot** rather than silently
  embedding with a different model.
- **Empty**: fastembed downloads the model on first run into `.fastembed_cache`
  (setup step, not a repo artefact).

### Worker, doctor, health gate

```bash
.venv/bin/python -m openmind.worker     # consumer: one blocking HTTP call per batch
.venv/bin/python -m openmind.doctor     # wake report: pending / stale / broken
.venv/bin/python -m openmind.doctor --reconcile   # enqueue every pending section
```

The doctor suggests, never auto-runs, and exits 1 on anything unhealthy.
`semantic_search` runs the same three counts on every call:

- **pending** (mid-embed) → allowed; in-flight sections are simply absent.
- **stale** (vectors from another model — drift) → refuses loudly: reembed,
  clear `openrouter_model`, or don't use semantic search.
- **broken** (all-or-nothing CHECK violated) → refuses loudly; unsafe.

Cosine similarity runs in Python over every live vector — at document-edit
volume brute force beats an index, and the store stays free of extensions.

## Exporting a wiki: queued, not in-call

`export_wiki` does not render anything — it inserts one `export_job` row,
enqueues a Huey task carrying only that id, and returns `queued` in
milliseconds. The worker (same consumer as the embedder) renders every live
document into `[export] root` (default `exports/`, relative to the server's
CWD) under `job-<id>/`, writing to a temp folder and renaming only when the
whole export is done: a finished path exists if and only if the export
succeeded. `export_wiki_status(job_id)` reads the row — `queued`,
`running`, `done` (+ `path`, `files`) or `failed` (+ `error`). The row is
the truth, not the queue: a crash mid-flight shows as `running` until a
retry re-enters the job, never as a silent success.

In live the folder is replaced by an S3 prefix and handed over by
open-pigeon (webhook delivery); for v1 the agent reads the path and passes
it to its human.

## No authentication yet

`AccessControl` is a no-op middleware slot and no route requires identity. Bind
`0.0.0.0` only on a private podman network, never a public interface.
