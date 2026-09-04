"""Issue #87: worker-gap follow-ups, subset source aliases, dual compile errors."""

from __future__ import annotations

from typing import Any

import pytest

from research_swarm.contracts.compiler import (
    CompilationError,
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.shared_v1 import ledger_event_hash
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _seal_controller_result,
    artifact,
    claim,
    output,
    source,
)


def _inject_unbound_claims(result: Any, count: int = 4) -> list[str]:
    owner = result.branches[0].branch_id
    claim_ids: list[str] = []
    for index in range(count):
        claim_id = f"claim:unbound-book-{index}"
        evidence_id = f"evidence:unbound-book-{index}"
        result.claims.append(
            {
                "claim_id": claim_id,
                "parent_claim_id": None,
                "text": f"Unbound book claim {index} has no retained source.",
                "claim_type": "material",
                "is_atomic": True,
                "temporal_scope": "current_snapshot",
                "owner_branch_id": owner,
            }
        )
        result.evidence.append(
            {
                "evidence_id": evidence_id,
                "claim_id": claim_id,
                "source_id": None,
                "evidence_relation": "not_observed",
                "authority": "none",
                "scope": "about_the_world",
                "temporal_state": "current_snapshot",
                "retrieved": False,
                "source_says": None,
                "evidence_supports": None,
                "citation": None,
                "counterevidence_source_ids": [],
                "exact_gap": "No retained source is bound to this claim.",
                "source_contract": "dynamic-worker-output.v1",
                "disposition": "unknown",
                "owner_branch_id": owner,
            }
        )
        event = {
            "event_id": f"ledger:unbound-book-{index}",
            "event_type": "append",
            "occurred_at": "2026-09-04T00:00:00Z",
            "claim_id": claim_id,
            "disposition": "unknown",
            "evidence_ids": [evidence_id],
            "actor": "research-swarm-controller-v1",
            "rule_id": "SOURCE-FIRST-EXACT-CITATION-SEMANTIC-V1",
            "previous_event_id": None,
            "previous_event_hash": None,
            "event_hash": "0" * 64,
            "reason": "Disposition recomputed from all host-validated evidence packets.",
        }
        event["event_hash"] = ledger_event_hash(event)
        result.ledger_revisions.append(event)
        claim_ids.append(claim_id)
    return claim_ids


def test_worker_gap_followup_emits_full_contract(tmp_path: Any) -> None:
    url = "https://example.test/worker-gap-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/worker-gap-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="worker-gap-full-contract",
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "official",
                                url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("policy", "official", quote, quote)],
                        gaps=[
                            {
                                "gap_id": "gap-piepenbrock",
                                "claim_id": None,
                                "source_ids": ["official"],
                                "cause": "Piepenbrock body not retained this hop.",
                                "exact_action": "Obtain authorized copy of Piepenbrock 2013.",
                                "decision_change": "Could change density-threshold disposition.",
                                "actionable": True,
                            }
                        ],
                    ),
                    "artifacts": [artifact("official", url, quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    sibling_quote,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )

    assert result.state == "COMPLETED"
    worker_gaps = [row for row in result.followups if row.get("claim_id") is None]
    assert len(worker_gaps) == 1
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    frozen = [
        row
        for row in contract.document["followups"]
        if row.get("kind") == "worker-gap" or row.get("claim_id") is None
    ]
    assert len(frozen) == 1
    assert frozen[0]["claim_id"] is None
    assert frozen[0]["kind"] == "worker-gap"
    assert frozen[0]["attempt_id"]
    assert frozen[0]["owner_lane_id"]


def test_representable_subset_resolves_alias_and_omits_unbound_claims(
    tmp_path: Any,
) -> None:
    url = "https://example.test/alias-retained-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/alias-retained-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="subset-alias-unbound",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(url, quote, source_id="official", claim_id="policy")
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    sibling_quote,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    assert result.state == "COMPLETED"
    retained_ids = {row["claim_id"] for row in result.claims}
    unbound_ids = _inject_unbound_claims(result, 4)
    packet = next(row for row in result.evidence if row.get("source_id"))
    canonical = str(packet["source_id"])
    ghost = "source:attempt:branch:roster:m3:1:source:wcag3:wd-20260303"
    packet["source_id"] = ghost
    citation = packet.get("citation")
    if isinstance(citation, dict) and citation.get("source_id"):
        citation["source_id"] = ghost
    result.source_aliases[ghost] = canonical
    versioned = next(row for row in result.sources if row["source_id"] != canonical)
    versioned["version_of_source_id"] = canonical

    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    assert omitted == sorted(unbound_ids)
    subset_claim_ids = {row["claim_id"] for row in subset.claims}
    assert subset_claim_ids == retained_ids
    assert ghost not in {row.get("source_id") for row in subset.evidence}
    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    graph_ids = {row["source_id"] for row in contract.document["source_graph"]}
    for packet in contract.document["evidence_packets"]:
        assert packet["source_id"] in graph_ids
        citation = packet.get("citation")
        if isinstance(citation, dict) and citation.get("source_id"):
            assert citation["source_id"] in graph_ids
            assert citation["source_id"] == packet["source_id"]
    assert ghost not in graph_ids
    assert canonical in graph_ids
    assert {row["claim_id"] for row in contract.document["claims"]} == retained_ids


def test_dual_compile_failure_names_both_errors_on_receipt_and_report(
    tmp_path: Any,
) -> None:
    url = "https://example.test/dual-fail-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/dual-fail-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="dual-compile-failure",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(url, quote, source_id="official", claim_id="policy")
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    sibling_quote,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    _inject_unbound_claims(result, 1)
    looped = result.sources[0]
    looped["parent_source_id"] = looped["source_id"]
    # Seal indexes retained files against the catalog archive, not the
    # controller RetentionStore. The dual-error path is compile-time.
    result.retained_artifacts.clear()

    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "COMPLETED"
    assert receipt["contract_emitted"] is False
    fallback = receipt["contract_fallback_error"]
    blob = str(fallback)
    assert "UNBOUND_CLAIM_NOT_REPRESENTABLE" in blob
    assert "source_graph_cycle" in blob
    assert "UNBOUND_CLAIM_NOT_REPRESENTABLE" in report
    assert "source_graph_cycle" in report
    sealed = terminal.result if isinstance(terminal.result, dict) else {}
    warnings = " ".join(str(row) for row in (sealed.get("warnings") or []))
    assert "UNBOUND_CLAIM_NOT_REPRESENTABLE" in warnings
    assert "source_graph_cycle" in warnings
    assert "Frozen contract not emitted" in warnings
