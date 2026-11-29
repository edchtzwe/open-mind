# agentic-journeys

Live journeys over MCP, run by an agent, never by CI.

## What is under test

The boundary starts when a `tools/call` reaches the server and ends when
`CallToolResult` comes back. Everything before that — the prompt, the model,
the words it chose — is out of scope. Everything after — whether the answer
was useful — is judged from the transcript, not asserted.

This is deliberately not a pytest suite. It needs a live server, a live Huey
worker and a real embedding model, so it cannot run on a CI runner, and it is
not collected by pytest: `sqlite`, sockets and subprocesses make a test suite
that lies about being hermetic.

## Run

```bash
.venv/bin/python agentic-journeys/run.py
.venv/bin/python agentic-journeys/run.py --only write_then_find
```

The runner starts the server and worker against a throwaway store in
`runs/<timestamp>/`, on a free port, then deletes nothing. Exit code is 0
only when every journey passes; one failed journey does not stop the rest.

## Artifacts

| File | Contents |
| :--- | :--- |
| `run.json` | verdict per journey, timings, call count, branch, commit, store counts |
| `transcript.jsonl` | every call: arguments, duration, error flag, payload |
| `server.log`, `worker.log` | both processes, verbatim |
| `config.toml`, `open-mind.db` | the exact configuration and store used |
| `huey.sqlite3` | the queue as it was left |

`run.json` is the report. The transcript is the evidence. Diagnose from those
two before re-running: a failed journey is usually visible in the payload.

## Rules of the suite

1. **Any tool error fails the run**, except where an error is the expected
   answer (`negative`) or the tool is a known stub (`EXPECTED_FAIL`).
2. **Expected-fail is a tripwire.** The wire says only "Error executing
   tool X", so an error's reason cannot be asserted. A stub that starts
   succeeding fails the run and asks for the entry to be removed.
3. **Shape, not prose.** Required keys, whole sections, scores in `[0, 1]`,
   scores are Python floats. Wording is never asserted.
4. **One relevance check only:** a paraphrased sourdough question must return
   the sourdough document first. If it does not, semantic search is not doing
   its job, whatever the unit tests say.
5. **The store starts empty.** Journeys build it through the tools alone; no
   fixtures, no direct SQL writes.

## Adding a journey

Add an async function to `journeys.py`, take the runner, call only through
`runner.call(tool, args)`, and append it to `JOURNEYS`. If a new tool gains a
list or object shape worth checking, add it to `LIST_SHAPES` or `DICT_SHAPES`.
