"""Journeys, not tool demos: the call sequences a competent agent makes.

Each journey starts from what an agent knows at the door — nothing — and
builds on the store through the tools alone. No direct database access, no
fixtures: if a user could not do it through `tools/call`, it is not here.
"""

from __future__ import annotations

import asyncio
import time


async def _wiki_id(runner, name: str = "kitchen-notes") -> int:
    wikis = await runner.call("list_wikis", {})
    for wiki in wikis:
        if wiki["name"] == name:
            return wiki["id"]
    raise AssertionError(f"wiki {name!r} is not in list_wikis")


async def orient(runner) -> None:
    """First contact: what is in here, and what happened recently?"""
    wikis = await runner.call("list_wikis", {})
    assert wikis == [], f"a fresh store must start empty, got {len(wikis)} wikis"
    log = await runner.call("log_recall", {"limit": 10})
    assert log["entries"] == [], "a fresh store must have no log entries"


async def write_then_find(runner) -> None:
    """The real one: write a note, then ask for it in different words."""
    created = await runner.call("create_wiki", {"name": "kitchen-notes"})
    wiki = {"id": created["wiki_id"], "title": "kitchen-notes"}

    written = await runner.call(
        "write_document",
        {
            "wiki": wiki,
            "title": "Sourdough Starter",
            "sections": [
                {
                    "position": 1,
                    "heading": "",
                    "body": "Feed the starter equal weights of flour and water every "
                    "twelve hours and keep it at room temperature.",
                },
                {
                    "position": 2,
                    "heading": "Troubleshooting",
                    "body": "If hooch collects on top the starter is hungry: pour it "
                    "off and feed twice a day until it rises predictably.",
                },
            ],
            "log_entry": "Wrote the sourdough starter note.",
            "progress": {
                "slug": "sourdough-starter",
                "sections": [
                    {"position": 1, "heading": "What changed", "body": "Created the note."}
                ],
            },
        },
    )
    document_id = written["document_id"]

    # A user searches immediately after writing. The worker may not have
    # embedded yet; that is normal and the search must not error.
    query = "how do I stop my starter from getting hungry"
    hits = await runner.call("semantic_search", {"query": query})
    if not hits:
        deadline = time.monotonic() + 120
        while not hits:
            runner.raise_if_worker_unhealthy()
            if time.monotonic() > deadline:
                raise AssertionError("no embedded sections appeared within 120s")
            await asyncio.sleep(2)
            hits = await runner.call("semantic_search", {"query": query})

    assert hits[0]["document_title"] == "Sourdough Starter", (
        f"best hit for a sourdough question was {hits[0]['document_title']!r}"
    )

    documents = await runner.call("list_documents", {"wiki": "kitchen-notes"})
    assert document_id in {doc["id"] for doc in documents}, "written document is not listed"

    full = await runner.call("read_document", {"document_id": document_id})
    assert full["sections"], "read_document returned no sections"
    body = " ".join(section["body"] for section in full["sections"]).lower()
    assert "starter" in body, "read_document lost the body it stored"

    recent = await runner.call("log_recall", {"limit": 10})
    assert recent["entries"], "the write left no log entry"


async def cross_reference(runner) -> None:
    """Write a second note that points at the first, then follow it back."""
    wiki_id = await _wiki_id(runner)
    documents = await runner.call("list_documents", {"wiki": "kitchen-notes"})
    first = next((doc for doc in documents if doc["title"] == "Sourdough Starter"), None)
    if first is None:
        raise AssertionError("the sourdough note is missing from list_documents")

    written = await runner.call(
        "write_document",
        {
            "wiki": {"id": wiki_id, "title": "kitchen-notes"},
            "title": "Baking Schedule",
            "sections": [
                {
                    "position": 1,
                    "heading": "",
                    "body": "Start the levain the night before baking, then bulk "
                    "ferment for four hours at 24C.",
                }
            ],
            "log_entry": "Wrote the baking schedule and linked the starter note.",
            "progress": {
                "slug": "baking-schedule",
                "sections": [
                    {"position": 1, "heading": "What changed", "body": "Created the note."}
                ],
            },
            "references": [{"wiki": "kitchen-notes", "title": "Sourdough Starter"}],
        },
    )

    full = await runner.call("read_document", {"document_id": written["document_id"]})
    targets = {ref["document_id"] for ref in full["references"]}
    assert first["id"] in targets, f"reference to the starter note missing from {targets}"


async def exact_lookup(runner) -> None:
    """Identifier-shaped lookups. Both tools are still stubs; the journey
    records that honestly instead of pretending the surface works."""
    await runner.call("fts_search", {"query": "sourdough"})
    wiki_id = await _wiki_id(runner)
    await runner.call("table_search", {"wiki_id": wiki_id, "contains": "sourdough"})


async def negative(runner) -> None:
    """A wrong assumption must be a clean error the agent can recover from,
    not an empty list that reads as 'no such knowledge'."""
    await runner.call(
        "semantic_search",
        {"query": "sourdough", "wiki": "does-not-exist"},
        expect_error=True,
    )


JOURNEYS = [
    ("orient", orient),
    ("write_then_find", write_then_find),
    ("cross_reference", cross_reference),
    ("exact_lookup", exact_lookup),
    ("negative", negative),
]
