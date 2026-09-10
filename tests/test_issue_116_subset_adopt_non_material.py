"""Issue #116: the subset invariant also decides disposition vs source kind.

Fixture shape derived from the sealed 128-member PANEL that failed the subset
compile with ``adopt_non_material``: a retained claim keeps disposition
``adopt`` while its only supporting packet binds a node whose ``kind`` is not
material. The frozen contract forbids that pairing, so the subset must
downgrade the claim instead of aborting the stamp.
"""

from __future__ import annotations

from typing import Any

import pytest

from research_swarm.contracts.compiler import (
    CompilationError,
    client_selected_representable_result,
    compile_shared_contract,
)
from research_swarm.contracts.shared_v1 import ledger_event_hash
from scripts.shared_research_contract import ContractValidationError
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
)
from tests.test_issue_87_contract_compiler import _inject_unbound_claims

LEAD_ARTIFACT_SHA = "1b" * 32
MATERIAL_ARTIFACT_SHA = "2c" * 32


def _panel(tmp_path: Any, *, suffix: str) -> Any:
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    f"https://example.test/{suffix}-policy",
                    "The official policy names the current pipeline architecture.",
                    source_id="official",
                    claim_id="policy",
                )
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    f"https://example.test/{suffix}-sibling",
                    "Sibling paper remains the official policy.",
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    return result


