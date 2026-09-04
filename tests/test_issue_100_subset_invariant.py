"""Issue #100: subset builder prunes by invariant, rebinds drifted citation shas."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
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
    _seal_controller_result,
    artifact,
    claim,
    output,
    source,
)
from tests.test_issue_87_contract_compiler import _inject_unbound_claims
from tests.test_issue_98_subset_unknown_source import (
    MINTED_SOURCE_ID,
    _inject_minted_source_claim,
)

MISSING_SHA = "f" * 64
UNRETAINED_PRIOR_FIXTURE = (
    Path(__file__).parent / "fixtures" / "issue100_prior_source_unretained.json"
)
THIS_RUN_UNRETAINED_ID = "source:attempt:branch:roster:m2:1:source:unretained-empty"


def _load_unretained_prior_sources() -> list[dict[str, Any]]:
    payload = json.loads(UNRETAINED_PRIOR_FIXTURE.read_text(encoding="utf-8"))
    return [dict(row) for row in payload["sources"]]


def _inject_unretained_prior_sources(
    result: Any, *, cite: bool = True
) -> dict[str, Any]:
    rows = _load_unretained_prior_sources()
    assert len(rows) >= 2
    result.sources.extend(deepcopy(rows))
    cited = rows[0]
    uncited = rows[1]
    meta: dict[str, Any] = {
        "cited_id": cited["source_id"],
        "uncited_id": uncited["source_id"],
        "retyped_ids": [row["source_id"] for row in rows],
    }
    if cite:
        claim_id, evidence_id, followup_id = _inject_sha_mismatch_claim(
            result,
            source_id=str(cited["source_id"]),
            sha=MISSING_SHA,
            suffix="unretained-prior",
        )
        meta["claim_id"] = claim_id
        meta["evidence_id"] = evidence_id
        meta["followup_id"] = followup_id
    return meta


def _inject_this_run_unretained_material(result: Any) -> str:
    owner = result.branches[0].branch_id
    result.sources.append(
        {
            "source_id": THIS_RUN_UNRETAINED_ID,
            "parent_source_id": None,
            "kind": "material",
            "url": "https://example.test/unretained-empty",
            "title": "This-run material with no retained artifact",
            "publisher": "",
            "authority": "none",
            "scope": "about_source_content",
            "observed_at": "2026-09-04T00:00:00Z",
            "access_state": "retrieved",
            "artifact_ref": None,
            "exact_gap": "CANONICAL_TEXT_EMPTY: source produced no retainable text",
            "branch_id": owner,
            "origin_event_id": None,
            "declared_audit_source": False,
            "declaration_kind": None,
        }
    )
    return THIS_RUN_UNRETAINED_ID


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


def _inject_sha_mismatch_claim(
    result: Any,
    *,
    source_id: str,
    sha: str,
    suffix: str = "sha-mismatch",
) -> tuple[str, str, str]:
    owner = result.branches[0].branch_id
    claim_id = f"claim:{suffix}"
    evidence_id = f"evidence:{suffix}"
    followup_id = f"followup:{suffix}"
    result.claims.append(
        {
            "claim_id": claim_id,
            "parent_claim_id": None,
            "text": "Packet cites an artifact hash no registered version carries.",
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
            "retrieved": True,
            "source_says": None,
            "evidence_supports": None,
            "citation": {
                "source_id": source_id,
                "artifact_sha256": sha,
                "locator": {"line_start": 1, "line_end": 1},
                "quote": "no retained version carries this hash",
            },
            "counterevidence_source_ids": [],
            "exact_gap": "Citation hash does not bind any retained version.",
            "source_contract": "dynamic-worker-output.v1",
            "disposition": "unknown",
            "owner_branch_id": owner,
        }
    )
    _append_ledger_event(
        result, claim_id=claim_id, evidence_id=evidence_id, suffix=suffix
    )
    result.followups.append(
        {
            "followup_id": followup_id,
            "claim_id": claim_id,
            "gap": "Need a retained artifact that matches the cited hash.",
            "exact_action": "Re-fetch the page and bind the matching version node.",
            "decision_change": "Could change the citation disposition.",
            "owner_branch_id": owner,
            "state": "requested",
            "evidence_ids": [evidence_id],
            "source_ids": [source_id],
        }
    )
    return claim_id, evidence_id, followup_id


def _attach_drift_version(result: Any, canonical_id: str) -> tuple[str, str, str]:
    canonical = next(row for row in result.sources if row["source_id"] == canonical_id)
    canonical_sha = str(canonical["artifact_ref"]["sha256"])
    drift_sha = "ab" * 32
    if drift_sha == canonical_sha:
        drift_sha = "cd" * 32
    drift_id = f"{canonical_id}:drift:{drift_sha[:12]}"
    drifted = deepcopy(canonical)
    drifted["source_id"] = drift_id
    drifted["version_of_source_id"] = canonical_id
    drifted["artifact_ref"] = {
        **dict(canonical["artifact_ref"]),
        "sha256": drift_sha,
    }
    result.sources.append(drifted)
    return drift_id, drift_sha, canonical_sha


def _panel_with_drifted_source(tmp_path: Any, *, suffix: str) -> tuple[Any, dict[str, Any]]:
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
    drift_id, drift_sha, canonical_sha = _attach_drift_version(result, canonical)
    citation = packet.get("citation")
    if not isinstance(citation, dict):
        packet["citation"] = {
            "source_id": canonical,
            "artifact_sha256": drift_sha,
            "locator": {"line_start": 1, "line_end": 1},
            "quote": quote,
        }
    else:
        citation["artifact_sha256"] = drift_sha
        citation["source_id"] = canonical
    mismatch_claim_id, mismatch_evidence_id, mismatch_followup_id = (
        _inject_sha_mismatch_claim(
            result,
            source_id=canonical,
            sha=MISSING_SHA,
            suffix=f"{suffix}-missing",
        )
    )
    meta = {
        "canonical": canonical,
        "drift_id": drift_id,
        "drift_sha": drift_sha,
        "canonical_sha": canonical_sha,
        "rebound_evidence_id": packet["evidence_id"],
        "rebound_claim_id": packet["claim_id"],
        "mismatch_claim_id": mismatch_claim_id,
        "mismatch_evidence_id": mismatch_evidence_id,
        "mismatch_followup_id": mismatch_followup_id,
        "retained_before": {
            row["claim_id"]
            for row in result.claims
            if row["claim_id"] != mismatch_claim_id
        },
    }
    return result, meta


def test_subset_rebinds_drift_sha_and_omits_unknown_sha(tmp_path: Any) -> None:
    result, meta = _panel_with_drifted_source(tmp_path, suffix="subset-drift-sha")

    with pytest.raises(ContractValidationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "citation_artifact_mismatch"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    assert isinstance(omitted, dict)
    assert meta["mismatch_claim_id"] in omitted["omitted_claims"]
    mismatch_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["evidence_id"] == meta["mismatch_evidence_id"]
    )
    assert mismatch_row["reason"] == "citation_artifact_mismatch"
    assert mismatch_row["source_id"] == meta["canonical"]
    rebound_row = next(
        row
        for row in omitted["rebound_packets"]
        if row["evidence_id"] == meta["rebound_evidence_id"]
    )
    assert rebound_row["source_id"] == meta["canonical"]
    assert rebound_row["rebound_source_id"] == meta["drift_id"]

    rebound_packet = next(
        row
        for row in subset.evidence
        if row["evidence_id"] == meta["rebound_evidence_id"]
    )
    assert rebound_packet["source_id"] == meta["drift_id"]
    citation = rebound_packet["citation"]
    assert citation["source_id"] == meta["drift_id"]
    assert citation["artifact_sha256"] == meta["drift_sha"]
    assert meta["mismatch_claim_id"] not in {row["claim_id"] for row in subset.claims}
    assert meta["mismatch_followup_id"] not in {
        row.get("followup_id") for row in subset.followups
    }
    orphan = next(
        row
        for row in omitted["omitted_packets"]
        if row.get("followup_id") == meta["mismatch_followup_id"]
    )
    assert orphan["reason"] == "orphan_followup"

    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    graph = {row["source_id"]: row for row in contract.document["source_graph"]}
    stamped = next(
        row
        for row in contract.document["evidence_packets"]
        if row["evidence_id"] == meta["rebound_evidence_id"]
    )
    assert stamped["source_id"] == meta["drift_id"]
    assert stamped["citation"]["artifact_sha256"] == graph[meta["drift_id"]]["artifact_ref"]["sha256"]
    assert {row["claim_id"] for row in contract.document["claims"]} == meta["retained_before"]


def test_subset_aligns_stale_evidence_scope(tmp_path: Any) -> None:
    url = "https://example.test/subset-scope-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/subset-scope-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="subset-stale-scope",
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
    source = next(
        row for row in result.sources if row["source_id"] == packet["source_id"]
    )
    stale_scope = (
        "about_the_post" if source["scope"] != "about_the_post" else "about_source_content"
    )
    packet["scope"] = stale_scope
    assert packet["scope"] != source["scope"]

    with pytest.raises(ContractValidationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "evidence_scope_mismatch"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    aligned = next(
        row for row in subset.evidence if row["evidence_id"] == packet["evidence_id"]
    )
    bound_source = next(
        row for row in subset.sources if row["source_id"] == aligned["source_id"]
    )
    assert aligned["scope"] == bound_source["scope"]
    assert aligned["authority"] == bound_source["authority"]
    assert packet["evidence_id"] not in {
        row.get("evidence_id") for row in omitted["omitted_packets"]
    }

    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    stamped = next(
        row
        for row in contract.document["evidence_packets"]
        if row["evidence_id"] == packet["evidence_id"]
    )
    graph_source = next(
        row
        for row in contract.document["source_graph"]
        if row["source_id"] == stamped["source_id"]
    )
    assert stamped["scope"] == graph_source["scope"]
    assert stamped["authority"] == graph_source["authority"]


def test_subset_retypes_unretained_prior_source_and_omits_citing_packets(
    tmp_path: Any,
) -> None:
    url = "https://example.test/subset-prior-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/subset-prior-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="subset-unretained-prior",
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
    meta = _inject_unretained_prior_sources(result, cite=False)
    dropped_id = _inject_this_run_unretained_material(result)

    with pytest.raises(ContractValidationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "material_source_invalid"

    claim_id, evidence_id, followup_id = _inject_sha_mismatch_claim(
        result,
        source_id=str(meta["cited_id"]),
        sha=MISSING_SHA,
        suffix="unretained-prior",
    )
    meta["claim_id"] = claim_id
    meta["evidence_id"] = evidence_id
    meta["followup_id"] = followup_id

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    graph = {row["source_id"]: row for row in subset.sources}
    for source_id in meta["retyped_ids"]:
        assert source_id in graph
        assert graph[source_id]["kind"] == "lead"
        assert graph[source_id]["declaration_kind"] == "prior_source"
        assert graph[source_id]["artifact_ref"] is None
    assert dropped_id not in graph
    omitted_source_ids = {
        row.get("source_id") for row in omitted.get("omitted_sources") or []
    }
    assert dropped_id in omitted_source_ids
    assert meta["cited_id"] not in omitted_source_ids
    cited_row = next(
        row
        for row in omitted["omitted_packets"]
        if row.get("evidence_id") == meta["evidence_id"]
    )
    assert cited_row["reason"] == "material_source_unretained"
    assert cited_row["source_id"] == meta["cited_id"]
    assert meta["claim_id"] in omitted["omitted_claims"]
    assert meta["claim_id"] not in {row["claim_id"] for row in subset.claims}
    orphan = next(
        row
        for row in omitted["omitted_packets"]
        if row.get("followup_id") == meta["followup_id"]
    )
    assert orphan["reason"] == "orphan_followup"

    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    frozen = {row["source_id"]: row for row in contract.document["source_graph"]}
    for source_id in meta["retyped_ids"]:
        assert frozen[source_id]["kind"] == "lead"
        assert frozen[source_id]["artifact_ref"] is None
    assert dropped_id not in frozen
    assert meta["claim_id"] not in {
        row["claim_id"] for row in contract.document["claims"]
    }


def test_subset_mixed_five_variants_compiles_without_exception(tmp_path: Any) -> None:
    url = "https://example.test/subset-four-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/subset-four-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="subset-four-variants",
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
    packet = next(row for row in result.evidence if row.get("source_id"))
    canonical = str(packet["source_id"])
    sibling = next(
        row
        for row in result.evidence
        if row.get("source_id") and row is not packet
    )
    sibling_source = next(
        row for row in result.sources if row["source_id"] == sibling["source_id"]
    )
    sibling["scope"] = (
        "about_the_post"
        if sibling_source["scope"] != "about_the_post"
        else "about_source_content"
    )
    ghost = "source:attempt:branch:roster:m3:1:source:wcag3:wd-20260303"
    packet["source_id"] = ghost
    citation = packet.get("citation")
    if isinstance(citation, dict) and citation.get("source_id"):
        citation["source_id"] = ghost
    result.source_aliases[ghost] = canonical
    drift_id, _drift_sha, _canonical_sha = _attach_drift_version(result, canonical)
    minted_claim_id, minted_evidence_id, minted_followup_id = _inject_minted_source_claim(
        result
    )
    unbound_ids = _inject_unbound_claims(result, 1)
    mismatch_claim_id, mismatch_evidence_id, mismatch_followup_id = (
        _inject_sha_mismatch_claim(
            result,
            source_id=canonical,
            sha=MISSING_SHA,
            suffix="four-missing",
        )
    )
    prior_meta = _inject_unretained_prior_sources(result)
    dropped_id = _inject_this_run_unretained_material(result)
    worker_gaps = [row for row in result.followups if row.get("claim_id") is None]
    assert len(worker_gaps) == 1
    retained_ids = {
        row["claim_id"]
        for row in result.claims
        if row["claim_id"]
        not in {
            minted_claim_id,
            mismatch_claim_id,
            prior_meta["claim_id"],
            *unbound_ids,
        }
    }

    with pytest.raises(CompilationError) as captured:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert captured.value.code == "UNBOUND_CLAIM_NOT_REPRESENTABLE"

    subset, omitted = client_selected_representable_result(result)
    assert subset is not None
    reasons = {row.get("reason") for row in omitted["omitted_packets"]}
    assert "unbound" in reasons
    assert "unknown_source" in reasons
    assert "citation_artifact_mismatch" in reasons
    assert "orphan_followup" in reasons
    assert "material_source_unretained" in reasons
    minted_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["evidence_id"] == minted_evidence_id
    )
    assert minted_row["reason"] == "unknown_source"
    assert minted_row["source_id"] == MINTED_SOURCE_ID
    null_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["claim_id"] == unbound_ids[0] and row.get("reason") == "unbound"
    )
    assert null_row["source_id"] is None
    mismatch_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["evidence_id"] == mismatch_evidence_id
    )
    assert mismatch_row["reason"] == "citation_artifact_mismatch"
    prior_row = next(
        row
        for row in omitted["omitted_packets"]
        if row["evidence_id"] == prior_meta["evidence_id"]
    )
    assert prior_row["reason"] == "material_source_unretained"
    assert prior_row["source_id"] == prior_meta["cited_id"]
    omitted_source_ids = {
        row.get("source_id") for row in omitted.get("omitted_sources") or []
    }
    assert dropped_id in omitted_source_ids
    graph = {row["source_id"]: row for row in subset.sources}
    for source_id in prior_meta["retyped_ids"]:
        assert graph[source_id]["kind"] == "lead"
        assert graph[source_id]["declaration_kind"] == "prior_source"
    assert dropped_id not in graph
    assert {row["claim_id"] for row in subset.claims} == retained_ids
    assert minted_followup_id not in {row.get("followup_id") for row in subset.followups}
    assert mismatch_followup_id not in {row.get("followup_id") for row in subset.followups}
    assert prior_meta["followup_id"] not in {
        row.get("followup_id") for row in subset.followups
    }
    assert worker_gaps[0]["followup_id"] in {
        row.get("followup_id") for row in subset.followups
    }
    assert ghost not in {row.get("source_id") for row in subset.evidence}
    registered = {row["source_id"] for row in subset.sources}
    for row in subset.evidence:
        assert row["source_id"] in registered
        bound = next(item for item in subset.sources if item["source_id"] == row["source_id"])
        assert row["scope"] == bound["scope"]
        assert row["authority"] == bound["authority"]
    aligned_sibling = next(
        row for row in subset.evidence if row["evidence_id"] == sibling["evidence_id"]
    )
    sibling_bound = next(
        item
        for item in subset.sources
        if item["source_id"] == aligned_sibling["source_id"]
    )
    assert aligned_sibling["scope"] == sibling_bound["scope"]

    contract = compile_shared_contract(
        subset, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.receipt["ok"] is True
    graph_ids = {row["source_id"] for row in contract.document["source_graph"]}
    for row in contract.document["evidence_packets"]:
        assert row["source_id"] in graph_ids
        citation = row.get("citation")
        if isinstance(citation, dict) and citation.get("artifact_sha256"):
            artifact_ref = next(
                item["artifact_ref"]
                for item in contract.document["source_graph"]
                if item["source_id"] == row["source_id"]
            )
            assert artifact_ref is not None
            assert citation["artifact_sha256"] == artifact_ref["sha256"]
            assert citation["source_id"] == row["source_id"]
    frozen_followups = {row.get("followup_id") for row in contract.document["followups"]}
    assert worker_gaps[0]["followup_id"] in frozen_followups
    assert minted_followup_id not in frozen_followups
    assert prior_meta["followup_id"] not in frozen_followups
    assert {row["claim_id"] for row in contract.document["claims"]} == retained_ids
    assert drift_id in graph_ids or canonical in graph_ids
    for source_id in prior_meta["retyped_ids"]:
        assert source_id in graph_ids
        frozen_source = next(
            item
            for item in contract.document["source_graph"]
            if item["source_id"] == source_id
        )
        assert frozen_source["kind"] == "lead"
        assert frozen_source["artifact_ref"] is None
    assert dropped_id not in graph_ids


def test_subset_seal_lists_mismatch_reason_on_receipt(tmp_path: Any) -> None:
    result, meta = _panel_with_drifted_source(tmp_path, suffix="subset-drift-seal")
    result.retained_artifacts.clear()

    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "COMPLETED"
    assert meta["mismatch_claim_id"] in receipt["omitted_claims"]
    mismatch_row = next(
        row
        for row in receipt["omitted_packets"]
        if row["evidence_id"] == meta["mismatch_evidence_id"]
    )
    assert mismatch_row["reason"] == "citation_artifact_mismatch"
    rebound_row = next(
        row
        for row in receipt["rebound_packets"]
        if row["evidence_id"] == meta["rebound_evidence_id"]
    )
    assert rebound_row["rebound_source_id"] == meta["drift_id"]
    sealed = terminal.result if isinstance(terminal.result, dict) else {}
    warnings = " ".join(str(row) for row in (sealed.get("warnings") or []))
    assert "omitted_packets" in warnings
    assert meta["mismatch_evidence_id"] in warnings or "citation_artifact_mismatch" in warnings
    assert meta["mismatch_claim_id"] in report or "citation_artifact_mismatch" in report


def test_subset_seal_lists_unretained_material_reason_on_receipt(tmp_path: Any) -> None:
    url = "https://example.test/subset-prior-seal-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = "https://example.test/subset-prior-seal-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix="subset-unretained-seal",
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
    meta = _inject_unretained_prior_sources(result)
    dropped_id = _inject_this_run_unretained_material(result)
    result.retained_artifacts.clear()

    terminal, report, receipt = _seal_controller_result(tmp_path, result)
    assert str(terminal.state) == "COMPLETED"
    assert meta["claim_id"] in receipt["omitted_claims"]
    cited_row = next(
        row
        for row in receipt["omitted_packets"]
        if row["evidence_id"] == meta["evidence_id"]
    )
    assert cited_row["reason"] == "material_source_unretained"
    omitted_source_ids = {
        row.get("source_id") for row in receipt.get("omitted_sources") or []
    }
    assert dropped_id in omitted_source_ids
    sealed = terminal.result if isinstance(terminal.result, dict) else {}
    warnings = " ".join(str(row) for row in (sealed.get("warnings") or []))
    assert "material_source_unretained" in warnings or meta["evidence_id"] in warnings
    assert "material_source_unretained" in report or meta["claim_id"] in report
