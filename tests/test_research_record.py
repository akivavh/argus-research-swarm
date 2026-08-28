"""Machine-first research record is canonical; report.md is a projection of it."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import (
    ProviderInvocation,
    ScriptedProvider,
    _build_prompt,
)
from research_swarm.research_record import (
    MAX_INGEST_BYTES,
    PRIOR_RECORD_RELATIVE_PATH,
    build_research_record,
    compact_ingest,
    render_report,
)
from research_swarm.service import ResearchService, ServiceError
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


def test_compact_ingest_is_the_chainable_product_not_the_report() -> None:
    record = build_research_record(
        _result(),
        state="COMPLETED",
        contract_document=None,
        failure_notice="1 branch failed (`INITIAL_PHASE_EMPTY`).",
        inaccessible_audit_notice="",
    )
    ingest = compact_ingest(record)

    assert ingest["schema_version"] == "prior-research-record.v1"
    assert ingest["prior_run_id"] == "rs_record_1"
    assert ingest["claims"][0]["claim_id"] == "claim-a"
    assert ingest["claims"][0]["text"] == "The retained document states the finding."
    assert ingest["sources"][0]["url"] == "https://example.com/primary"
    assert ingest["epistemic"]["claim-a"] == "adopt"
    assert ingest["followups"][0]["exact_action"] == "Retrieve the cited appendix."
    assert ingest["failed_branch_notice"] == "1 branch failed (`INITIAL_PHASE_EMPTY`)."
    assert ingest["truncated"] is False
    assert "report" not in ingest
    assert "request" not in ingest
    encoded = json.dumps(ingest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    assert len(encoded) <= MAX_INGEST_BYTES


def test_compact_ingest_truncates_to_the_prompt_budget() -> None:
    long_text = "finding " * 400
    claims = [
        {
            "claim_id": f"claim-{index}",
            "text": long_text,
            "source_id": "source-a",
            "relation": "supports",
        }
        for index in range(80)
    ]
    record = build_research_record(
        _result(claims=claims),
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    ingest = compact_ingest(record)
    encoded = json.dumps(ingest, ensure_ascii=False, sort_keys=True).encode("utf-8")

    assert ingest["truncated"] is True
    assert ingest["omitted_claim_count"] > 0
    assert len(ingest["claims"]) < 80
    assert len(encoded) <= MAX_INGEST_BYTES


def test_worker_prompt_carries_prior_research_record(tmp_path: Path) -> None:
    ingest = compact_ingest(
        build_research_record(
            _result(),
            state="COMPLETED",
            contract_document=None,
            failure_notice="",
            inaccessible_audit_notice="",
        )
    )
    prompt = _build_prompt(
        ProviderInvocation(
            run_id="run-continued",
            attempt_id="attempt:1",
            session_id=str(uuid.uuid4()),
            branch={
                "branch_id": "branch:principal",
                "capability": "DISCOVERY",
                "objective": "Continue from the prior record.",
            },
            request={
                "question": "What remains after the prior run?",
                "deliverable": "A source-bound brief",
                "mode": "SINGLE",
                "visibility": "shared",
            },
            prior_research_record=ingest,
            trace_dir=tmp_path,
        )
    )
    prefix, encoded = prompt.split("\n\n", 1)
    payload = json.loads(encoded)

    assert "canonical structured result of the previous run" in prefix
    assert payload["prior_research_record"]["prior_run_id"] == "rs_record_1"
    assert payload["prior_research_record"]["claims"][0]["claim_id"] == "claim-a"


def test_get_research_returns_the_canonical_record(tmp_path: Path) -> None:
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
        idempotency_key="record-get",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    got = service.get_research(started["run_id"])

    assert got["state"] == "COMPLETED"
    assert got["research_record"]["schema_version"] == "research-record.v1"
    assert any(
        "The retained document states the finding." in str(row.get("text") or "")
        for row in got["research_record"]["claims"]
    )
    assert render_report(got["research_record"]) == got["result"]["report"]


def test_continue_ingests_prior_research_record_into_the_next_run(
    tmp_path: Path,
) -> None:
    remaining = iter(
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
                        "The retained document states the finding.",
                    )
                ],
            ),
            output(
                sources=[
                    source(
                        "source-b",
                        "https://example.com/followup",
                        kind="material",
                        authority="primary_repository",
                        access_state="retrieved",
                    )
                ],
                claims=[
                    claim(
                        "claim-b",
                        "source-b",
                        "The follow-up source extends the finding.",
                        "The follow-up source extends the finding.",
                    )
                ],
            ),
        ]
    )
    seen: list[ProviderInvocation] = []

    def factory() -> ScriptedProvider:
        def on_invoke(invocation: ProviderInvocation) -> object:
            seen.append(invocation)
            return next(remaining)

        return ScriptedProvider(on_invoke, resolved_model="grok-4.6")

    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
        provider_factory=factory,
    )
    roster = minimal_qualified_roster()
    started = service.start_research(
        {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
        },
        idempotency_key="record-chain-1",
        roster=roster,
    )
    service.supervise(started["run_id"])
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
        },
        idempotency_key="record-chain-2",
        roster_sha256=roster["roster_sha256"],
    )
    ingest_path = (
        tmp_path
        / "archive"
        / "runs"
        / continued["run_id"]
        / PRIOR_RECORD_RELATIVE_PATH
    )
    assert ingest_path.is_file()
    ingest = json.loads(ingest_path.read_text(encoding="utf-8"))
    assert ingest["prior_run_id"] == started["run_id"]
    assert ingest["claims"][0]["text"] == "The retained document states the finding."
    assert ingest["claims"][0]["claim_id"]

    service.supervise(continued["run_id"])
    assert seen[-1].prior_research_record is not None
    assert seen[-1].prior_research_record["prior_run_id"] == started["run_id"]
    assert seen[-1].prior_research_record["claims"][0]["text"] == (
        "The retained document states the finding."
    )
    terminal = service.get_research(continued["run_id"])
    assert terminal["state"] == "COMPLETED"
    assert terminal["continuation_of"] == started["run_id"]
    assert terminal["research_record"]["schema_version"] == "research-record.v1"


def test_continue_from_unsealed_prior_does_not_require_a_record(
    tmp_path: Path,
) -> None:
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
    )
    roster = minimal_qualified_roster()
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="unsealed-base",
        roster=roster,
    )
    continued = service.continue_research(
        started["run_id"],
        {"question": "q2", "deliverable": "d2"},
        idempotency_key="unsealed-continue",
        roster_sha256=roster["roster_sha256"],
    )
    ingest_path = (
        tmp_path
        / "archive"
        / "runs"
        / continued["run_id"]
        / PRIOR_RECORD_RELATIVE_PATH
    )
    assert not ingest_path.is_file()


def test_continue_from_terminal_prior_without_record_fails(
    tmp_path: Path,
) -> None:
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
    roster = minimal_qualified_roster()
    started = service.start_research(
        {
            "question": "What does the source say?",
            "deliverable": "A source-bound brief",
        },
        idempotency_key="missing-record-base",
        roster=roster,
    )
    service.supervise(started["run_id"])
    record_path = (
        tmp_path
        / "archive"
        / "runs"
        / started["run_id"]
        / "final"
        / "research-record.v1.json"
    )
    record_path.unlink()
    with pytest.raises(ServiceError, match="PRIOR_RECORD_MISSING"):
        service.continue_research(
            started["run_id"],
            {"question": "q2", "deliverable": "d2"},
            idempotency_key="missing-record-continue",
            roster_sha256=roster["roster_sha256"],
        )
