# agentic-journeys

Two shell scripts. Call a tool, read the result. Nothing in between.

```bash
./agentic-journeys/serve.sh                    # throwaway store + server, stays up
./agentic-journeys/_call.sh list_wikis '{}'    # one tools/call, raw response
./agentic-journeys/suite.sh                    # every journey, one fresh store
```

`serve.sh` makes a fresh database, queue and server on a free port under
`runs/<timestamp>/`. `_call.sh` does the MCP handshake and posts one `tools/call`,
printing the response body exactly as it arrives (`calls.log` keeps a copy).

No unwrapping, no parsing, no shape assertions: the text on stdout is the only
surface an agent sees, so anything wrong with an answer has to be visible there.

## What this is for

An agent drives it. It reads a goal from `goals.md`, chooses the calls and the
wording itself, and judges whether the answer was usable. Judgement is the
point — a fixed expectation can only confirm what was already known.

Mechanical failures (tool error, dead worker, timeout) are facts; relevance is
the agent's call, recorded in its verdict and audited afterwards by a human.

Never in CI: it needs a live server, a live worker and a real embedding model.

## Two layers

- **`NN_*.sh` — the mechanical path.** One script per goal: the calls in
  order, self-seeded via `write_document` so any script runs standalone, raw
  responses on stdout (appended to `calls.log`). A script asserts exactly one
  thing — no tool error, no dead worker, no timeout. It never asserts shapes
  or answers: unit tests own correctness, these own the wire.
- **`goals.md` + a live agent session — the judgment layer.** The agent picks
  its own calls and wording and decides whether the answer was usable. That
  part cannot be scripted, which is why goals 2, 4 and 5 survive alongside
  their scripted cousins.

`suite.sh` runs all twelve scripts against one fresh store (`serve.sh` first),
including `10_delete_it.sh`, which removes a section, then documents, then the
wiki, `11_restore.sh`, which lists the deleted rows, restores a document
(its wiki returns, its siblings do not), then restores the wiki (the whole
subtree returns), and `12_rename.sh`, which renames a wiki and a document,
repeats a rename as a no-op — and checks the root log gained one line per
delete, per restore and per real rename.
writes `run.json` with a mechanical pass/fail per journey, and exits non-zero
on any mechanical failure. It never runs in CI.

## Artifacts

`runs/<timestamp>/` holds `calls.log`, `config.toml`, `server.log`,
`worker.log`, `port` and the throwaway database. `runs/` is gitignored.
