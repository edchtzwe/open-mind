"""semantic_search: the health gate first, then cosine over live vectors.

Embeddings are written straight into the disposable store (no worker, no
network); the query embed is stubbed at `read.configured_embedder`, which is
the seam `semantic_search` calls — the real constructor never runs.
"""

from __future__ import annotations

import numpy as np
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openmind import db, embedding
from openmind.tools import read as read_tools


@pytest.fixture()
def path(store, monkeypatch):
    """Rebind the read tools' connection to this test's store."""
    from conftest import resolve_test_db

    resolved = resolve_test_db()
    original = db.connect
    monkeypatch.setattr(read_tools.db, "connect", lambda path=None: original(resolved))
    return resolved


class StubEmbedder:
    """Returns the same vector for every query: ranking is driven by the
    stored vectors, so a test can place each row's distance by construction."""

    model_name = "stub-model"

    def __init__(self, vector):
        self.vector = vector

    def embed(self, texts):
        return [list(self.vector) for _ in texts]


def _store_vector(store, section_id, vector, model=None):
    store.execute(
        "UPDATE document_content_section SET embedding = ?, embedding_model = ?,"
        " embedding_text = 'text' WHERE id = ?",
        (
            embedding.vector_to_blob(vector),
            model or embedding.configured_model_name(),
            section_id,
        ),
    )
    store.commit()


def _section_id(store, title, position):
    return store.execute(
        "SELECT s.id FROM document_content_section s JOIN document d ON d.id = s.document_id"
        " WHERE d.title = ? AND s.position = ?",
        (title, position),
    ).fetchone()[0]


@pytest.fixture()
def vectors(store, path, monkeypatch):
    """Alpha Notes §1 and §2 embedded; the seed's third section left pending."""
    monkeypatch.setattr(read_tools, "configured_embedder", lambda: StubEmbedder([1.0, 0.0]))
    _store_vector(store, _section_id(store, "Alpha Notes", 1), [1.0, 0.0])
    _store_vector(store, _section_id(store, "Alpha Notes", 2), [0.0, 1.0])
    return store


def test_returns_every_embedded_section_best_first(vectors, path):
    listing = read_tools.semantic_search("kestrel")
    hits = listing["matches"]

    assert listing["count"] == len(hits) == 2
    assert hits[0]["score"] >= hits[1]["score"]
    assert hits[0]["section_id"] == _section_id(vectors, "Alpha Notes", 1)
    for hit in hits:
        assert {"section_id", "score", "document_id", "document_title", "wiki",
                "position", "heading", "body"} <= set(hit)
        assert hit["document_title"] == "Alpha Notes"
    # Both sections matched, so the envelope reports the full set and no
    # further page exists.
    assert listing["full_result_count"] == 2
    assert listing["limit"] == 10
    assert listing["offset"] == 0
    assert listing["next_offset"] is None


def test_pages_through_the_envelope(vectors, path):
    first = read_tools.semantic_search("kestrel", limit=1)
    assert first["count"] == 1
    assert first["full_result_count"] == 2
    assert first["next_offset"] == 1

    second = read_tools.semantic_search("kestrel", limit=1, offset=1)
    assert second["count"] == 1
    assert second["next_offset"] is None
    assert first["matches"][0]["section_id"] != second["matches"][0]["section_id"]

    past = read_tools.semantic_search("kestrel", limit=1, offset=4)
    assert past["matches"] == []
    assert past["full_result_count"] == 2
    assert "offset 4" in past["note"]


def test_min_score_filters_before_the_page_is_cut(vectors, path, monkeypatch):
    listing = read_tools.semantic_search("kestrel", min_score=0.5)

    assert listing["count"] == 1
    assert listing["full_result_count"] == 1  # threshold narrows the full set
    assert listing["matches"][0]["section_id"] == _section_id(vectors, "Alpha Notes", 1)

    # Aim the query away from every stored vector so no section clears a
    # valid threshold: §1 scores -1.0, §2 scores 0.0.
    monkeypatch.setattr(read_tools, "configured_embedder", lambda: StubEmbedder([-1.0, 0.0]))
    none = read_tools.semantic_search("kestrel", min_score=0.5)
    assert none["matches"] == []
    assert none["full_result_count"] == 0
    assert "no section scored >= 0.5" in none["note"]


def test_rejects_a_page_it_cannot_honour(vectors, path):
    with pytest.raises(ToolError, match="limit"):
        read_tools.semantic_search("kestrel", limit=101)
    with pytest.raises(ToolError, match="limit"):
        read_tools.semantic_search("kestrel", limit=0)
    with pytest.raises(ToolError, match="offset"):
        read_tools.semantic_search("kestrel", offset=-1)
    with pytest.raises(ToolError, match="min_score"):
        read_tools.semantic_search("kestrel", min_score=2)
    with pytest.raises(ToolError, match="min_score"):
        read_tools.semantic_search("kestrel", min_score="high")  # type: ignore[arg-type]


def test_pending_sections_are_absent_not_fatal(vectors, path):
    """Mid-embed is normal: the un-embedded seed section is simply missing."""
    hits = read_tools.semantic_search("anything")["matches"]
    assert _section_id(vectors, "Alpha Progress", 1) not in {h["section_id"] for h in hits}


