"""Issue #119: x_verified_web requires a qualifying web packet, not lineage.

`verification_class` is evidence quality; `discovery_origin` is lineage. A web
packet only verifies a claim when it was retrieved, cited against a retained
artifact, is not rejected, and its relation supports the claim. Contradicting
evidence is counted apart from support.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.contracts.shared_v1 import ledger_event_hash
from research_swarm.controller import ControllerResult, ResearchController, apply_only_x_claim_followup
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.service import ResearchService
from research_swarm.source_origin import (
    claim_discovery_origin,
    claim_evidence_profile,
    claim_origin_contributions,
    claim_verification_class,
    summarize_sources_by_origin,
    with_published_claim_contributions,
)
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_dynamic_controller import (
    artifact,
    claim,
    output,
    request,
    source,
)


X_URL = "https://x.com/finder/status/1"
WEB_URL = "https://example.com/verified-doc"
WEB_QUOTE = "The official policy is retained on the web."

X_ID = "source:xpost"
WEB_ID = "source:page"
LOCAL_ID = "source:file"
CLAIM_ID = "claim:policy"
ARTIFACT_SHA = "b" * 64


def _sources(*, web_access_state: str = "retrieved") -> list[dict[str, Any]]:
    return [
        {
            "source_id": X_ID,
            "url": X_URL,
            "kind": "signal",
            "authority": "social_self_report",
            "scope": "about_the_post",
            "access_state": "observed",
            "origin": "x",
        },
        {
            "source_id": WEB_ID,
            "url": WEB_URL,
            "kind": "material",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "access_state": web_access_state,
            "origin": "web",
            "discovered_via": X_ID,
        },
    ]


def _x_packet() -> dict[str, Any]:
    return {
        "evidence_id": "evidence:x",
        "claim_id": CLAIM_ID,
        "source_id": X_ID,
        "evidence_relation": "supports",
        "retrieved": False,
        "citation": None,
        "disposition": "unknown",
    }


def _web_packet(
    *,
    relation: str = "supports",
    retrieved: bool = True,
    cited: bool = True,
    disposition: str = "adopt",
) -> dict[str, Any]:
    return {
        "evidence_id": "evidence:web",
        "claim_id": CLAIM_ID,
        "source_id": WEB_ID,
        "evidence_relation": relation,
        "retrieved": retrieved,
        "citation": {
            "source_id": WEB_ID,
            "artifact_sha256": ARTIFACT_SHA,
            "locator": {"char_start": 0, "char_end": 10},
            "quote": WEB_QUOTE,
        }
        if cited
        else None,
        "disposition": disposition,
    }


def test_x_lead_with_failed_web_fetch_is_only_x() -> None:
    sources = _sources(web_access_state="observed")
    evidence = [
        _x_packet(),
        _web_packet(retrieved=False, cited=False, disposition="unknown"),
    ]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "only_x"
    )
    assert claim_discovery_origin(CLAIM_ID, evidence=evidence, sources=sources) == "x"


def test_x_lead_with_uncited_web_packet_is_only_x() -> None:
    sources = _sources()
    evidence = [_x_packet(), _web_packet(cited=False, disposition="unknown")]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "only_x"
    )


def test_x_lead_with_rejected_web_packet_is_only_x() -> None:
    sources = _sources()
    evidence = [_x_packet(), _web_packet(disposition="reject")]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "only_x"
    )


def test_x_lead_with_retrieved_cited_web_packet_is_x_verified_web() -> None:
    sources = _sources()
    evidence = [_x_packet(), _web_packet()]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "x_verified_web"
    )
    assert claim_discovery_origin(CLAIM_ID, evidence=evidence, sources=sources) == "x"


def test_contradicting_web_packet_does_not_verify_or_support() -> None:
    sources = _sources()
    evidence = [
        _x_packet(),
        _web_packet(relation="contradicts", disposition="reject"),
    ]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "only_x"
    )
    summary = summarize_sources_by_origin(
        sources,
        {"XSearch": 1, "WebSearch": 0, "WebFetch": 1},
        evidence=evidence,
        claims=[{"claim_id": CLAIM_ID}],
    )
    assert summary["web"]["supporting_claims"] == 0
    assert summary["web"]["contradicting_claims"] == 1
    assert summary["x"]["supporting_claims"] == 0
    assert summary["x"]["contradicting_claims"] == 1


def test_supporting_claims_requires_a_qualifying_packet() -> None:
    sources = _sources()
    summary = summarize_sources_by_origin(
        sources,
        {"XSearch": 1, "WebSearch": 0, "WebFetch": 1},
        evidence=[_x_packet(), _web_packet(cited=False, disposition="unknown")],
        claims=[{"claim_id": CLAIM_ID}],
    )
    assert summary["web"]["supporting_claims"] == 0
    assert summary["web"]["contradicting_claims"] == 0
    assert summary["x"]["supporting_claims"] == 0

    verified = summarize_sources_by_origin(
        sources,
        {"XSearch": 1, "WebSearch": 0, "WebFetch": 1},
        evidence=[_x_packet(), _web_packet()],
        claims=[{"claim_id": CLAIM_ID}],
    )
    assert verified["web"]["supporting_claims"] == 1
    assert verified["x"]["supporting_claims"] == 1
    assert verified["web"]["contradicting_claims"] == 0


def test_controller_keeps_unretrieved_web_lead_claim_only_x(tmp_path: Path) -> None:
    sources = [
        source(
            "xpost",
            X_URL,
            kind="signal",
            authority="social_self_report",
            scope="about_the_post",
            access_state="observed",
        ),
        source(
            "page",
            WEB_URL,
            parent="xpost",
            kind="material",
            authority="primary_publisher",
            scope="about_the_world",
            access_state="observed",
        ),
    ]
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=sources,
                        claims=[claim("verified", "page", WEB_QUOTE, WEB_QUOTE)],
                    ),
                    "artifacts": [],
                    "num_turns": 2,
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-issue119-unretrieved-web")

    assert result.state == "COMPLETED"
    row = next(item for item in result.claims if item["claim_id"].endswith("verified"))
    assert row["verification_class"] == "only_x"
    assert row["discovery_origin"] == "x"
    summary = result.coverage_manifest["sources_by_origin"]
    assert summary["web"]["supporting_claims"] == 0
    assert summary["x"]["supporting_claims"] == 0


def test_controller_marks_retrieved_cited_web_packet_x_verified_web(
    tmp_path: Path,
) -> None:
    sources = [
        source(
            "xpost",
            X_URL,
            kind="signal",
            authority="social_self_report",
            scope="about_the_post",
            access_state="observed",
        ),
        source(
            "page",
            WEB_URL,
            parent="xpost",
            kind="material",
            authority="primary_publisher",
            scope="about_the_world",
            access_state="retrieved",
        ),
    ]
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=sources,
                        claims=[claim("verified", "page", WEB_QUOTE, WEB_QUOTE)],
                    ),
                    "artifacts": [artifact("page", WEB_URL, WEB_QUOTE)],
                    "num_turns": 2,
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-issue119-verified-web")

    assert result.state == "COMPLETED"
    row = next(item for item in result.claims if item["claim_id"].endswith("verified"))
    assert row["verification_class"] == "x_verified_web"
    assert row["discovery_origin"] == "x"
    summary = result.coverage_manifest["sources_by_origin"]
    assert summary["web"]["supporting_claims"] == 1
    assert summary["x"]["supporting_claims"] == 1
    assert summary["web"]["contradicting_claims"] == 0
    contract = compile_shared_contract(result, artifact_root=tmp_path)
    notes = contract.document["synthesis"]["limitations"]
    assert any("x_verified_web" in note for note in notes)



def test_published_recount_covers_only_the_emitted_claims() -> None:
    """Issue #119 point 3: the counters follow publication, not the ledger."""

    sources = _sources()
    dropped_id = "claim:dropped"
    evidence = [
        _x_packet(),
        _web_packet(),
        {
            "evidence_id": "evidence:dropped",
            "claim_id": dropped_id,
            "source_id": WEB_ID,
            "evidence_relation": "supports",
            "retrieved": True,
            "citation": {
                "source_id": WEB_ID,
                "artifact_sha256": ARTIFACT_SHA,
                "locator": {"char_start": 0, "char_end": 10},
                "quote": WEB_QUOTE,
            },
            "disposition": "adopt",
        },
    ]
    claims = [{"claim_id": CLAIM_ID}, {"claim_id": dropped_id}]
    ledger = summarize_sources_by_origin(
        sources,
        {"XSearch": 1, "WebSearch": 0, "WebFetch": 1},
        evidence=evidence,
        claims=claims,
    )
    assert ledger["claims_basis"] == "ledger"
    assert ledger["web"]["supporting_claims"] == 2

    published = with_published_claim_contributions(
        ledger,
        claims=[{"claim_id": CLAIM_ID}],
        evidence=[row for row in evidence if row["claim_id"] == CLAIM_ID],
        sources=sources,
    )
    assert published["claims_basis"] == "published_contract"
    assert published["web"]["supporting_claims"] == 1
    assert published["x"]["supporting_claims"] == 1
    assert published["web"]["retained"] == ledger["web"]["retained"]
    # The ledger summary is not mutated in place.
    assert ledger["web"]["supporting_claims"] == 2
    assert ledger["claims_basis"] == "ledger"


