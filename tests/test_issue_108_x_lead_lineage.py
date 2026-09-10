"""Issue #108: discovered_via lineage, origin contribution counters, claim class."""

from __future__ import annotations

import uuid
from pathlib import Path

from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.contracts.shared_v1 import ledger_event_hash
from research_swarm.controller import ResearchController
from research_swarm.provider import (
    ProviderInvocation,
    ScriptedProvider,
    _build_prompt,
    _web_v2_method_overlay,
)
from research_swarm.research_record import build_research_record
from research_swarm.retention import RetentionStore
from research_swarm.source_origin import summarize_sources_by_origin
from tests.test_dynamic_controller import (
    artifact,
    claim,
    output,
    proposal,
    request,
    source,
)
from tests.test_runtime_contract_policy import specialist_method


X_URL = "https://x.com/finder/status/1"
WEB_URL = "https://example.com/verified-doc"
CHILD_URL = "https://example.com/appendix"
X_QUOTE = "See the official document."
WEB_QUOTE = "The official policy is retained on the web."
CHILD_QUOTE = "The appendix restates the official policy."


def _lineage_output(*, with_only_x: bool = True, with_child: bool = False) -> dict:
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
    claims = [claim("verified", "page", WEB_QUOTE, WEB_QUOTE)]
    artifacts = [artifact("page", WEB_URL, WEB_QUOTE)]
    if with_child:
        sources.append(
            source(
                "child",
                CHILD_URL,
                parent="page",
                kind="material",
                authority="primary_publisher",
                scope="about_the_world",
                access_state="retrieved",
            )
        )
        claims.append(claim("child-finding", "child", CHILD_QUOTE, CHILD_QUOTE))
        artifacts.append(artifact("child", CHILD_URL, CHILD_QUOTE))
    if with_only_x:
        claims.append(
            claim("onlyx", "xpost", X_QUOTE, None, actionable_gap=False)
        )
    return {
        "output": output(sources=sources, claims=claims),
        "artifacts": artifacts,
        "num_turns": 3,
    }


