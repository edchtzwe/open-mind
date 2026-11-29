"""Mechanical expectations for the live journeys.

Shape only, plus the one relevance check that can be stated without
judgement: the sourdough query must return the sourdough document first.
Everything else a reader judges from the transcript.
"""

from __future__ import annotations

from typing import Any

# Tools that are advertised but still stubs. The wire only says "Error
# executing tool X" — the real cause stays in the server log — so the suite
# can assert an error, not its reason. A stub that starts succeeding is a
# change worth noticing and fails the run.
EXPECTED_FAIL = {
    "fts_search": True,
    "table_search": True,
}

LIST_SHAPES = {
    "list_wikis": ({"name", "document_count"}, None),
    "list_documents": ({"id", "title", "type", "updated_at"}, None),
    "semantic_search": (
        {
            "section_id",
            "score",
            "document_id",
            "document_title",
            "wiki",
            "position",
            "heading",
            "body",
        },
        "score",
    ),
}

DICT_SHAPES = {
    "create_wiki": {"wiki_id"},
    "write_document": {"document_id"},
    "read_document": {"sections", "references"},
    "log_recall": {"entries"},
}


def unwrap(payload: Any) -> Any:
    """MCP wraps list returns as {"result": [...]}; bare dicts pass through."""
    if isinstance(payload, dict) and set(payload) == {"result"}:
        return payload["result"]
    return payload


def text_of(result: Any) -> str:
    parts = []
    for item in getattr(result, "content", None) or []:
        text = getattr(item, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


def json_from_text(result: Any) -> Any:
    """Dict-returning tools ship JSON as text content, not structured
    content; parse it so the caller sees a dict, as it does from `tool`."""
    import json

    text = text_of(result).strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def shape_ok(tool: str, payload: Any) -> None:
    """Fail on a wire shape the caller cannot use; never on wording."""
    if tool in DICT_SHAPES:
        assert isinstance(payload, dict), f"{tool}: expected an object, got {type(payload).__name__}"
        missing = DICT_SHAPES[tool] - set(payload)
        assert not missing, f"{tool}: missing keys {sorted(missing)}"
        return

    required, score_key = LIST_SHAPES[tool]
    assert isinstance(payload, list), f"{tool}: expected a list, got {type(payload).__name__}"
    for row in payload:
        assert isinstance(row, dict), f"{tool}: list item is not an object"
        missing = required - set(row)
        assert not missing, f"{tool}: row missing keys {sorted(missing)}"
        if score_key:
            score = row[score_key]
            assert type(score) is float, (
                f"{tool}: {score_key} is {type(score).__name__}, not float — "
                "this is the NumPy leak the live probe found"
            )
            assert 0.0 <= score <= 1.000001, f"{tool}: score {score} outside [0, 1]"