def test_receipt_claim_counters_are_stamped_after_publication(
    tmp_path: Path,
) -> None:
    catalog = Catalog(tmp_path)
    provider = ScriptedProvider(
        [
            {
                "output": output(
                    sources=[
                        source(
                            "xpost",
                            X_URL,
                            kind="signal",
                            authority="social_self_report",
                            scope="about_the_post",
                            access_state="observed",
                        ),
                        source(
                            "page",
                            WEB_URL,
                            parent="xpost",
                            kind="material",
                            authority="primary_publisher",
                            scope="about_the_world",
                            access_state="retrieved",
                        ),
                    ],
                    claims=[claim("verified", "page", WEB_QUOTE, WEB_QUOTE)],
                ),
                "artifacts": [artifact("page", WEB_URL, WEB_QUOTE)],
                "num_turns": 2,
            }
        ],
        resolved_model="grok-4.6",
    )
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {
            "question": "What does the current official policy establish?",
            "search_plan": {"default": "web_first"},
            "deliverable": "An evidence-grounded answer.",
        },
        idempotency_key="issue119-published-metrics",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    service.supervise(run_id)
    assert service.get_research(run_id)["state"] == "COMPLETED"

    archive = catalog.archive(run_id)
    receipt = archive.read_json("final/run-receipt.v1.json")
    assert receipt["contract_emitted"] is True
    summary = receipt["sources_by_origin"]
    assert summary["claims_basis"] == "published_contract"
    assert receipt["coverage_manifest"]["sources_by_origin"] == summary

    contract = archive.read_json("final/shared-research-contract.v1.json")
    published_ids = {row["claim_id"] for row in contract["claims"]}
    controller_result = archive.read_json("final/controller-result.v1.json")
    ledger_summary = controller_result["coverage_manifest"]["sources_by_origin"]
    assert ledger_summary["claims_basis"] == "ledger"

    recount = claim_origin_contributions(
        [{"claim_id": claim_id} for claim_id in sorted(published_ids)],
        evidence=[
            row
            for row in contract["evidence_packets"]
            if row["claim_id"] in published_ids
        ],
        sources=controller_result["sources"],
    )
    for origin in ("x", "web", "local"):
        assert summary[origin]["supporting_claims"] == (
            recount[origin]["supporting_claims"]
        )
        assert summary[origin]["contradicting_claims"] == (
            recount[origin]["contradicting_claims"]
        )
    assert summary["web"]["supporting_claims"] == 1
    assert summary["x"]["supporting_claims"] == 1