def test_x_lead_then_web_fetch_binds_discovered_via_and_counters(tmp_path: Path) -> None:
    result = ResearchController(
        ScriptedProvider([_lineage_output(with_only_x=True, with_child=True)]),
        RetentionStore(tmp_path),
    ).execute(request(), "run-x-lead-lineage")

    assert result.state == "COMPLETED"
    by_local = {
        item["source_id"].rsplit(":", 1)[-1]: item for item in result.sources
    }
    xpost = next(item for item in result.sources if item.get("url") == X_URL)
    page = next(item for item in result.sources if item.get("url") == WEB_URL)
    child = next(item for item in result.sources if item.get("url") == CHILD_URL)
    assert "discovered_via" in page
    assert page["discovered_via"] == xpost["source_id"]
    assert page["discovered_via"] != page["source_id"]
    assert "parent_source_id" in page
    assert child["parent_source_id"] == page["source_id"]
    assert child.get("discovered_via") in {None}

    summary = result.coverage_manifest["sources_by_origin"]
    assert summary["x"]["leads"] == 1
    assert summary["x"]["verified_via"] == 1
    assert summary["x"]["supporting_claims"] == 1
    assert summary["web"]["retained"] == 2
    assert summary["x"]["retained"] == 0
    for origin in ("x", "web", "local"):
        for key in ("leads", "verified_via", "supporting_claims", "retained", "single_origin"):
            assert key in summary[origin]

    verified = next(item for item in result.claims if item["claim_id"].endswith("verified"))
    only_x = next(item for item in result.claims if item["claim_id"].endswith("onlyx"))
    assert verified["verification_class"] == "x_verified_web"
    assert only_x["verification_class"] == "only_x"
    only_x_events = [
        row
        for row in result.ledger_revisions
        if row["claim_id"] == only_x["claim_id"]
    ]
    assert only_x_events
    assert only_x_events[-1]["disposition"] == "followup_required"
    assert any(item["claim_id"] == only_x["claim_id"] for item in result.followups)
    assert any("only_x" in warning or "only-X" in warning for warning in result.warnings)

    contract = compile_shared_contract(result, artifact_root=tmp_path)
    notes = contract.document["synthesis"]["limitations"]
    assert any("only_x" in row for row in notes)
    assert any("x_verified_web" in row for row in notes)
    synth = {
        row["claim_id"]: row for row in contract.document["synthesis"]["claims"]
    }
    assert synth[only_x["claim_id"]]["disposition"] == "followup_required"
    assert "only_x" in contract.document["synthesis"]["recommendation"]["summary"]

    record = build_research_record(
        result.to_dict(),
        state="COMPLETED",
        contract_document=contract.document,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    record_claims = {row["claim_id"]: row for row in record["claims"]}
    assert record_claims[verified["claim_id"]]["verification_class"] == "x_verified_web"
    assert record_claims[only_x["claim_id"]]["verification_class"] == "only_x"
    record_page = next(item for item in record["sources"] if item.get("url") == WEB_URL)
    assert record_page.get("discovered_via") == xpost["source_id"]
    assert by_local  # keep the map live for regressions


def test_controller_binds_next_retrieval_of_lead_url(tmp_path: Path) -> None:
    lead_then_fetch = [
        output(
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
                    "lead",
                    WEB_URL,
                    parent="xpost",
                    kind="lead",
                    access_state="proposed",
                ),
            ],
            claims=[],
            proposals=[proposal("trace-page", ["lead"])],
        ),
        {
            "output": output(
                sources=[
                    source(
                        "page",
                        WEB_URL,
                        parent=None,
                        kind="material",
                        authority="primary_publisher",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("verified", "page", WEB_QUOTE, WEB_QUOTE)],
            ),
            "artifacts": [artifact("page", WEB_URL, WEB_QUOTE)],
            "num_turns": 2,
        },
    ]
    result = ResearchController(
        ScriptedProvider(lead_then_fetch),
        RetentionStore(tmp_path),
    ).execute(request(), "run-lead-url-bind")

    assert result.state == "COMPLETED"
    xpost = next(item for item in result.sources if item.get("url") == X_URL)
    page = next(
        item
        for item in result.sources
        if item.get("url") == WEB_URL and item.get("access_state") == "retrieved"
    )
    assert page["discovered_via"] == xpost["source_id"]
    summary = result.coverage_manifest["sources_by_origin"]
    assert summary["x"]["leads"] == 1
    assert summary["x"]["verified_via"] == 1
    assert summary["x"]["supporting_claims"] == 1
    assert summary["web"]["retained"] == 1


def test_only_web_claim_is_classed_only_web(tmp_path: Path) -> None:
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "page",
                                WEB_URL,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("web-only", "page", WEB_QUOTE, WEB_QUOTE)],
                    ),
                    "artifacts": [artifact("page", WEB_URL, WEB_QUOTE)],
                    "num_turns": 2,
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-only-web")

    row = next(item for item in result.claims if item["claim_id"].endswith("web-only"))
    assert row["verification_class"] == "only_web"
    assert result.coverage_manifest["sources_by_origin"]["x"]["leads"] == 0
    assert result.coverage_manifest["sources_by_origin"]["x"]["verified_via"] == 0
    assert result.coverage_manifest["sources_by_origin"]["web"]["supporting_claims"] == 1


