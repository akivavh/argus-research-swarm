"""Issue #87: worker-gap follow-ups, subset source aliases, dual compile errors."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from research_swarm.contracts.compiler import (
    CompilationError,
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.shared_v1 import ledger_event_hash
from scripts.shared_research_contract import ContractValidationError, validate_contract
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _seal_controller_result,
    artifact,
    claim,
    output,
    source,
)

CONTRACT_V1_0_0 = "shared-research-contract.v1.0.0"
CONTRACT_V1_1_0 = "shared-research-contract.v1.1.0"
CONTRACT_V1_2_0 = "shared-research-contract.v1.2.0"


def _as_v1_0_0(document: dict[str, Any]) -> dict[str, Any]:
    """Strip v1.1.0/v1.2.0-only fields so the document is a v1.0.0 fixture.

    v1.0.0 has no way to say "no authorization ceiling was declared": its
    `authorized` is a required number. The downgrade therefore has to put a
    number back, which is exactly the expressiveness gap v1.2.0 closes.
    """

    out = deepcopy(document)
    out["schema_version"] = CONTRACT_V1_0_0
    for row in out.get("followups") or []:
        row.pop("kind", None)
        row.pop("attempt_id", None)
    for budget in _budgets(out):
        if budget["authorized"] is None:
            budget["authorized"] = budget["used"]
    for adapter in out.get("audit", {}).get("adapters") or []:
        if str(adapter.get("target_schema", "")).startswith("shared-research-contract."):
            adapter["target_schema"] = CONTRACT_V1_0_0
    intake = out.get("intake")
    if isinstance(intake, dict) and isinstance(intake.get("source_contract"), str):
        intake["source_contract"] = intake["source_contract"].replace(
            CONTRACT_V1_2_0, CONTRACT_V1_0_0
        )
    return out


def _budgets(document: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [document["router_decision"]["budget"], document["audit"]["budget"]]
    rows.extend(lane["budget"] for lane in document["lane_exchanges"])
    rows.extend(row["budget"] for row in document["followups"])
    return rows


def _two_member_clean_result(tmp_path: Any, *, suffix: str) -> Any:
    url = f"https://example.test/{suffix}-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = f"https://example.test/{suffix}-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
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
    return result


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
    assert contract.document["schema_version"] == CONTRACT_V1_2_0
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
    assert omitted["omitted_claims"] == sorted(unbound_ids)
    omitted_packet_ids = {row["evidence_id"] for row in omitted["omitted_packets"]}
    assert omitted_packet_ids == {f"evidence:unbound-book-{index}" for index in range(4)}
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


def test_v1_0_0_fixture_still_validates(tmp_path: Any) -> None:
    result = _two_member_clean_result(tmp_path, suffix="v100-fixture")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    fixture = _as_v1_0_0(contract.document)
    assert fixture["schema_version"] == CONTRACT_V1_0_0
    assert all(row.get("claim_id") for row in fixture["followups"])
    receipt = validate_contract(fixture, artifact_root=tmp_path, verify_artifacts=False)
    assert receipt["ok"] is True
    assert receipt["schema_version"] == CONTRACT_V1_0_0


def test_v1_0_0_null_claim_id_is_rejected(tmp_path: Any) -> None:
    result = _two_member_clean_result(tmp_path, suffix="v100-null-claim")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    fixture = _as_v1_0_0(contract.document)
    if fixture["followups"]:
        fixture["followups"][0]["claim_id"] = None
    else:
        fixture["followups"].append(
            {
                "followup_id": "followup:v100-null",
                "claim_id": None,
                "gap": "Need the missing primary.",
                "exact_action": "Obtain the retained primary document.",
                "decision_change": "Could change the disposition.",
                "owner_lane_id": fixture["lane_exchanges"][0]["lane_id"],
                "budget": {
                    "unit": "provider_attempts",
                    "proposed": 1,
                    "authorized": 1,
                    "used": 0,
                },
                "state": "requested",
                "evidence_ids": [],
                "source_ids": [],
            }
        )
    with pytest.raises(ContractValidationError) as captured:
        validate_contract(fixture, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "schema_validation_error"
    assert "claim_id" in captured.value.path or "null" in str(captured.value).lower()


def test_compiler_emits_the_current_version_and_validates(tmp_path: Any) -> None:
    result = _two_member_clean_result(tmp_path, suffix="compiler-current")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.document["schema_version"] == CONTRACT_V1_2_0
    assert contract.receipt["ok"] is True
    assert contract.receipt["schema_version"] == CONTRACT_V1_2_0
    receipt = validate_contract(
        contract.document, artifact_root=tmp_path, verify_artifacts=False
    )
    assert receipt["ok"] is True


def test_unknown_schema_version_is_rejected(tmp_path: Any) -> None:
    result = _two_member_clean_result(tmp_path, suffix="unknown-schema")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    document = deepcopy(contract.document)
    document["schema_version"] = "shared-research-contract.v9.9.9"
    with pytest.raises(ContractValidationError) as captured:
        validate_contract(document, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "unknown_schema_version"