def _web_only_sources(*, web_access_state: str = "retrieved") -> list[dict[str, Any]]:
    return [
        {
            "source_id": WEB_ID,
            "url": WEB_URL,
            "kind": "material",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "access_state": web_access_state,
            "origin": "web",
        }
    ]


def test_web_only_failed_fetch_is_not_only_web() -> None:
    sources = _web_only_sources(web_access_state="observed")
    evidence = [_web_packet(retrieved=False, cited=False, disposition="unknown")]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources) is None
    )
    assert claim_discovery_origin(CLAIM_ID, evidence=evidence, sources=sources) == "web"


def test_web_only_uncited_packet_is_not_only_web() -> None:
    sources = _web_only_sources()
    evidence = [_web_packet(cited=False, disposition="unknown")]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources) is None
    )


def test_web_only_qualifying_packet_is_only_web() -> None:
    sources = _web_only_sources()
    evidence = [_web_packet()]
    assert (
        claim_verification_class(CLAIM_ID, evidence=evidence, sources=sources)
        == "only_web"
    )


def _ledger_event(
    claim_id: str, disposition: str, evidence_ids: list[str]
) -> dict[str, Any]:
    event = {
        "event_id": "ledger:issue119-policy",
        "event_type": "append",
        "occurred_at": "2026-09-10T00:00:00+00:00",
        "claim_id": claim_id,
        "disposition": disposition,
        "evidence_ids": evidence_ids,
        "actor": "research-swarm-controller-v1",
        "rule_id": "SOURCE-FIRST-EXACT-CITATION-SEMANTIC-V1",
        "previous_event_id": None,
        "previous_event_hash": None,
        "event_hash": "0" * 64,
        "reason": "Disposition recomputed from all host-validated evidence packets.",
    }
    event["event_hash"] = ledger_event_hash(event)
    return event