def test_summarize_sources_by_origin_includes_contribution_counters() -> None:
    x_id = "source:xpost"
    web_id = "source:page"
    summary = summarize_sources_by_origin(
        [
            {
                "source_id": x_id,
                "url": X_URL,
                "kind": "signal",
                "access_state": "observed",
                "origin": "x",
            },
            {
                "source_id": web_id,
                "url": WEB_URL,
                "kind": "material",
                "access_state": "retrieved",
                "origin": "web",
                "discovered_via": x_id,
            },
        ],
        {"XSearch": 1, "WebSearch": 0, "WebFetch": 1},
        evidence=[
            {
                "claim_id": "claim:verified",
                "source_id": web_id,
                # Issue #119: support is a qualifying packet, not a retrieval
                # flag, so the fixture carries relation, citation and disposition.
                "evidence_relation": "supports",
                "retrieved": True,
                "citation": {
                    "source_id": web_id,
                    "artifact_sha256": "c" * 64,
                    "locator": {"char_start": 0, "char_end": 8},
                    "quote": WEB_QUOTE,
                },
                "disposition": "adopt",
            }
        ],
        claims=[{"claim_id": "claim:verified"}],
    )
    assert summary["x"]["leads"] == 1
    assert summary["x"]["verified_via"] == 1
    assert summary["x"]["supporting_claims"] == 1
    assert summary["x"]["contradicting_claims"] == 0
    assert summary["x"]["retained"] == 0
    assert summary["web"]["retained"] == 1
    assert summary["web"]["leads"] == 0
    assert summary["web"]["verified_via"] == 0
    assert summary["web"]["supporting_claims"] == 1
    assert summary["web"]["contradicting_claims"] == 0


def test_worker_prompt_requires_web_packet_or_followup_on_x_claims(
    tmp_path: Path,
) -> None:
    method = specialist_method()
    method["limits"] = ["Tools restricted to WebSearch and WebFetch."]
    method["source_hierarchy"] = ["Official page before commentary."]
    bound = ProviderInvocation(
        run_id="run-x-verify-instruction",
        attempt_id="attempt:x-verify",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:science", "capability": "SCIENTIFIC_METHOD"},
        request={"question": "What did practitioners say this month?"},
        specialist_method=method,
        specialist_method_sha256="a" * 64,
        trace_dir=tmp_path,
    )
    prompt = _build_prompt(bound)
    assert "cite the web source you verified against in the same claim" in prompt
    assert "followup_required" in prompt
    overlay = _web_v2_method_overlay(method)
    joined = " ".join(str(item) for item in overlay.get("source_hierarchy") or [])
    assert "cite the web source you verified against" in joined


def test_compiler_marks_unmarked_only_x_claim(tmp_path: Path) -> None:
    result = ResearchController(
        ScriptedProvider([_lineage_output(with_only_x=True)]),
        RetentionStore(tmp_path),
    ).execute(request(), "run-compiler-only-x")
    only_x = next(item for item in result.claims if item["claim_id"].endswith("onlyx"))
    # Simulate a payload the compiler must still repair: drop the auto-mark.
    only_x.pop("verification_class", None)
    for event in result.ledger_revisions:
        if event["claim_id"] == only_x["claim_id"]:
            event["disposition"] = "unknown"
            event["event_hash"] = ledger_event_hash(event)
    result.followups = [
        item for item in result.followups if item.get("claim_id") != only_x["claim_id"]
    ]
    result.warnings = [
        row for row in result.warnings if "only_x" not in row and "only-X" not in row
    ]
    for packet in result.evidence:
        if packet["claim_id"] == only_x["claim_id"]:
            packet["disposition"] = "unknown"

    contract = compile_shared_contract(result, artifact_root=tmp_path)
    latest = [
        row
        for row in result.ledger_revisions
        if row["claim_id"] == only_x["claim_id"]
    ][-1]
    assert latest["disposition"] == "followup_required"
    assert any(item["claim_id"] == only_x["claim_id"] for item in result.followups)
    assert any("only_x" in row or "only-X" in row for row in result.warnings)
    synth = next(
        row
        for row in contract.document["synthesis"]["claims"]
        if row["claim_id"] == only_x["claim_id"]
    )
    assert synth["disposition"] == "followup_required"
