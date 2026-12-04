"""The initialize `instructions` string is an agent's only onboarding when it
was handed the URL and not the repo — pin its substance so it can't regress
to None or lose the load-bearing phrases. Source of truth: README "For
agents" section (see INSTRUCTIONS in openmind.tools).
"""

from __future__ import annotations

from openmind.tools import INSTRUCTIONS, mcp


def test_instructions_present():
    assert mcp.instructions
    assert mcp.instructions == INSTRUCTIONS


def test_instructions_carry_the_contract():
    lowered = INSTRUCTIONS.lower()
    # what it is — knowledge vault, not just a wiki
    assert "knowledge base" in lowered
    # what it is not — session + daily memory still belong to the client's
    # own system and must never be cleared or superseded
    assert "does not replace" in lowered
    assert "session memory" in lowered
    assert "daily" in lowered
    assert "keep using" in lowered
    # the trigger phrase an agent must recognise
    assert "open mind" in lowered
    # how to start using it
    assert "list_wikis" in INSTRUCTIONS