def _only_x_controller_result(
    *,
    ledger_disposition: str,
    evidence: list[dict[str, Any]],
    sources: list[dict[str, Any]] | None = None,
) -> ControllerResult:
    event = _ledger_event(
        CLAIM_ID, ledger_disposition, [row["evidence_id"] for row in evidence]
    )
    return ControllerResult(
        run_id="run-issue119-only-x-policy",
        request=request(),
        sources=sources if sources is not None else _sources(),
        claims=[{"claim_id": CLAIM_ID}],
        evidence=evidence,
        ledger_revisions=[event],
    )


def _sources_with_web_ancestor(*, packet_origin: str) -> tuple[list[dict[str, Any]], str]:
    """X-chain claim whose contradicting packet is X or local; web is only an ancestor."""

    web = {
        "source_id": WEB_ID,
        "url": WEB_URL,
        "kind": "material",
        "authority": "primary_publisher",
        "scope": "about_the_world",
        "access_state": "retrieved",
        "origin": "web",
    }
    x_src = {
        "source_id": X_ID,
        "url": X_URL,
        "kind": "signal",
        "authority": "social_self_report",
        "scope": "about_the_post",
        "access_state": "retrieved",
        "origin": "x",
        "discovered_via": WEB_ID,
    }
    if packet_origin == "x":
        return [web, x_src], X_ID
    local_src = {
        "source_id": LOCAL_ID,
        "url": "notes/policy.txt",
        "kind": "material",
        "authority": "primary_publisher",
        "scope": "about_the_world",
        "access_state": "retrieved",
        "origin": "local",
        "declaration_kind": "local_source",
        "discovered_via": X_ID,
    }
    return [web, x_src, local_src], LOCAL_ID


def _qualifying_contradicting_packet(*, source_id: str) -> dict[str, Any]:
    return {
        "evidence_id": f"evidence:{source_id}-contradicts",
        "claim_id": CLAIM_ID,
        "source_id": source_id,
        "evidence_relation": "contradicts",
        "retrieved": True,
        "citation": {
            "source_id": source_id,
            "artifact_sha256": ARTIFACT_SHA,
            "locator": {"char_start": 0, "char_end": 10},
            "quote": WEB_QUOTE,
        },
        "disposition": "reject",
    }


def _latest_ledger(result: ControllerResult) -> dict[str, Any]:
    return next(
        row
        for row in reversed(result.ledger_revisions)
        if row.get("claim_id") == CLAIM_ID
    )