def test_wiki_scope_filters(vectors, path, store):
    store.execute("INSERT INTO wiki (name, created_at, created_by, updated_at, updated_by)"
                  " VALUES ('elsewhere', '2026-11-20T00:00:00Z', 't', '2026-11-20T00:00:00Z', 't')")
    with pytest.raises(ToolError, match="no live wiki"):
        read_tools.semantic_search("q", wiki="nowhere")


def test_model_drift_refuses_loud(vectors, path, monkeypatch):
    values = {("embedding", "openrouter_model"): "openai/text-embedding-3-small"}
    monkeypatch.setattr(embedding, "get", lambda section, key: values.get((section, key)))

    with pytest.raises(ToolError, match="drift") as excinfo:
        read_tools.semantic_search("kestrel")
    assert isinstance(excinfo.value.__cause__, embedding.EmbeddingUnhealthy)


def test_dimension_mismatch_is_drift_not_zero(vectors, path, monkeypatch):
    monkeypatch.setattr(
        read_tools, "configured_embedder", lambda: StubEmbedder([1.0, 0.0, 0.0])
    )
    with pytest.raises(ToolError, match="dimension"):
        read_tools.semantic_search("kestrel")


def test_empty_query_rejected_at_the_boundary(vectors, path):
    with pytest.raises(ToolError, match="non-empty"):
        read_tools.semantic_search("   ")


def test_store_without_any_embedding_says_why(store, path, monkeypatch):
    monkeypatch.setattr(read_tools, "configured_embedder", lambda: StubEmbedder([1.0]))
    listing = read_tools.semantic_search("anything")

    assert listing["matches"] == [] and listing["count"] == 0
    # Every seed section is live and un-embedded, so the note must name the
    # worker rather than imply the store is empty.
    assert listing["note"] == (
        "3 live section(s) have no vector yet — the embed worker has not caught "
        "up; search again once it has"
    )


def test_pending_vectors_are_named_in_the_empty_note(vectors, path, monkeypatch):
    """Vectors exist but none in scope is a different story from no vectors:
    the note must send the agent back after the worker, not to a blank page."""
    store = vectors
    store.execute(
        "UPDATE document_content_section SET embedding = NULL, embedding_model = NULL,"
        " embedding_text = NULL"
    )
    store.commit()

    listing = read_tools.semantic_search("kestrel")
    assert listing["count"] == 0
    assert "3 live section(s) have no vector yet" in listing["note"]
    assert "worker has not caught up" in listing["note"]


def test_health_counts_drive_the_gate(vectors, path):
    health = embedding.embedding_health(vectors)
    assert health["pending"] == 1  # Alpha Progress never embedded
    assert health["stale"] == 0
    assert health["broken"] == 0
    assert health["model"] == embedding.configured_model_name()


class ExplodingEmbedder:
    """Provider failure: network down, 401, model gone — any exception the
    SDK could raise."""

    model_name = "stub-model"

    def embed(self, texts):
        raise ConnectionError("connection refused (stub)")


def test_provider_failure_is_translated_not_leaked(vectors, path, monkeypatch):
    """Raw SDK stack traces are our problem to translate: the caller gets
    our vocabulary, the original error stays chained and logged."""
    monkeypatch.setattr(read_tools, "configured_embedder", lambda: ExplodingEmbedder())

    with pytest.raises(ToolError, match="embedding the query failed") as excinfo:
        read_tools.semantic_search("kestrel")
    assert isinstance(excinfo.value.__cause__, ConnectionError)
    assert "connection refused" in str(excinfo.value)


def test_corrupt_vector_blob_is_unhealthy_not_a_crash(vectors, path):
    """A blob the array module cannot decode passes the health CHECK but
    fails at read time — translated into the doctor's vocabulary."""
    store = vectors
    section_id = _section_id(store, "Alpha Notes", 1)
    store.execute(
        "UPDATE document_content_section SET embedding = ? WHERE id = ?",
        (b"\x00\x00", section_id),  # not a multiple of 4: undecodable
    )
    store.commit()

    with pytest.raises(ToolError, match="unreadable"):
        read_tools.semantic_search("kestrel")


class NumPyStubEmbedder:
    """fastembed's real output is NumPy scalars, not Python floats."""

    model_name = "stub-model"

    def embed(self, texts):
        return [np.array([1.0, 0.0], dtype=np.float32) for _ in texts]


def test_tool_result_survives_mcp_conversion(vectors, path, monkeypatch):
    """The wire contract: convert_result is the exact step that raised
    PydanticSerializationError on numpy.float32 in the first live probe."""
    import json

    monkeypatch.setattr(read_tools, "configured_embedder", lambda: NumPyStubEmbedder())
    hits = read_tools.semantic_search("kestrel")["matches"]

    tool = read_tools.mcp._tool_manager.get_tool("semantic_search")
    converted = tool.fn_metadata.convert_result({"matches": hits, "count": len(hits)})

    json.dumps(converted.structured_content)
    assert all(type(hit["score"]) is float for hit in hits)