def _inject_adopt_claim(
    result: Any,
    *,
    suffix: str,
    kind: str,
) -> dict[str, str]:
    """Append a claim adopted on a single supporting packet of ``kind``."""

    owner = result.branches[0].branch_id
    source_id = f"source:{suffix}"
    claim_id = f"claim:{suffix}"
    evidence_id = f"evidence:{suffix}"
    result.sources.append(
        {
            "source_id": source_id,
            "parent_source_id": None,
            "kind": kind,
            "url": f"https://example.test/{suffix}",
            "title": f"{kind} node adopted by a retained claim",
            "publisher": "fixture publisher",
            "authority": "secondary",
            "scope": "about_the_world",
            "observed_at": "2026-09-04T00:00:00Z",
            "access_state": "retrieved",
            "artifact_ref": {
                "path": f"sources/canonical/{suffix}.txt",
                "sha256": LEAD_ARTIFACT_SHA,
            },
            "exact_gap": None,
            "branch_id": owner,
            "origin_event_id": None,
            "declared_audit_source": False,
            "declaration_kind": None,
        }
    )
    result.claims.append(
        {
            "claim_id": claim_id,
            "parent_claim_id": None,
            "text": f"Claim adopted on a {kind} node only.",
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
            "authority": "secondary",
            "scope": "about_the_world",
            "temporal_state": "current_snapshot",
            "retrieved": True,
            "source_says": True,
            "evidence_supports": True,
            "citation": {
                "source_id": source_id,
                "artifact_sha256": LEAD_ARTIFACT_SHA,
                "locator": {"line_start": 1, "line_end": 1},
                "quote": f"The {kind} node states the adopted proposition.",
            },
            "counterevidence_source_ids": [],
            "exact_gap": None,
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "adopt",
            "owner_branch_id": owner,
        }
    )
    event = {
        "event_id": f"ledger:{suffix}",
        "event_type": "append",
        "occurred_at": "2026-09-04T00:00:00Z",
        "claim_id": claim_id,
        "disposition": "adopt",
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
    return {
        "claim_id": claim_id,
        "evidence_id": evidence_id,
        "source_id": source_id,
    }


def _attach_material_packet(result: Any, *, claim_id: str, suffix: str) -> str:
    """Add a second supporting packet on ``claim_id``, bound to a material node."""

    owner = result.branches[0].branch_id
    source_id = f"source:{suffix}"
    evidence_id = f"evidence:{suffix}"
    result.sources.append(
        {
            "source_id": source_id,
            "parent_source_id": None,
            "kind": "material",
            "url": f"https://example.test/{suffix}",
            "title": "Material node supporting the same claim",
            "publisher": "fixture publisher",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "observed_at": "2026-09-04T00:00:00Z",
            "access_state": "retrieved",
            "artifact_ref": {
                "path": f"sources/canonical/{suffix}.txt",
                "sha256": MATERIAL_ARTIFACT_SHA,
            },
            "exact_gap": None,
            "branch_id": owner,
            "origin_event_id": None,
            "declared_audit_source": False,
            "declaration_kind": None,
        }
    )
    result.evidence.append(
        {
            "evidence_id": evidence_id,
            "claim_id": claim_id,
            "source_id": source_id,
            "evidence_relation": "supports",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "temporal_state": "current_snapshot",
            "retrieved": True,
            "source_says": True,
            "evidence_supports": True,
            "citation": {
                "source_id": source_id,
                "artifact_sha256": MATERIAL_ARTIFACT_SHA,
                "locator": {"line_start": 1, "line_end": 1},
                "quote": "The material node states the adopted proposition.",
            },
            "counterevidence_source_ids": [],
            "exact_gap": None,
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "adopt",
            "owner_branch_id": owner,
        }
    )
    return evidence_id


def _append_revision(
    result: Any,
    *,
    claim_id: str,
    evidence_ids: list[str],
    suffix: str,
) -> dict[str, Any]:
    previous = next(
        event
        for event in reversed(result.ledger_revisions)
        if event["claim_id"] == claim_id
    )
    event = {
        "event_id": f"ledger:{suffix}",
        "event_type": "revision",
        "occurred_at": "2026-09-04T00:01:00Z",
        "claim_id": claim_id,
        "disposition": "adopt",
        "evidence_ids": list(evidence_ids),
        "actor": "research-swarm-controller-v1",
        "rule_id": "SOURCE-FIRST-EXACT-CITATION-SEMANTIC-V1",
        "previous_event_id": previous["event_id"],
        "previous_event_hash": previous["event_hash"],
        "event_hash": "0" * 64,
        "reason": "Disposition recomputed from all host-validated evidence packets.",
    }
    event["event_hash"] = ledger_event_hash(event)
    result.ledger_revisions.append(event)
    return event


def test_subset_downgrades_adopt_bound_only_to_non_material(tmp_path: Any) -> None:
    result = _panel(tmp_path, suffix="adopt-non-material")
    _inject_unbound_claims(result, count=1)
    injected = _inject_adopt_claim(result, suffix="adopt-on-lead", kind="lead")

    with pytest.raises(CompilationError) as full:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert full.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True

    assert injected["claim_id"] not in omitted["omitted_claims"]
    assert omitted["downgraded_claims"] == [
        {
            "claim_id": injected["claim_id"],
            "reason": "adopt_non_material_downgraded",
        }
    ]
    assert any(
        "adopt_non_material_downgraded" in warning and injected["claim_id"] in warning
        for warning in subset.warnings
    )
    downgraded = next(
        event
        for event in subset.ledger_revisions
        if event["claim_id"] == injected["claim_id"]
    )
    assert downgraded["disposition"] == "followup_required"
    assert downgraded["event_hash"] == ledger_event_hash(downgraded)

    document = contract.document
    synthesis = {
        row["claim_id"]: row for row in document["synthesis"]["claims"]
    }
    assert synthesis[injected["claim_id"]]["disposition"] == "followup_required"
    followup = next(
        row
        for row in document["followups"]
        if row["claim_id"] == injected["claim_id"]
    )
    assert followup["state"] == "requested"
    assert followup["followup_id"] in document["synthesis"]["open_followup_ids"]
    assert followup["evidence_ids"] == [injected["evidence_id"]]
    assert followup["source_ids"] == [injected["source_id"]]
    assert any(
        "adopt_non_material_downgraded" in line
        for line in document["synthesis"]["limitations"]
    )
    graph = {row["source_id"]: row for row in document["source_graph"]}
    assert graph[injected["source_id"]]["kind"] == "lead"


def test_subset_keeps_adopt_bound_to_material(tmp_path: Any) -> None:
    result = _panel(tmp_path, suffix="adopt-material")
    _inject_unbound_claims(result, count=1)
    injected = _inject_adopt_claim(result, suffix="adopt-on-material", kind="material")

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    assert omitted["downgraded_claims"] == []
    assert not any(
        "adopt_non_material_downgraded" in warning for warning in subset.warnings
    )
    synthesis = {
        row["claim_id"]: row for row in contract.document["synthesis"]["claims"]
    }
    assert synthesis[injected["claim_id"]]["disposition"] == "adopt"
    assert injected["claim_id"] not in {
        row["claim_id"] for row in contract.document["followups"]
    }


def test_subset_compile_never_raises_adopt_non_material(tmp_path: Any) -> None:
    """The seventh subset code observed on the sealed 128-member PANEL."""

    result = _panel(tmp_path, suffix="adopt-non-material-codes")
    _inject_unbound_claims(result, count=1)
    for kind in ("lead", "signal", "echo", "contradictory"):
        _inject_adopt_claim(result, suffix=f"adopt-on-{kind}", kind=kind)

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    try:
        contract = compile_shared_contract(
            subset, artifact_root=tmp_path, verify_artifacts=False
        )
    except ContractValidationError as exc:  # pragma: no cover - regression guard
        pytest.fail(f"subset compile raised {exc.code}")
    assert contract.receipt["ok"] is True
    assert [row["claim_id"] for row in omitted["downgraded_claims"]] == [
        f"claim:adopt-on-{kind}" for kind in ("contradictory", "echo", "lead", "signal")
    ]


def test_subset_downgrades_every_adopt_event_in_the_chain(tmp_path: Any) -> None:
    """The schema checks every ledger event, not only the latest one."""

    result = _panel(tmp_path, suffix="adopt-non-material-chain")
    _inject_unbound_claims(result, count=1)
    injected = _inject_adopt_claim(result, suffix="adopt-chain", kind="lead")
    material_evidence_id = _attach_material_packet(
        result, claim_id=injected["claim_id"], suffix="adopt-chain-material"
    )
    _append_revision(
        result,
        claim_id=injected["claim_id"],
        evidence_ids=[injected["evidence_id"], material_evidence_id],
        suffix="adopt-chain-revision",
    )

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    assert [row["claim_id"] for row in omitted["downgraded_claims"]] == [
        injected["claim_id"]
    ]

    chain = [
        event
        for event in contract.document["ledger_events"]
        if event["claim_id"] == injected["claim_id"]
    ]
    assert [event["disposition"] for event in chain] == [
        "followup_required",
        "followup_required",
    ]
    assert all(event["event_hash"] == ledger_event_hash(event) for event in chain)
    assert chain[1]["previous_event_id"] == chain[0]["event_id"]
    assert chain[1]["previous_event_hash"] == chain[0]["event_hash"]
    assert len(
        [
            row
            for row in contract.document["followups"]
            if row["claim_id"] == injected["claim_id"]
        ]
    ) == 1
