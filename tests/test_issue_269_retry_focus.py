"""Retry tool selection sees both the client mission and the lens focus."""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from research_swarm.controller import ResearchController, retry_search_tool


@pytest.mark.parametrize("allowed", [None, frozenset({"WebSearch", "WebFetch", "XSearch"})])
def test_generic_mission_with_x_focus_selects_xsearch(allowed: frozenset[str] | None) -> None:
    mission = "Assess practices from primary sources."
    focus = "X discovery first, then verify original documentation."
    binding = {"mission": mission, "focus": focus}
    result = SimpleNamespace(roster_bindings={"branch:roster:tips": binding})
    branch = SimpleNamespace(branch_id="branch:roster:tips", objective="Fallback objective.")
    before = deepcopy(binding)

    context = ResearchController._member_mission(None, result, branch)

    assert retry_search_tool(allowed, context, ["current workflow evidence"]) == "XSearch"
    assert context.startswith(mission)
    assert focus in context
    assert binding == before


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ({"mission": "Read official docs."}, "Read official docs."),
        ({"focus": "X discovery"}, "X discovery"),
        ({}, "Fallback objective."),
    ],
)
def test_context_fallbacks_remain_compatible(binding: dict, expected: str) -> None:
    result = SimpleNamespace(roster_bindings={"branch:roster:tips": binding})
    branch = SimpleNamespace(branch_id="branch:roster:tips", objective="Fallback objective.")
    assert ResearchController._member_mission(None, result, branch) == expected

