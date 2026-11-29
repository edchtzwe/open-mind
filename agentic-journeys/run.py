#!/usr/bin/env python3
"""Live MCP journeys: what an agent actually gets back from `tools/call`.

The boundary under test starts when a tool call reaches the server and ends
when `CallToolResult` comes back. The agent, its prompt and its choice of
words are outside; the wire contract and the usefulness of the answer are
inside.

This never runs in CI: it needs a live server, a live worker and a real
embedding model. It starts both against a throwaway store, drives the
journeys in `journeys.py` over streamable HTTP, and leaves a full transcript
plus `run.json` in `runs/<timestamp>/` so a failure can be diagnosed without
re-running anything.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import AsyncExitStack
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(HERE))

from mcp import ClientSession  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from expectations import EXPECTED_FAIL, json_from_text, shape_ok, text_of, unwrap  # noqa: E402
from journeys import JOURNEYS  # noqa: E402

PYTHON = REPO / ".venv" / "bin" / "python"
MODEL_CACHE = REPO / ".fastembed_cache"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run_dir() -> Path:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    path = HERE / "runs" / stamp
    path.mkdir(parents=True, exist_ok=False)
    return path


def write_config(path: Path, port: int) -> None:
    base = path.parent
    path.write_text(
        f"""[store]
path = "{(base / 'open-mind.db').as_posix()}"

[embedding]
model = "BAAI/bge-base-en-v1.5"
cache_path = "{MODEL_CACHE.as_posix()}"
openrouter_model = ""

[server]
host = "127.0.0.1"
port = {port}

[logging]
level = "INFO"
format = "json"
sink = "stderr"

[worker]
queue_path = "{(base / 'huey.sqlite3').as_posix()}"
""",
        encoding="utf-8",
    )


def git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=REPO, capture_output=True, text=True, check=False
        ).stdout.strip()
    except OSError:
        return ""


class Runner:
    """One session, every call recorded as it happens."""

    def __init__(self, run_dir: Path, url: str) -> None:
        self.run_dir = run_dir
        self.url = url
        self.stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.calls = 0
        self.worker: subprocess.Popen | None = None
        self.worker_log = run_dir / "worker.log"
        self.expected_fails: list[str] = []
        self._transcript = (run_dir / "transcript.jsonl").open("w", encoding="utf-8")

    async def connect(self) -> None:
        read, write = await self.stack.enter_async_context(
            streamable_http_client(self.url)
        )
        self.session = await self.stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()

    def raise_if_worker_unhealthy(self) -> None:
        """A dead consumer looks exactly like a slow model. Read its log and
        fail with the reason in seconds instead of waiting out the poll."""
        if self.worker is not None and self.worker.poll() is not None:
            raise AssertionError(f"worker exited with code {self.worker.returncode}")
        try:
            tail = self.worker_log.read_text(encoding="utf-8", errors="replace")[-4000:]
        except OSError:
            return
        for marker in ("not found in TaskRegistry", "Error reading from queue"):
            if marker in tail:
                raise AssertionError(
                    f"worker cannot consume its queue ({marker}); see {self.worker_log}"
                )

    async def close(self) -> None:
        await self.stack.aclose()
        self._transcript.close()

    async def call(self, tool: str, args: dict, expect_error: str | None = None):
        assert self.session is not None
        started = time.perf_counter()
        result = await self.session.call_tool(tool, args)
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        self.calls += 1
        payload = getattr(result, "structured_content", None)
        payload = unwrap(payload) if payload is not None else json_from_text(result)
        error = bool(getattr(result, "is_error", False))
        message = text_of(result)

        self._transcript.write(
            json.dumps(
                {
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "n": self.calls,
                    "tool": tool,
                    "args": args,
                    "ms": elapsed,
                    "is_error": error,
                    "payload": payload,
                    "message": message[:2000],
                },
                default=str,
            )
            + "\n"
        )
        self._transcript.flush()

        if expect_error is not None:
            if not error:
                raise AssertionError(f"{tool}: expected an error, got a result")
            return None

        if tool in EXPECTED_FAIL:
            if not error:
                raise AssertionError(
                    f"{tool}: listed as expected-fail but it succeeded — "
                    "remove it from EXPECTED_FAIL"
                )
            self.expected_fails.append(tool)
            return None

        if error:
            raise AssertionError(f"{tool} failed: {message[:500]}")

        shape_ok(tool, payload)
        return payload


async def wait_for_server(url: str, proc: subprocess.Popen, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}")
        try:
            async with streamable_http_client(url) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
            return
        except Exception as exc:  # noqa: BLE001 — connection refused while booting
            last_error = exc
            await asyncio.sleep(0.5)
    raise TimeoutError(
        f"server did not answer on {url} within {timeout:.0f}s: {last_error!r}"
    )


def start(module: str, cwd: Path, log: Path) -> subprocess.Popen:
    env = {
        **__import__("os").environ,
        "PYTHONPATH": f"{REPO / 'src'}:{HERE}",
    }
    handle = log.open("wb")
    return subprocess.Popen(
        [str(PYTHON), "-m", module],
        cwd=cwd,
        env=env,
        stdout=handle,
        stderr=subprocess.STDOUT,
    )


def stop(proc: subprocess.Popen | None) -> None:
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def store_stats(db_path: Path) -> dict:
    if not db_path.exists():
        return {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    except sqlite3.Error:
        return {}
    try:
        total = conn.execute("SELECT count(*) FROM document_content_section").fetchone()[0]
        embedded = conn.execute(
            "SELECT count(*) FROM document_content_section WHERE embedding IS NOT NULL"
        ).fetchone()[0]
        documents = conn.execute("SELECT count(*) FROM document").fetchone()[0]
        return {"documents": documents, "sections": total, "embedded": embedded}
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", help="run one journey by name")
    args = parser.parse_args()

    out = run_dir()
    port = free_port()
    write_config(out / "config.toml", port)
    url = f"http://127.0.0.1:{port}/mcp"

    server = worker = None
    runner = Runner(out, url)
    summary: dict = {
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": git("rev-parse", "--short", "HEAD"),
        "port": port,
        "run_dir": str(out),
        "journeys": [],
        "calls": 0,
        "expected_fails": [],
        "failures": [],
    }
    exit_code = 0

    try:
        server = start("openmind.server", out, out / "server.log")
        worker = start("openmind.worker", out, out / "worker.log")
        runner.worker = worker
        await wait_for_server(url, server)
        await runner.connect()

        selected = [
            (name, coro) for name, coro in JOURNEYS if args.only in (None, name)
        ]
        if not selected:
            raise SystemExit(f"no journey named {args.only!r}")

        for name, journey in selected:
            started = time.perf_counter()
            try:
                await journey(runner)
                status = "pass"
            except Exception as exc:  # noqa: BLE001 — one journey must not hide the rest
                status = "FAIL"
                summary["failures"].append({"journey": name, "error": repr(exc)})
                exit_code = 1
            summary["journeys"].append(
                {
                    "name": name,
                    "status": status,
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                }
            )
            print(f"{status:4}  {name}", file=sys.stderr)
    finally:
        try:
            await runner.close()
        except Exception:  # noqa: BLE001 — closing must not mask the verdict
            pass
        stop(worker)
        stop(server)

    summary["finished_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary["calls"] = runner.calls
    summary["expected_fails"] = runner.expected_fails
    summary["store"] = store_stats(out / "open-mind.db")
    (out / "run.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("calls", "failures", "store")}, indent=2))
    print(f"artifacts: {out}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
