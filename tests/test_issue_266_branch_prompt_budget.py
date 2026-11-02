"""Branch and parent-repair prompts carry their own ledger, not every lens's."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from research_swarm.local_sources import MAX_WORKER_PROMPT_BYTES
from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    ProviderInvocation,
    _build_prompt,
    physical_attempt_slug,
)
from tests.test_issue_235_retry_prompt_budget import _ledger, _payload
from tests.test_runtime_contract_policy import catalog_result, invocation


PARENT = "branch:roster:parent"
PEER = "branch:roster:peer"


def _context(tmp_path: Path, *, proposal: bool) -> ProviderInvocation:
    base = invocation(tmp_path)
    branch = {
        **base.branch,
        "branch_id": "branch:proposal:followup" if proposal else PARENT,
        "parent_branch_id": PARENT if proposal else "branch:roster-root",
        "source_ids": ["source:own"],
        "root_claim_id": "claim:own",
    }
    if proposal:
        branch["proposed_by"] = "attempt:branch:roster:parent:1"
    return replace(
        base,
        branch=branch,
        known_sources=(
            {"source_id": "source:peer", "branch_id": PEER, "title": "UNRELATED_PEER"},
            {
                "source_id": "source:own",
                "branch_id": PARENT,
                "parent_source_id": "source:ancestor",
            },
            {"source_id": "source:ancestor", "branch_id": PEER},
        ),
        known_claims=(
            {"claim_id": "claim:peer", "owner_branch_id": PEER, "text": "UNRELATED_PEER"},
            {"claim_id": "claim:own", "owner_branch_id": PARENT, "text": "Retained parent finding."},
        ),
        current_dispositions=(
            {"claim_id": "claim:peer", "disposition": "unknown", "reason": "UNRELATED_PEER"},
            {"claim_id": "claim:own", "disposition": "followup_required"},
        ),
    )


@pytest.mark.parametrize("proposal", [True, False])
def test_proposal_and_source_parent_repair_exclude_peer_ledger(
    tmp_path: Path, proposal: bool
) -> None:
    bound = _context(tmp_path, proposal=proposal)
    if not proposal:
        bound = replace(
            bound,
            incomplete_retry=True,
            contract_retry_code="SOURCE_PARENT_MISSING",
            retry_instruction="Emit sources whose parents exist in this JSON or the run ledger.",
        )

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert "UNRELATED_PEER" not in prompt
    assert {row["source_id"] for row in body["known_sources"]} == {
        "source:own", "source:ancestor"
    }
    assert [row["claim_id"] for row in body["known_claims"]] == ["claim:own"]
    assert [row["claim_id"] for row in body["current_dispositions"]] == ["claim:own"]
    assert body["prompt_scope"]["lens_branch_id"] == PARENT
    assert body["prompt_scope"]["before_counts"]["known_claims"] == 2
    assert body["prompt_scope"]["after_counts"]["known_claims"] == 1
    assert body["request"]["question"] == bound.request["question"]
    assert body["branch"]["objective"] == bound.branch["objective"]
    # Filtering is a worker projection, never a mutation of the retained ledger.
    assert len(bound.known_claims) == 2


def test_initial_lens_still_receives_its_normal_context(tmp_path: Path) -> None:
    bound = _context(tmp_path, proposal=False)

    prompt = _build_prompt(bound)

    assert "UNRELATED_PEER" in prompt
    assert len(_payload(prompt)["known_claims"]) == 2
    assert "prompt_scope" not in _payload(prompt)


def test_scope_keeps_explicit_claim_ancestry_and_request_seeds(tmp_path: Path) -> None:
    bound = _context(tmp_path, proposal=True)
    bound = replace(
        bound,
        request={**bound.request, "seed_urls": ["https://example.invalid/assigned"]},
        branch={**bound.branch, "root_claim_id": "claim:requested-root"},
        known_sources=bound.known_sources + (
            {"source_id": "source:unused", "branch_id": PEER, "url": "https://example.invalid/assigned"},
        ),
        known_claims=(
            {"claim_id": "claim:own", "owner_branch_id": PARENT, "parent_claim_id": "claim:ancestor"},
            {"claim_id": "claim:ancestor", "owner_branch_id": PEER},
            {"claim_id": "claim:requested-root", "owner_branch_id": PEER},
            {"claim_id": "claim:unused", "owner_branch_id": PEER},
        ),
        current_dispositions=tuple(
            {"claim_id": claim_id, "disposition": "unknown"}
            for claim_id in ("claim:own", "claim:ancestor", "claim:requested-root", "claim:unused")
        ),
    )

    body = _payload(_build_prompt(bound))

    assert {row["claim_id"] for row in body["known_claims"]} == {
        "claim:own", "claim:ancestor", "claim:requested-root"
    }
    assert {row["claim_id"] for row in body["current_dispositions"]} == {
        "claim:own", "claim:ancestor", "claim:requested-root"
    }
    assert "source:unused" not in {row["source_id"] for row in body["known_sources"]}
    # A peer having fetched a seed must not remove that seed from this mission.
    assert body["request"]["seed_urls"] == ["https://example.invalid/assigned"]


def test_proposal_with_an_oversized_parent_ledger_reuses_the_recorded_trim(
    tmp_path: Path,
) -> None:
    bound = _context(tmp_path, proposal=True)
    claims, sources, dispositions = _ledger(4_000)
    bound = replace(
        bound,
        known_claims=tuple({**row, "owner_branch_id": PARENT} for row in claims),
        known_sources=tuple({**row, "branch_id": PARENT} for row in sources),
        current_dispositions=dispositions,
    )

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert len(prompt.encode("utf-8")) <= MAX_WORKER_PROMPT_BYTES
    assert body["branch"]["objective"] == bound.branch["objective"]
    assert body["request"]["deliverable"] == bound.request["deliverable"]
    assert body["prompt_trim"]["limit_bytes"] == MAX_WORKER_PROMPT_BYTES
    assert any(
        row["before_count"] > row["after_count"]
        for row in body["prompt_trim"]["sections"]
    )


def test_irreducible_proposal_records_the_budget_error_without_launching_cli(
    tmp_path: Path,
) -> None:
    bound = _context(tmp_path, proposal=True)
    bound = replace(
        bound,
        request={**bound.request, "question": "q" * (MAX_WORKER_PROMPT_BYTES + 50_000)},
    )

    def runner(_command: list[str], **_kwargs: Any) -> None:
        raise AssertionError("An oversized proposal must not launch a worker")

    def catalog(command: list[str], **_kwargs: Any):
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)

    assert captured.value.code == "PROMPT_EXCEEDS_PROVIDER_BUDGET"
    attempt = tmp_path / physical_attempt_slug(bound.attempt_id)
    manifest = json.loads((attempt / "prompt-sections.v1.json").read_text(encoding="utf-8"))
    assert manifest["sections"] == captured.value.details["sections"]
    assert (attempt / "prompt.md").is_file()
    assert not (attempt / "command.json").exists()
