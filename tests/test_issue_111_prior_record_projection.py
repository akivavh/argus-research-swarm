"""Issue #111: prior record is a structured projection, not a 32 KiB blob."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from research_swarm.controller import (
    ControllerResult,
    ResearchController,
)
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    ProviderInvocation,
    ScriptedProvider,
    _build_prompt,
)
from research_swarm.research_record import (
    DEFAULT_PRIOR_PROJECTION_TOKENS,
    PRIOR_CLAIM_TEXT_MAX_CHARS,
    PRIOR_RECORD_RELATIVE_PATH,
    build_research_record,
    compact_ingest,
    projection_token_count,
)
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_dynamic_controller import claim, output, request, source
from tests.test_source_graph_issue85 import _attempt, _branch


def _fat_parent_result(n_claims: int = 150) -> dict[str, Any]:
    """Canonical parent large enough that a byte cap would drop the claims."""

    long_text = "verified finding from the retained source. " * 80
    claims: list[dict[str, Any]] = []
    sources: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    followups: list[dict[str, Any]] = []
    revisions: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for index in range(n_claims):
        claim_id = f"claim:parent-{index:03d}"
        source_id = f"source:parent-{index % 10}"
        lens = f"branch:roster:m{(index % 3) + 1}"
        if index < 5:
            disposition = "adopt"
            citation: dict[str, Any] | None = {"quote": "retained quote"}
        elif index < 40:
            disposition = "followup_required"
            citation = None
        else:
            disposition = "unknown"
            citation = None
        claims.append(
            {
                "claim_id": claim_id,
                "text": f"{index}: {long_text}",
                "source_id": source_id,
                "relation": "supports",
                "owner_branch_id": lens,
            }
        )
        if source_id not in seen_sources:
            seen_sources.add(source_id)
            sources.append(
                {
                    "source_id": source_id,
                    "url": f"https://example.com/{source_id}",
                    "kind": "material",
                    "access_state": "retrieved",
                    "title": source_id,
                    "payload_kind": "host_http_response",
                    "artifact_ref": {"path": f"sources/canonical/{source_id}.bin"},
                }
            )
        evidence.append(
            {
                "claim_id": claim_id,
                "source_id": source_id,
                "disposition": disposition,
                "citation": citation,
                "retrieved": True,
            }
        )
        revisions.append({"claim_id": claim_id, "disposition": disposition})
        if disposition == "followup_required":
            followups.append(
                {
                    "claim_id": claim_id,
                    "state": "requested",
                    "exact_action": f"Retrieve the missing table for {claim_id}.",
                    "followup_id": f"followup:{claim_id}",
                }
            )
    return {
        "run_id": "rs_fat_parent",
        "state": "COMPLETED",
        "selection_mode": "CLIENT_SELECTED",
        "request": {"question": "q", "deliverable": "d", "owner_context": []},
        "claims": claims,
        "sources": sources,
        "evidence": evidence,
        "ledger_revisions": revisions,
        "absence_ledger": [],
        "followups": followups,
        "gaps": [],
        "search_breadth_challenges": [],
    }


def _record(result: dict[str, Any]) -> dict[str, Any]:
    return build_research_record(
        result,
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )


def test_fat_parent_projects_within_budget_and_keeps_every_known_id() -> None:
    record = _record(_fat_parent_result(150))
    encoded_record = json.dumps(record, ensure_ascii=False).encode("utf-8")
    assert len(encoded_record) >= 500_000

    ingest = compact_ingest(record)
    tokens = projection_token_count(ingest)

    assert ingest["schema_version"] == "prior-research-record.v1"
    assert len(ingest["known_claim_ids"]) == 150
    assert set(ingest["known_claim_ids"]) == {
        f"claim:parent-{index:03d}" for index in range(150)
    }
    assert tokens <= ingest["prior_projection_tokens"] == DEFAULT_PRIOR_PROJECTION_TOKENS
    omitted = ingest["prior_projection_omitted"]
    assert omitted["claims"] > 0
    assert omitted["claims"] == 150 - len(ingest["claims"])
    assert len(ingest["claims"]) + omitted["claims"] == 150
    projected_ids = {row["claim_id"] for row in ingest["claims"]}
    assert projected_ids <= set(ingest["known_claim_ids"])
    for row in ingest["claims"]:
        assert set(row) >= {
            "claim_id",
            "text",
            "disposition",
            "verification_class",
            "source_ids",
        }
        assert len(row["text"]) <= PRIOR_CLAIM_TEXT_MAX_CHARS
    for row in ingest["sources"]:
        assert set(row) <= {"source_id", "url", "kind"}
        assert "payload_kind" not in row
        assert "artifact_ref" not in row
    assert {row["state"] for row in ingest["followups"]} <= {"requested"}
    assert len(ingest["followups"]) == 35


def test_small_parent_is_projected_whole() -> None:
    record = _record(
        {
            "run_id": "rs_small",
            "state": "COMPLETED",
            "selection_mode": "CLIENT_SELECTED",
            "request": {"question": "q", "deliverable": "d", "owner_context": []},
            "claims": [
                {
                    "claim_id": "claim:small-1",
                    "text": "The retained document states the finding.",
                    "source_id": "source-a",
                    "relation": "supports",
                    "owner_branch_id": "branch:principal",
                }
            ],
            "sources": [
                {
                    "source_id": "source-a",
                    "url": "https://example.com/primary",
                    "kind": "material",
                    "access_state": "retrieved",
                    "title": "Primary",
                }
            ],
            "evidence": [
                {
                    "claim_id": "claim:small-1",
                    "source_id": "source-a",
                    "disposition": "adopt",
                    "citation": {"quote": "finding"},
                    "retrieved": True,
                }
            ],
            "ledger_revisions": [{"claim_id": "claim:small-1", "disposition": "adopt"}],
            "absence_ledger": [],
            "followups": [
                {
                    "claim_id": "claim:small-1",
                    "state": "requested",
                    "exact_action": "Retrieve the cited appendix.",
                }
            ],
            "gaps": [],
            "search_breadth_challenges": [],
        }
    )
    ingest = compact_ingest(record)

    assert ingest["known_claim_ids"] == ["claim:small-1"]
    assert len(ingest["claims"]) == 1
    assert ingest["claims"][0]["text"] == "The retained document states the finding."
    assert ingest["claims"][0]["disposition"] == "adopt"
    assert ingest["claims"][0]["verification_class"] == "quote_verified"
    assert ingest["claims"][0]["source_ids"] == ["source-a"]
    assert ingest["sources"] == [
        {
            "source_id": "source-a",
            "url": "https://example.com/primary",
            "kind": "material",
        }
    ]
    assert ingest["followups"][0]["exact_action"] == "Retrieve the cited appendix."
    assert ingest["prior_projection_omitted"] == {"claims": 0, "sources": 0}
    assert projection_token_count(ingest) <= ingest["prior_projection_tokens"]


def test_projection_ranks_retained_then_followup_required_then_lens() -> None:
    record = _record(
        {
            "run_id": "rs_rank",
            "state": "COMPLETED",
            "selection_mode": "CLIENT_SELECTED",
            "request": {"question": "q", "deliverable": "d", "owner_context": []},
            "claims": [
                {
                    "claim_id": "claim:unknown-z",
                    "text": "unknown z",
                    "source_id": "source-a",
                    "owner_branch_id": "branch:roster:m3",
                },
                {
                    "claim_id": "claim:followup-a",
                    "text": "followup a",
                    "source_id": "source-a",
                    "owner_branch_id": "branch:roster:m1",
                },
                {
                    "claim_id": "claim:retained-z",
                    "text": "retained z",
                    "source_id": "source-a",
                    "owner_branch_id": "branch:roster:m3",
                },
                {
                    "claim_id": "claim:retained-a",
                    "text": "retained a",
                    "source_id": "source-a",
                    "owner_branch_id": "branch:roster:m1",
                },
            ],
            "sources": [
                {
                    "source_id": "source-a",
                    "url": "https://example.com/a",
                    "kind": "material",
                }
            ],
            "evidence": [
                {
                    "claim_id": "claim:unknown-z",
                    "source_id": "source-a",
                    "disposition": "unknown",
                    "retrieved": True,
                },
                {
                    "claim_id": "claim:followup-a",
                    "source_id": "source-a",
                    "disposition": "followup_required",
                    "retrieved": True,
                },
                {
                    "claim_id": "claim:retained-z",
                    "source_id": "source-a",
                    "disposition": "adopt",
                    "citation": {"quote": "z"},
                    "retrieved": True,
                },
                {
                    "claim_id": "claim:retained-a",
                    "source_id": "source-a",
                    "disposition": "adopt",
                    "citation": {"quote": "a"},
                    "retrieved": True,
                },
            ],
            "ledger_revisions": [
                {"claim_id": "claim:unknown-z", "disposition": "unknown"},
                {"claim_id": "claim:followup-a", "disposition": "followup_required"},
                {"claim_id": "claim:retained-z", "disposition": "adopt"},
                {"claim_id": "claim:retained-a", "disposition": "adopt"},
            ],
            "absence_ledger": [],
            "followups": [],
            "gaps": [],
            "search_breadth_challenges": [],
        }
    )
    ingest = compact_ingest(record)
    assert [row["claim_id"] for row in ingest["claims"]] == [
        "claim:retained-a",
        "claim:retained-z",
        "claim:followup-a",
        "claim:unknown-z",
    ]


def test_register_prior_claims_keeps_omitted_ids_so_parenting_resolves() -> None:
    ingest = compact_ingest(_record(_fat_parent_result(150)), projection_tokens=2_000)
    projected = {row["claim_id"] for row in ingest["claims"]}
    omitted_id = next(
        claim_id
        for claim_id in ingest["known_claim_ids"]
        if claim_id not in projected
    )
    assert ingest["prior_projection_omitted"]["claims"] > 0

    branch = _branch("m1")
    attempt = _attempt("m1")
    child_source = source(
        "source:attempt:branch:roster:m1:1:child",
        "https://example.com/child",
        kind="material",
        authority="primary_repository",
        access_state="retrieved",
    )
    child_claim = claim(
        "child",
        child_source["source_id"],
        "Child extends the parent.",
        "Child extends the parent.",
    )
    child_claim["parent_claim_id"] = omitted_id
    result = ControllerResult(
        run_id="run-issue111-parent",
        request=request(mode="AUTO"),
        selection_mode="CLIENT_SELECTED",
        branches=[branch],
        attempts=[attempt],
        prior_research_record=ingest,
        staged_results={
            attempt.attempt_id: {
                "branch_id": branch.branch_id,
                "output": output(sources=[child_source], claims=[child_claim]),
            }
        },
    )
    controller = ResearchController(
        ScriptedProvider([]), checkpoint_sink=lambda _cp: None
    )
    controller._register_prior_claims(result)
    known = {
        row["claim_id"]
        for row in result.claims
        if row.get("declaration_kind") == "prior_claim"
    }
    assert len(known) == 150
    assert omitted_id in known

    controller._merge_staged_results(
        result,
        {branch.branch_id: branch},
        {row["source_id"]: row for row in result.sources},
        {row["claim_id"]: row for row in result.claims},
        {},
    )
    child_row = next(
        item for item in result.claims if item["text"] == "Child extends the parent."
    )
    assert child_row["parent_claim_id"] == omitted_id
    assert not any(
        "CLAIM_PARENT_MISSING" in warning for warning in result.warnings
    )


def test_continue_receipt_records_prior_record_and_worker_is_told_to_cite_ids(
    tmp_path: Path,
) -> None:
    parent_envelope = output(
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
    )
    seen: list[ProviderInvocation] = []

    def script(invocation: ProviderInvocation) -> dict[str, Any]:
        seen.append(invocation)
        if invocation.prior_research_record is None:
            return parent_envelope
        prior_claims = [
            str(row.get("claim_id"))
            for row in (invocation.prior_research_record.get("claims") or [])
            if row.get("claim_id")
        ]
        parent_claim = next(item for item in prior_claims if "claim-a" in item)
        child_row = claim(
            "claim-b",
            "source-b",
            "The follow-up source extends the finding.",
            "The follow-up source extends the finding.",
        )
        child_row["parent_claim_id"] = parent_claim
        return output(
            sources=[
                source(
                    "source-b",
                    "https://example.com/followup",
                    kind="material",
                    authority="primary_repository",
                    access_state="retrieved",
                )
            ],
            claims=[child_row],
        )

    def factory() -> ScriptedProvider:
        return ScriptedProvider(script, resolved_model="grok-4.6")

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
        idempotency_key="issue111-chain-1",
        roster=roster,
    )
    service.supervise(started["run_id"])
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains after the prior run?",
            "deliverable": "A source-bound continuation",
            "prior_projection_tokens": 12_000,
        },
        idempotency_key="issue111-chain-2",
        roster_sha256=roster["roster_sha256"],
    )
    ingest = json.loads(
        (
            tmp_path
            / "archive"
            / "runs"
            / continued["run_id"]
            / PRIOR_RECORD_RELATIVE_PATH
        ).read_text(encoding="utf-8")
    )
    assert ingest["known_claim_ids"]
    assert ingest["prior_projection_tokens"] == 12_000
    assert ingest["prior_projection_omitted"]["claims"] == 0

    service.supervise(continued["run_id"])
    child = seen[-1]
    assert child.prior_research_record is not None
    assert child.prior_research_record["known_claim_ids"] == ingest["known_claim_ids"]
    prompt = _build_prompt(
        ProviderInvocation(
            run_id=child.run_id,
            attempt_id=child.attempt_id,
            session_id=str(uuid.uuid4()),
            branch=child.branch,
            request=child.request,
            prior_research_record=child.prior_research_record,
            trace_dir=tmp_path,
        )
    )
    assert "refer to prior claims by" in prompt.lower()
    assert "known_claim_ids" in prompt

    terminal = service.get_research(continued["run_id"], include_record=True)
    assert terminal["state"] == "COMPLETED"
    receipt = json.loads(
        (
            tmp_path
            / "archive"
            / "runs"
            / continued["run_id"]
            / "final"
            / "run-receipt.v1.json"
        ).read_text(encoding="utf-8")
    )
    parent_count = len(ingest["known_claim_ids"])
    assert receipt["prior_record"] == {
        "parent_run_id": started["run_id"],
        "parent_claims": parent_count,
        "projected_claims": len(ingest["claims"]),
        "omitted_claims": 0,
        "projection_tokens": ingest["projection_tokens"],
        "parent_seal": ingest["parent_seal"],
    }
    child_row = next(
        row
        for row in terminal["research_record"]["claims"]
        if "extends the finding" in str(row.get("text") or "")
    )
    assert child_row["parent_claim_id"]


def test_intake_accepts_prior_projection_tokens_and_defaults_when_omitted() -> None:
    parsed = validate_research_request({"question": "q", "deliverable": "d"})
    assert parsed.prior_projection_tokens is None
    assert "prior_projection_tokens" not in parsed.to_dict()

    sealed = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "prior_projection_tokens": 8_000,
        }
    )
    assert sealed.prior_projection_tokens == 8_000
    assert sealed.to_dict()["prior_projection_tokens"] == 8_000

    with pytest.raises(IntakeError, match="prior_projection_tokens"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "prior_projection_tokens": 0}
        )
    with pytest.raises(IntakeError, match="prior_projection_tokens"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "prior_projection_tokens": 12.5}
        )
