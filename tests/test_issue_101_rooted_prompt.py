"""A rooted proposal must receive the claim-parent contract enforced at merge."""

from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.provider import TOOL_CONTRACT_NONE, _build_prompt
from tests.test_runtime_contract_policy import frozen_corpus_payload, invocation


@pytest.mark.parametrize("kind", ["web", "no_tools", "frozen", "resume"])
def test_rooted_worker_receives_parentage_contract(tmp_path: Path, kind: str) -> None:
    bound = invocation(tmp_path)
    root_id = "claim:retained-parent"
    bound = replace(bound, branch={**bound.branch, "root_claim_id": root_id})
    if kind in {"no_tools", "frozen"}:
        bound = replace(bound, tool_contract=TOOL_CONTRACT_NONE)
    if kind == "frozen":
        bound = replace(bound, frozen_corpus=frozen_corpus_payload())
    if kind == "resume":
        bound = replace(
            bound,
            resume=True,
            incomplete_retry=True,
            empty_end_turn_resume=True,
            contract_retry_code="INITIAL_PHASE_EMPTY",
        )

    prompt = _build_prompt(bound)

    assert root_id in prompt
    assert "at most one root-level claim" in prompt.lower()
    assert "parent_claim_id: null" in prompt
    assert "novel claims must name a parent_claim_id" in prompt.lower()
    assert bound.branch["root_claim_id"] == root_id


def test_unrooted_worker_does_not_receive_a_single_root_limit(tmp_path: Path) -> None:
    assert "at most one root-level claim" not in _build_prompt(invocation(tmp_path)).lower()
