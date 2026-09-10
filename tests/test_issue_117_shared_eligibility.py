"""Issue #117: one eligibility rule for merge, ledger, subset and metrics.

Anything the frozen validator would reject as adopt must become
followup_required (or lose the ineligible evidence_id) before compile.
"""

from __future__ import annotations

from typing import Any

from research_swarm.contracts.compiler import (
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.shared_v1 import ContractValidationError, ledger_event_hash
from research_swarm.controller import append_ledger_revision
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_dynamic_controller import artifact, claim, output, source
from tests.test_issue_100_subset_invariant import (
    test_subset_mixed_five_variants_compiles_without_exception as _five_variants,
)
from tests.test_issue_116_subset_adopt_non_material import (
    _inject_adopt_claim,
    _inject_unbound_claims,
    _panel,
)


def _latest_event(result: Any, claim_id: str) -> dict[str, Any]:
    return next(
        event
        for event in reversed(result.ledger_revisions)
        if event["claim_id"] == claim_id
    )


def _claim_packets(result: Any, claim_id: str) -> list[dict[str, Any]]:
    return [row for row in result.evidence if row.get("claim_id") == claim_id]


def _contradictory_envelope(
    url: str,
    quote: str,
    *,
    source_id: str,
    claim_id: str,
) -> dict[str, Any]:
    return {
        "output": output(
            sources=[
                source(
                    source_id,
                    url,
                    kind="contradictory",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim(claim_id, source_id, quote, quote)],
        ),
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def _historical_unknown_envelope(
    url: str,
    quote: str,
    *,
    source_id: str,
    claim_id: str,
) -> dict[str, Any]:
    row = claim(claim_id, source_id, quote, quote)
    row["temporal_state"] = "historical_unknown"
    return {
        "output": output(
            sources=[
                source(
                    source_id,
                    url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[row],
        ),
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def test_merge_marks_contradictory_support_followup(tmp_path: Any) -> None:
    quote = "The contradictory node states the adopted proposition."
    sibling = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="elig-contradictory-merge",
        script={
            "branch:roster:librarian": [
                _contradictory_envelope(
                    "https://example.test/elig-contradictory",
                    quote,
                    source_id="contra",
                    claim_id="contra-claim",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/elig-contradictory-sibling",
                    sibling,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    packet = next(
        row
        for row in result.evidence
        if "contra-claim" in str(row.get("claim_id"))
    )
    claim_id = str(packet["claim_id"])
    assert packet["disposition"] != "adopt"
    assert _latest_event(result, claim_id)["disposition"] == "followup_required"
    assert any(item.get("claim_id") == claim_id for item in result.followups)
    compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)


def test_merge_marks_historical_unknown_followup(tmp_path: Any) -> None:
    quote = "The official policy names the current pipeline architecture."
    sibling = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="elig-historical-unknown-merge",
        script={
            "branch:roster:librarian": [
                _historical_unknown_envelope(
                    "https://example.test/elig-historical",
                    quote,
                    source_id="official",
                    claim_id="policy",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/elig-historical-sibling",
                    sibling,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    packet = next(
        row
        for row in result.evidence
        if row.get("temporal_state") == "historical_unknown"
    )
    claim_id = str(packet["claim_id"])
    assert packet["disposition"] != "adopt"
    assert _latest_event(result, claim_id)["disposition"] == "followup_required"
    compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)


def test_ledger_mixed_valid_invalid_strips_refs_keeps_adopt(tmp_path: Any) -> None:
    """Same claim, one material packet and one contradictory packet.

    Claim ids are namespaced per attempt, so the second packet is attached on
    the merged claim the way a later host-validated packet would be.
    """

    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="elig-mixed-ledger",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.test/elig-mixed-official",
                    "The official policy names the current pipeline architecture.",
                    source_id="official",
                    claim_id="policy",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/elig-mixed-sibling",
                    "Sibling paper remains the official policy.",
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    policy_id = next(
        str(row["claim_id"])
        for row in result.claims
        if "policy" in str(row.get("claim_id")) and "sibling" not in str(row.get("claim_id"))
    )
    owner = result.branches[0].branch_id
    contra_source = "source:elig-mixed-contra"
    contra_evidence = "evidence:elig-mixed-contra"
    result.sources.append(
        {
            "source_id": contra_source,
            "parent_source_id": None,
            "kind": "contradictory",
            "url": "https://example.test/elig-mixed-contra",
            "title": "contradictory node",
            "publisher": "fixture publisher",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "observed_at": "2026-09-04T00:00:00Z",
            "access_state": "retrieved",
            "artifact_ref": {"path": "sources/canonical/contra.txt", "sha256": "ab" * 32},
            "exact_gap": None,
            "branch_id": owner,
            "origin_event_id": None,
            "declared_audit_source": False,
            "declaration_kind": None,
        }
    )
    result.evidence.append(
        {
            "evidence_id": contra_evidence,
            "claim_id": policy_id,
            "source_id": contra_source,
            "evidence_relation": "supports",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "temporal_state": "current_snapshot",
            "retrieved": True,
            "source_says": True,
            "evidence_supports": True,
            "citation": {
                "source_id": contra_source,
                "artifact_sha256": "ab" * 32,
                "locator": {"line_start": 1, "line_end": 1},
                "quote": "A contradictory node restates the same policy.",
            },
            "counterevidence_source_ids": [],
            "exact_gap": None,
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "adopt",
            "owner_branch_id": owner,
        }
    )
    append_ledger_revision(result, policy_id)
    packets = _claim_packets(result, policy_id)
    assert len(packets) == 2
    event = _latest_event(result, policy_id)
    assert event["disposition"] == "adopt"
    assert contra_evidence not in event["evidence_ids"]
    assert contra_evidence in {row["evidence_id"] for row in packets}
    compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)


def test_subset_historical_unknown_downgrades_injected_ledger(tmp_path: Any) -> None:
    result = _panel(tmp_path, suffix="elig-historical-subset")
    _inject_unbound_claims(result, count=1)
    injected = _inject_adopt_claim(
        result, suffix="adopt-historical", kind="material"
    )
    packet = next(
        row
        for row in result.evidence
        if row["evidence_id"] == injected["evidence_id"]
    )
    packet["temporal_state"] = "historical_unknown"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    try:
        contract = compile_shared_contract(
            subset, artifact_root=tmp_path, verify_artifacts=False
        )
    except ContractValidationError as exc:
        raise AssertionError(f"subset compile raised {exc.code}") from exc
    assert contract.receipt["ok"] is True
    assert injected["claim_id"] not in omitted["omitted_claims"]
    reasons = {row["reason"] for row in omitted["downgraded_claims"]}
    assert "adopt_incomplete_evidence_downgraded" in reasons
    latest = next(
        event
        for event in reversed(subset.ledger_revisions)
        if event["claim_id"] == injected["claim_id"]
    )
    assert latest["disposition"] == "followup_required"


def test_subset_dropped_packet_does_not_leave_dangling_ledger_refs(
    tmp_path: Any,
) -> None:
    result = _panel(tmp_path, suffix="elig-dangling-subset")
    _inject_unbound_claims(result, count=1)
    injected = _inject_adopt_claim(result, suffix="adopt-keep", kind="material")
    ghost_id = "evidence:ghost-dropped"
    keep_event = next(
        event
        for event in result.ledger_revisions
        if event["claim_id"] == injected["claim_id"]
    )
    keep_event["evidence_ids"] = [injected["evidence_id"], ghost_id]
    keep_event["event_hash"] = ledger_event_hash(keep_event)

    subset, _omitted = client_selected_representable_result(result)
    assert subset is not None
    for event in subset.ledger_revisions:
        remaining = {row["evidence_id"] for row in subset.evidence}
        assert set(event["evidence_ids"]) <= remaining
    compile_shared_contract(subset, artifact_root=tmp_path, verify_artifacts=False)


def test_five_variant_fixture_still_compiles(tmp_path: Any) -> None:
    _five_variants(tmp_path)


def test_metrics_do_not_count_ineligible_adopt_as_published_adopt(
    tmp_path: Any,
) -> None:
    quote = "The contradictory node states the adopted proposition."
    sibling = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="elig-metrics",
        script={
            "branch:roster:librarian": [
                _contradictory_envelope(
                    "https://example.test/elig-metrics-contra",
                    quote,
                    source_id="contra",
                    claim_id="contra-claim",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    "https://example.test/elig-metrics-sibling",
                    sibling,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    from research_swarm.source_origin import with_published_claim_contributions

    contra_id = next(
        str(row["claim_id"])
        for row in result.claims
        if "contra-claim" in str(row.get("claim_id"))
    )
    published_claims = [
        {
            "claim_id": row["claim_id"],
            "disposition": _latest_event(result, str(row["claim_id"]))["disposition"],
        }
        for row in result.claims
    ]
    summary = with_published_claim_contributions(
        {"web": {"supporting_claims": 0, "contradicting_claims": 0}},
        claims=published_claims,
        evidence=result.evidence,
        sources=result.sources,
    )
    assert _latest_event(result, contra_id)["disposition"] != "adopt"
    assert summary["claims_basis"] == "published_contract"
