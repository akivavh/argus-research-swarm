"""Issue #247: general presets must not seed another topic's example queries."""

from __future__ import annotations

from pathlib import Path

import pytest

from research_swarm.client_catalog import ClientCatalog

QUESTION = (
    "Which public rules decide whether an AI agent may play a ranked "
    "card-game match, and what did players report about that?"
)
QUESTION_MARK = "card-game"

# Frozen example queries that used to ship inside starter_queries.
_EXAMPLE_MARKERS = (
    "MCP registry",
    "modelcontextprotocol",
    "PyPI",
    "server.json",
    "Grok Build",
    "Grok CLI",
    "grok mcp",
    "uv tool",
    "pipx",
    "publishing flow",
    "registry docs",
    "Python MCP",
    "installer",
)

_GENERAL = {
    "source-first-question": {
        "as_of": "2026-10-14",
        "scope": "ranked matches only",
    },
    "capability-audit": {
        "tool": "Tabletop Simulator",
        "current_usage": "solo hotseat",
        "as_of": "2026-10-14",
    },
    "option-comparison": {
        "options": "Dragon Shield and Ultimate Guard",
        "purpose": "store a sleeved deck",
        "as_of": "2026-10-14",
    },
}


def _assert_no_example_domain(text: str) -> None:
    folded = text.casefold()
    for marker in _EXAMPLE_MARKERS:
        assert marker.casefold() not in folded


def _expand(tmp_path: Path, preset_id: str, owner_inputs: dict[str, str]):
    catalog = ClientCatalog(tmp_path / "archive")
    expanded = catalog.expand_preset(
        preset_id,
        question=QUESTION,
        owner_inputs=owner_inputs,
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
    )
    assert expanded["missing_owner_inputs"] == []
    return catalog, expanded


@pytest.mark.parametrize("preset_id", list(_GENERAL))
def test_general_preset_expansion_uses_the_question_not_example_queries(
    tmp_path: Path, preset_id: str
) -> None:
    owner_inputs = _GENERAL[preset_id]
    catalog, expanded = _expand(tmp_path, preset_id, owner_inputs)
    preset = catalog.get_preset(preset_id)["preset"]
    for member in preset["members"]:
        seeds = member["starter_queries"]
        assert seeds
        assert all("{question}" in query for query in seeds)
        _assert_no_example_domain(
            " ".join([member["mission"], member["focus"], *seeds])
        )
    roster_queries: list[str] = []
    for member in expanded["roster"]["members"]:
        queries = member["starter_queries"]
        assert queries
        joined = " ".join(queries)
        roster_queries.append(joined)
        assert QUESTION_MARK in joined
        assert "{" not in joined
        _assert_no_example_domain(
            " ".join([member.get("mission", ""), member.get("focus", ""), joined])
        )
    combined = " ".join(roster_queries)
    for value in owner_inputs.values():
        assert value in combined


def test_missing_optional_owner_input_is_omitted_from_the_seed(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    expanded = catalog.expand_preset(
        "source-first-question",
        question=QUESTION,
        owner_inputs={"as_of": "2026-10-14"},
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
    )
    assert expanded["missing_owner_inputs"] == []
    for member in expanded["roster"]["members"]:
        joined = " ".join(member["starter_queries"])
        assert QUESTION_MARK in joined
        assert "2026-10-14" in joined
        assert "{" not in joined
        assert "ranked matches only" not in joined
        _assert_no_example_domain(joined)
