# agentic-journeys

Two shell scripts. Call a tool, read the result. Nothing in between.

```bash
./agentic-journeys/serve.sh                    # throwaway store + server, stays up
./agentic-journeys/_call.sh list_wikis '{}'    # one tools/call, raw response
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

## Artifacts

`runs/<timestamp>/` holds `calls.log`, `config.toml`, `server.log`,
`worker.log`, `port` and the throwaway database. `runs/` is gitignored.
