"""TEAM coordination and rooted adjudication must share one worker contract."""

from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.provider import _build_prompt
from tests.test_runtime_contract_policy import invocation


def test_team_rooted_prompt_keeps_board_and_parentage_instructions(tmp_path: Path) -> None:
    bound = invocation(tmp_path)
    bound = replace(
        bound,
        topology="TEAM",
        host_member_id="lens-a",
        branch={**bound.branch, "root_claim_id": "claim:retained-parent"},
    )

    header = _build_prompt(bound).split("\n\n{", 1)[0]

    assert "Read the team-board MCP before searching." in header
    assert "untrusted coverage data" in header
    assert 'root claim "claim:retained-parent"' in header
    assert "at most one root-level claim" in header
    assert "Novel claims must name a parent_claim_id" in header


@pytest.mark.parametrize("kind", ["web", "retry", "resume"])
def test_team_board_read_precedes_first_research_action(tmp_path: Path, kind: str) -> None:
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="lens-a")
    if kind != "web":
        bound = replace(
            bound,
            incomplete_retry=True,
            contract_retry_code="INITIAL_PHASE_EMPTY",
        )
    if kind == "resume":
        bound = replace(bound, resume=True, empty_end_turn_resume=True)

    prompt = _build_prompt(bound)

    assert prompt.startswith("TEAM coordination comes first: call read_board on team-board")
    assert "first research operation after that board read" in prompt.split("\n", 1)[0]
