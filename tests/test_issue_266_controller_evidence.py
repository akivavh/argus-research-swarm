"""Canonical support links reach branch prompt projection after source deduplication."""

from research_swarm.controller import (
    ControllerResult,
    DynamicAttempt,
    DynamicBranch,
    ResearchController,
)
from research_swarm.provider import ScriptedProvider
from tests.test_dynamic_controller import request


def test_branch_invocation_carries_canonical_support_links() -> None:
    parent = "branch:roster:parent"
    branch = DynamicBranch(
        branch_id="branch:proposal:followup",
        parent_branch_id=parent,
        capability="SOURCE_TRACE",
        objective="Verify the parent finding.",
        root_claim_id="claim:parent",
        proposed_by="attempt:parent:1",
    )
    attempt = DynamicAttempt(
        "attempt:followup:1", branch.branch_id, "00000000-0000-4000-8000-000000000266"
    )
    evidence = {
        "evidence_id": "evidence:parent",
        "claim_id": "claim:parent",
        "source_id": "source:deduplicated-peer",
    }
    result = ControllerResult(
        run_id="run:prompt-evidence",
        request=request(),
        route_mode="PANEL",
        branches=[branch],
        attempts=[attempt],
        claims=[{"claim_id": "claim:parent", "owner_branch_id": parent}],
        sources=[{"source_id": "source:deduplicated-peer", "branch_id": "branch:roster:peer"}],
        evidence=[evidence],
    )
    controller = ResearchController(ScriptedProvider({}))

    invocation = controller._build_provider_invocation(result, branch, attempt)

    assert invocation.known_evidence == (evidence,)
    assert "source_id" not in invocation.known_claims[0]
