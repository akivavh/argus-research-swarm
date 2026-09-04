"""Issue #98: representable subset omits worker-minted unresolvable source ids."""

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
)
from tests.test_issue_87_contract_compiler import _inject_unbound_claims

MINTED_SOURCE_ID = "source:apcacontrast.com-calc"


def _append_ledger_event(result: Any, *, claim_id: str, evidence_id: str, suffix: str) -> None:
    event = {
        "event_id": f"ledger:{suffix}",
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


def _inject_minted_source_claim(
    result: Any,
    *,
    source_id: str = MINTED_SOURCE_ID,
) -> tuple[str, str, str]:
    owner = result.branches[0].branch_id
    claim_id = "claim:minted-apca"
    evidence_id = "evidence:minted-apca"
    followup_id = "followup:minted-apca"
    result.claims.append(
        {
            "claim_id": claim_id,
            "parent_claim_id": None,
            "text": "Contrast calculator names a ratio that never bound a source node.",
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
            "source_id": source_id,
            "evidence_relation": "supports",
            "authority": "none",
            "scope": "about_the_world",
            "temporal_state": "current_snapshot",
            "retrieved": False,
            "source_says": None,
            "evidence_supports": None,
            "citation": {"source_id": source_id},
            "counterevidence_source_ids": [],
            "exact_gap": "Worker minted a source id that is not a registered node.",
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "unknown",
            "owner_branch_id": owner,
        }
    )
    _append_ledger_event(
        result, claim_id=claim_id, evidence_id=evidence_id, suffix="minted-apca"
    )
    result.followups.append(
        {
            "followup_id": followup_id,
            "claim_id": claim_id,
            "gap": "Need the registered source node for the contrast calculator.",
            "exact_action": "Bind the calculator page to a registered source id.",
            "decision_change": "Could change the contrast-ratio disposition.",
            "owner_branch_id": owner,
            "state": "requested",
            "evidence_ids": [evidence_id],
            "source_ids": [source_id],
        }
    )
    return claim_id, evidence_id, followup_id


def _panel_with_minted_alias_and_null(
    tmp_path: Any, *, suffix: str
) -> tuple[Any, dict[str, Any]]:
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
    packet = next(row for row in result.evidence if row.get("source_id"))
    canonical = str(packet["source_id"])
    ghost = "source:attempt:branch:roster:m3:1:source:wcag3:wd-20260303"
    packet["source_id"] = ghost
    citation = packet.get("citation")
    if isinstance(citation, dict) and citation.get("source_id"):
        citation["source_id"] = ghost
    result.source_aliases[ghost] = canonical
    minted_claim_id, minted_evidence_id, minted_followup_id = _inject_minted_source_claim(
        result
    )
    unbound_ids = _inject_unbound_claims(result, 1)
    meta = {
        "canonical": canonical,
        "ghost": ghost,
        "minted_claim_id": minted_claim_id,
        "minted_evidence_id": minted_evidence_id,
        "minted_followup_id": minted_followup_id,
        "unbound_ids": unbound_ids,
        "retained_before": {
            row["claim_id"]
            for row in result.claims
            if row["claim_id"] not in {minted_claim_id, *unbound_ids}
        },
    }
    return result, meta


def test_subset_omits_minted_id_with_alias_and_null_together(tmp_path: Any) -> None:
    result, meta = _panel_with_minted_alias_and_null(tmp_path, suffix="subset-minted-mix")
    retained_ids = meta["retained_before"]

    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    assert isinstance(omitted, dict)
    assert meta["minted_claim_id"] in omitted["omitted_claims"]
    assert meta["unbound_ids"][0] in omitted["omitted_claims"]
    packet_ids = {row["evidence_id"] for row in omitted["omitted_packets"]}
    assert meta["minted_evidence_id"] in packet_ids
    minted_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["evidence_id"] == meta["minted_evidence_id"]
    )
    assert minted_row["source_id"] == MINTED_SOURCE_ID
    null_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["claim_id"] == meta["unbound_ids"][0]
    )
    assert null_row["source_id"] is None

    subset_claim_ids = {row["claim_id"] for row in subset.claims}
    assert subset_claim_ids == retained_ids
    assert meta["minted_claim_id"] not in subset_claim_ids
    assert meta["minted_followup_id"] not in {
        row.get("followup_id") for row in subset.followups
    }
    assert MINTED_SOURCE_ID not in {row.get("source_id") for row in subset.evidence}
    assert meta["ghost"] not in {row.get("source_id") for row in subset.evidence}

    registered = {row["source_id"] for row in subset.sources}
    for packet in subset.evidence:
        assert packet["source_id"] in registered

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
    assert MINTED_SOURCE_ID not in graph_ids
    assert meta["ghost"] not in graph_ids
    assert meta["canonical"] in graph_ids
    assert {row["claim_id"] for row in contract.document["claims"]} == retained_ids
    assert meta["minted_followup_id"] not in {
        row.get("followup_id") for row in contract.document["followups"]
    }


def test_subset_seal_lists_omitted_ids_on_warning_and_receipt(tmp_path: Any) -> None:
    result, meta = _panel_with_minted_alias_and_null(tmp_path, suffix="subset-minted-seal")
    # Seal indexes retained files against the catalog archive, not the
    # controller RetentionStore. This path asserts omission bookkeeping.
    result.retained_artifacts.clear()

    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "COMPLETED"
    assert meta["minted_claim_id"] in receipt["omitted_claims"]
    assert meta["unbound_ids"][0] in receipt["omitted_claims"]
    packet_ids = {row["evidence_id"] for row in receipt["omitted_packets"]}
    assert meta["minted_evidence_id"] in packet_ids
    minted_row = next(
        row
        for row in receipt["omitted_packets"]
        if row["evidence_id"] == meta["minted_evidence_id"]
    )
    assert minted_row["source_id"] == MINTED_SOURCE_ID
    sealed = terminal.result if isinstance(terminal.result, dict) else {}
    warnings = " ".join(str(row) for row in (sealed.get("warnings") or []))
    assert "omitted_claims" in warnings
    assert meta["minted_claim_id"] in warnings
    assert "omitted_packets" in warnings
    assert meta["minted_evidence_id"] in warnings or MINTED_SOURCE_ID in warnings
    assert MINTED_SOURCE_ID in report or meta["minted_claim_id"] in report