def test_only_x_reject_with_qualifying_contradicting_web_keeps_reject() -> None:
    result = _only_x_controller_result(
        ledger_disposition="reject",
        evidence=[
            _x_packet(),
            _web_packet(relation="contradicts", disposition="reject"),
        ],
    )
    before = dict(_latest_ledger(result))
    apply_only_x_claim_followup(result)
    latest = _latest_ledger(result)
    claim_row = result.claims[0]
    assert claim_row["verification_class"] == "only_x"
    assert latest["disposition"] == "reject"
    assert latest["event_hash"] == before["event_hash"]
    assert latest["event_hash"] == ledger_event_hash(latest)
    assert not any(item.get("claim_id") == CLAIM_ID for item in result.followups)
    web_packet = next(row for row in result.evidence if row["source_id"] == WEB_ID)
    assert web_packet["disposition"] == "reject"


def test_only_x_adopt_without_qualifying_web_does_not_evade_followup() -> None:
    result = _only_x_controller_result(
        ledger_disposition="adopt",
        evidence=[
            {**_x_packet(), "disposition": "adopt"},
            _web_packet(cited=False, disposition="unknown"),
        ],
    )
    apply_only_x_claim_followup(result)
    latest = _latest_ledger(result)
    assert result.claims[0]["verification_class"] == "only_x"
    assert latest["disposition"] == "followup_required"
    assert latest["event_hash"] == ledger_event_hash(latest)
    assert any(item.get("claim_id") == CLAIM_ID for item in result.followups)
    assert any("only_x" in warning for warning in result.warnings)


def test_only_x_reject_without_qualifying_contradiction_is_not_decided() -> None:
    result = _only_x_controller_result(
        ledger_disposition="reject",
        evidence=[
            {**_x_packet(), "disposition": "reject"},
            _web_packet(relation="contradicts", cited=False, disposition="reject"),
        ],
    )
    apply_only_x_claim_followup(result)
    latest = _latest_ledger(result)
    assert result.claims[0]["verification_class"] == "only_x"
    assert latest["disposition"] == "followup_required"
    assert latest["event_hash"] == ledger_event_hash(latest)
    assert any(item.get("claim_id") == CLAIM_ID for item in result.followups)


def test_only_x_isolated_adopt_without_web_packet_is_not_decided() -> None:
    result = _only_x_controller_result(
        ledger_disposition="adopt",
        evidence=[{**_x_packet(), "disposition": "adopt"}],
    )
    apply_only_x_claim_followup(result)
    latest = _latest_ledger(result)
    assert result.claims[0]["verification_class"] == "only_x"
    assert latest["disposition"] == "followup_required"
    assert latest["event_hash"] == ledger_event_hash(latest)
    assert any(item.get("claim_id") == CLAIM_ID for item in result.followups)


@pytest.mark.parametrize("packet_origin", ["x", "local"])
def test_only_x_reject_with_own_x_or_local_contradiction_and_web_ancestor_is_followup(
    packet_origin: str,
) -> None:
    sources, source_id = _sources_with_web_ancestor(packet_origin=packet_origin)
    packet = _qualifying_contradicting_packet(source_id=source_id)
    profile = claim_evidence_profile(
        CLAIM_ID, evidence=[packet], sources=sources
    )
    assert claim_verification_class(
        CLAIM_ID, evidence=[packet], sources=sources
    ) == "only_x"
    assert "web" in profile.contradicting_origins
    assert packet_origin in profile.contradicting_packet_origins
    assert "web" not in profile.contradicting_packet_origins

    result = _only_x_controller_result(
        ledger_disposition="reject",
        evidence=[packet],
        sources=sources,
    )
    apply_only_x_claim_followup(result)
    latest = _latest_ledger(result)
    assert result.claims[0]["verification_class"] == "only_x"
    assert latest["disposition"] == "followup_required"
    assert latest["event_hash"] == ledger_event_hash(latest)
    assert any(item.get("claim_id") == CLAIM_ID for item in result.followups)
