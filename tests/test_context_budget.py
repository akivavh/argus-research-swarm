"""Issue #106: context_budget on receipts and the intake share warning."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.intake import validate_research_request
from research_swarm.local_sources import GROK_46_INPUT_BUDGET_TOKENS
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_tool_policy_source_origin import _seal_receipt

REPO = Path(__file__).resolve().parents[1]
TEMPLATE_JSON = REPO / "templates" / "research-request.template.json"
TEMPLATE_MD = REPO / "templates" / "research-request.template.md"
ESTIMATOR = "canonical_bytes/4"
WARNING_HINT = "Split the material by lens (focus) or trim it."


def _service(tmp_path: Path) -> ResearchService:
    return ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        launcher=lambda _: None,
    )


def _write_source(path: Path, size: int) -> Path:
    path.write_bytes(b"x" * (size - 1) + b"\n")
    return path


def _envelope(input_tokens: int) -> str:
    return json.dumps(
        {
            "stopReason": "end_turn",
            "num_turns": 1,
            "usage": {"input_tokens": input_tokens, "output_tokens": 10, "total_tokens": input_tokens + 10},
        },
        ensure_ascii=False,
    )


def test_receipt_context_budget_on_scripted_run_without_attachments(
    tmp_path: Path,
) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "What changed?", "deliverable": "Cited brief."},
        result_extra={
            "claims": [
                {"claim_id": "c1", "text": "one"},
                {"claim_id": "c2", "text": "two"},
            ]
        },
        idempotency_key="ctx-empty",
    )
    block = receipt["context_budget"]
    assert block["schema_version"] == "context-budget.v1"
    assert block["estimator"] == ESTIMATOR
    assert block["per_lens_budget_tokens"] == GROK_46_INPUT_BUDGET_TOKENS
    assert block["attached_material"] == {
        "canonical_bytes": 0,
        "estimated_tokens": 0,
        "source_count": 0,
    }
    assert block["share_of_budget"] == 0.0
    assert block["warn_threshold"] == 0.25
    assert block["warned"] is False
    assert block["lens_input_tokens"] == {"n": 0}
    assert block["retained_claims"] == 2
    assert "capability_usage" in receipt
    assert "calls" not in block
    assert "tools" not in block


def test_receipt_context_budget_matches_projected_bytes_and_envelopes(
    tmp_path: Path,
) -> None:
    source = _write_source(tmp_path / "brief.md", 400)
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    started = service.start_research(
        {
            "question": "Audit the attached brief.",
            "deliverable": "Cited brief.",
            "local_sources": [str(source)],
        },
        idempotency_key="ctx-envelopes",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    archive = catalog.archive(run_id)
    bundle = json.loads(
        (archive.path / "sources" / "local-sources.v1.json").read_text(encoding="utf-8")
    )
    canonical_bytes = sum(int(row["canonical_byte_count"]) for row in bundle["sources"])
    assert canonical_bytes == 400

    lease = catalog.acquire_lease(run_id, "test-supervisor")
    catalog.update_run(
        run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    for index, tokens in enumerate((100, 200, 400), start=1):
        attempt = archive.path / "provider" / f"attempt-{index}"
        attempt.mkdir(parents=True)
        (attempt / "stdout.json").write_text(_envelope(tokens), encoding="utf-8")
    archived = json.loads((archive.path / "request.v1.json").read_text(encoding="utf-8"))
    service._finalize(
        run_id,
        "COMPLETED",
        {
            "run_id": run_id,
            "request": archived,
            "state": "COMPLETED",
            "route_mode": "SINGLE",
            "route_reason": "No material expansion was useful.",
            "selection_mode": "CLIENT_SELECTED",
            "branches": [],
            "attempts": [],
            "sources": [],
            "claims": [{"claim_id": "c1", "text": "retained"}],
            "evidence": [],
            "followups": [],
            "coverage": [],
            "retained_artifacts": [],
            "source_aliases": {},
            "staged_results": {},
            "provider_receipts": [],
            "journal_events": [],
            "coverage_manifest": {},
            "summaries": [],
            "warnings": [],
            "stop_reason": "No useful next action.",
            "error": None,
        },
        lease.fencing_token,
    )
    receipt = archive.read_json("final/run-receipt.v1.json")
    block = receipt["context_budget"]
    estimated = canonical_bytes // 4
    assert block["estimator"] == ESTIMATOR
    assert block["attached_material"]["canonical_bytes"] == canonical_bytes
    assert block["attached_material"]["estimated_tokens"] == estimated
    assert block["attached_material"]["source_count"] == 1
    assert block["share_of_budget"] == pytest.approx(estimated / GROK_46_INPUT_BUDGET_TOKENS)
    assert block["lens_input_tokens"] == {"n": 3, "min": 100, "median": 200, "max": 400}
    assert block["retained_claims"] == 1
    assert block["warned"] is False


def test_intake_estimate_matches_projected_bytes_and_does_not_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = _write_source(tmp_path / "notes.md", 80)
    launched: list[str] = []
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        launcher=launched.append,
    )
    started = service.start_research(
        {
            "question": "What does the attached note say?",
            "deliverable": "One cited finding.",
            "local_sources": [str(source)],
        },
        idempotency_key="ctx-intake-small",
        roster=minimal_qualified_roster(),
    )
    block = started["context_budget"]
    assert started["state"] == "QUEUED"
    assert launched == [started["run_id"]]
    assert block["estimator"] == ESTIMATOR
    assert block["attached_material"]["canonical_bytes"] == 80
    assert block["attached_material"]["estimated_tokens"] == 20
    assert block["attached_material"]["source_count"] == 1
    assert block["share_of_budget"] == pytest.approx(20 / GROK_46_INPUT_BUDGET_TOKENS)
    assert block["warned"] is False
    assert "warning" not in block

    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "question": "What does the attached note say?",
                "deliverable": "One cited finding.",
                "local_sources": [str(source)],
            }
        ),
        encoding="utf-8",
    )
    roster_path = tmp_path / "roster.json"
    roster_path.write_text(json.dumps(minimal_qualified_roster()), encoding="utf-8")
    code = main(
        [
            "--root",
            str(tmp_path),
            "start",
            "--request",
            "@" + str(request_path),
            "--idempotency-key",
            "ctx-intake-cli",
            "--roster",
            "@" + str(roster_path),
        ],
        service=service,
    )
    captured = capsys.readouterr()
    assert code == 0
    printed = json.loads(captured.out)
    assert printed["context_budget"]["attached_material"]["estimated_tokens"] == 20
    assert printed["context_budget"]["warned"] is False


def test_intake_threshold_warning_fires_and_does_not_block(
    tmp_path: Path,
) -> None:
    # 32% of the 475_424-token budget at canonical_bytes/4.
    size = int(GROK_46_INPUT_BUDGET_TOKENS * 0.32) * 4
    source = _write_source(tmp_path / "corpus.md", size)
    launched: list[str] = []
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        launcher=launched.append,
    )
    started = service.start_research(
        {
            "question": "Does the attached corpus change the decision?",
            "deliverable": "A go/no-go with acceptance criteria.",
            "local_sources": [str(source)],
        },
        idempotency_key="ctx-intake-warn",
        roster=minimal_qualified_roster(),
    )
    block = started["context_budget"]
    assert started["state"] == "QUEUED"
    assert launched == [started["run_id"]]
    assert block["warned"] is True
    assert block["share_of_budget"] >= 0.25
    assert block["warn_threshold"] == 0.25
    assert f"{block['share_of_budget']:.0%}" in block["warning"]
    assert WARNING_HINT in block["warning"]


def test_warn_threshold_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = _write_source(tmp_path / "tiny.md", 80)
    monkeypatch.setenv("RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD", "0.00001")
    started = _service(tmp_path).start_research(
        {
            "question": "What does the attached note say?",
            "deliverable": "One cited finding.",
            "local_sources": [str(source)],
        },
        idempotency_key="ctx-threshold-env",
        roster=minimal_qualified_roster(),
    )
    block = started["context_budget"]
    assert block["warn_threshold"] == 0.00001
    assert block["warned"] is True
    assert WARNING_HINT in block["warning"]


def test_seed_urls_do_not_count_as_attached_material(tmp_path: Path) -> None:
    started = _service(tmp_path).start_research(
        {
            "question": "What does the public page say?",
            "deliverable": "Cited brief.",
            "seed_urls": ["https://example.com/public"],
        },
        idempotency_key="ctx-seeds",
        roster=minimal_qualified_roster(),
    )
    block = started["context_budget"]
    assert block["attached_material"]["canonical_bytes"] == 0
    assert block["attached_material"]["estimated_tokens"] == 0
    assert block["warned"] is False


def test_request_template_is_valid_intake_and_names_the_four_parts() -> None:
    payload = json.loads(TEMPLATE_JSON.read_text(encoding="utf-8"))
    parsed = validate_research_request(payload)
    assert parsed.question
    assert parsed.deliverable
    guide = TEMPLATE_MD.read_text(encoding="utf-8")
    for heading in (
        "the result needed",
        "context the lenses cannot find",
        "search shape",
        "how to read the result",
    ):
        assert heading in guide.casefold()
    assert "capability_usage" in guide
    assert "context_budget" in guide
    assert "branch_budget" in guide
