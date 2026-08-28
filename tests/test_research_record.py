"""Machine-first research record is canonical; report.md is a projection of it."""

from __future__ import annotations

from pathlib import Path

from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.research_record import build_research_record, render_report
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_dynamic_controller import claim, output, source
from tests.test_runtime_contract_policy import _matrix_receipt


def _result(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "run_id": "rs_record_1",
        "state": "COMPLETED",
        "selection_mode": "CLIENT_SELECTED",
        "request": {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
            "owner_context": [],
        },
        "claims": [
            {
                "claim_id": "claim-a",
                "text": "The retained document states the finding.",
                "source_id": "source-a",
                "relation": "supports",
                "exact_gap": None,
                "owner_branch_id": "branch:principal",
            }
        ],
        "sources": [
            {
                "source_id": "source-a",
                "url": "https://example.com/primary",
                "access_state": "retrieved",
                "title": "Primary",
            }
        ],
        "evidence": [
            {
                "claim_id": "claim-a",
                "source_id": "source-a",
                "url": "https://example.com/primary",
            }
        ],
        "ledger_revisions": [
            {"claim_id": "claim-a", "disposition": "adopt"},
        ],
        "absence_ledger": [],
        "followups": [
            {
                "claim_id": "claim-a",
                "state": "requested",
                "exact_action": "Retrieve the cited appendix.",
            }
        ],
        "gaps": [],
        "search_breadth_challenges": [],
    }
    value.update(overrides)
    return value


def test_report_is_a_projection_of_the_research_record() -> None:
    record = build_research_record(
        _result(),
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    report = render_report(record)

    assert record["schema_version"] == "research-record.v1"
    assert record["claims"][0]["claim_id"] == "claim-a"
    assert record["sources"][0]["source_id"] == "source-a"
    assert record["followups"][0]["exact_action"] == "Retrieve the cited appendix."
    assert "The retained document states the finding." in report
    assert "https://example.com/primary" in report
    assert "Retrieve the cited appendix." in report

    record["claims"][0]["text"] = "MUTATED CANONICAL CLAIM"
    changed = render_report(record)
    assert "MUTATED CANONICAL CLAIM" in changed
    assert "The retained document states the finding." not in changed
    assert changed != report


def test_retrieved_source_without_claim_or_gap_is_incomplete() -> None:
    output = {
        "summary": "Looked around.",
        "sources": [
            {
                "source_id": "src",
                "access_state": "retrieved",
                "url": "https://example.com/doc",
            }
        ],
        "claims": [],
        "gaps": [],
        "stop_reason": "No useful next action remains.",
    }
    receipt = _matrix_receipt(
        tool_names=("WebSearch",),
        tool_receipts=({"call_id": "c1", "tool_name": "WebSearch"},),
        num_turns=2,
    )
    assert ResearchController._attempt_is_incomplete(output, receipt) is True


def test_sealed_run_writes_research_record_next_to_report(tmp_path: Path) -> None:
    quote = "The retained document states the finding."
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "source-a",
                        "https://example.com/primary",
                        kind="material",
                        authority="primary_repository",
                        access_state="retrieved",
                    )
                ],
                claims=[
                    claim(
                        "claim-a",
                        "source-a",
                        "The retained document states the finding.",
                        quote,
                    )
                ],
            )
        ],
        resolved_model="grok-4.6",
    )
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
        },
        idempotency_key="record-artifact",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    catalog = service.catalog
    ids = {
        item["artifact_id"]
        for item in catalog.list_artifacts(started["run_id"], "owner", "client")
    }
    assert "research-record-v1" in ids
    assert "report-md" in ids
    archive = catalog.archive(started["run_id"])
    record = archive.read_json("final/research-record.v1.json")
    report = (archive.path / "final" / "report.md").read_text(encoding="utf-8")
    assert record["schema_version"] == "research-record.v1"
    assert any(
        "The retained document states the finding." in str(row.get("text") or "")
        for row in record["claims"]
    )
    assert render_report(record) == report


def test_plan_like_stop_reason_is_incomplete_even_with_tools() -> None:
    receipt = _matrix_receipt(
        tool_names=("WebSearch",),
        tool_receipts=({"call_id": "c1", "tool_name": "WebSearch"},),
        num_turns=2,
    )
    assert (
        ResearchController._attempt_is_incomplete(
            {"stop_reason": "in_progress", "claims": [], "sources": [], "gaps": []},
            receipt,
        )
        is True
    )
