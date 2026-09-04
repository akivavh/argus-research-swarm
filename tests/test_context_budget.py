"""Issue #106: context_budget on receipts and the intake share warning."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.context_budget import ESTIMATOR, estimate_tokens
from research_swarm.intake import validate_research_request
from research_swarm.local_sources import GROK_46_INPUT_BUDGET_TOKENS
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_tool_policy_source_origin import _seal_receipt

REPO = Path(__file__).resolve().parents[1]
TEMPLATE_JSON = REPO / "templates" / "research-request.template.json"
TEMPLATE_MD = REPO / "templates" / "research-request.template.md"
WARNING_HINT = "Split the material by lens (focus) or trim it."
RANGE_FIELD = "context_budget.warn_threshold"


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


def _bytes_for_share(fraction: float) -> int:
    return int(GROK_46_INPUT_BUDGET_TOKENS * fraction) * 3


def _envelope(input_tokens: int) -> str:
    return json.dumps(
        {
            "stopReason": "end_turn",
            "num_turns": 1,
            "usage": {"input_tokens": input_tokens, "output_tokens": 10, "total_tokens": input_tokens + 10},
        },
        ensure_ascii=False,
    )


def _assert_range_error(exc: ServiceError, value: object) -> None:
    assert exc.code == "INVALID_RESEARCH_REQUEST"
    message = str(exc)
    assert RANGE_FIELD in message
    assert str(value) in message


def test_estimator_is_canonical_bytes_per_three() -> None:
    assert ESTIMATOR == "canonical_bytes/3"
    assert estimate_tokens(171578) == 171578 // 3
    assert estimate_tokens(0) == 0
    assert estimate_tokens(80) == 26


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
    archived = json.loads(
        (tmp_path / "runs" / receipt["run_id"] / "request.v1.json").read_text(encoding="utf-8")
    )
    assert archived["context_budget"] == {"warn_threshold": 0.25}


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
    estimated = canonical_bytes // 3
    assert block["estimator"] == ESTIMATOR
    assert block["attached_material"]["canonical_bytes"] == canonical_bytes
    assert block["attached_material"]["estimated_tokens"] == estimated
    assert block["attached_material"]["source_count"] == 1
    assert block["share_of_budget"] == pytest.approx(estimated / GROK_46_INPUT_BUDGET_TOKENS)
    assert block["lens_input_tokens"] == {"n": 3, "min": 100, "median": 200, "max": 400}
    assert block["retained_claims"] == 1
    assert block["warned"] is False
    assert archived["context_budget"] == {"warn_threshold": 0.25}
    assert block["warn_threshold"] == 0.25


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
    assert block["attached_material"]["estimated_tokens"] == 26
    assert block["attached_material"]["source_count"] == 1
    assert block["share_of_budget"] == pytest.approx(26 / GROK_46_INPUT_BUDGET_TOKENS)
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
    assert printed["context_budget"]["attached_material"]["estimated_tokens"] == 26
    assert printed["context_budget"]["warned"] is False


def test_intake_threshold_warning_fires_and_does_not_block(
    tmp_path: Path,
) -> None:
    # 32% of the 475_424-token budget at canonical_bytes/3.
    size = _bytes_for_share(0.32)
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


def test_request_threshold_0_05_seals_and_warns_when_share_exceeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    size = _bytes_for_share(0.09)
    source = _write_source(tmp_path / "corpus.md", size)
    service = _service(tmp_path)
    started = service.start_research(
        {
            "question": "Does the attached corpus change the decision?",
            "deliverable": "A go/no-go with acceptance criteria.",
            "local_sources": [str(source)],
            "context_budget": {"warn_threshold": 0.05},
        },
        idempotency_key="ctx-sealed-005",
        roster=minimal_qualified_roster(),
    )
    assert started["context_budget"]["warn_threshold"] == 0.05
    assert started["context_budget"]["share_of_budget"] >= 0.05
    assert started["context_budget"]["warned"] is True
    archived = json.loads(
        (tmp_path / "runs" / started["run_id"] / "request.v1.json").read_text(encoding="utf-8")
    )
    assert archived["context_budget"] == {"warn_threshold": 0.05}

    monkeypatch.setenv("RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD", "0.99")
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "Does the attached corpus change the decision?",
            "deliverable": "A go/no-go with acceptance criteria.",
            "local_sources": [str(source)],
            "context_budget": {"warn_threshold": 0.05},
        },
        result_extra={"claims": [{"claim_id": "c1", "text": "retained"}]},
        idempotency_key="ctx-sealed-005-receipt",
    )
    block = receipt["context_budget"]
    assert block["warn_threshold"] == 0.05
    assert block["warned"] is True
    assert block["estimator"] == ESTIMATOR
    assert started["context_budget"]["warn_threshold"] == block["warn_threshold"]


def test_missing_context_budget_defaults_to_0_25(tmp_path: Path) -> None:
    parsed = validate_research_request(
        {"question": "What changed?", "deliverable": "Cited brief."}
    )
    assert parsed.context_budget == {"warn_threshold": 0.25}
    assert parsed.to_dict()["context_budget"] == {"warn_threshold": 0.25}

    started = _service(tmp_path).start_research(
        {"question": "What changed?", "deliverable": "Cited brief."},
        idempotency_key="ctx-default-threshold",
        roster=minimal_qualified_roster(),
    )
    assert started["context_budget"]["warn_threshold"] == 0.25
    archived = json.loads(
        (tmp_path / "runs" / started["run_id"] / "request.v1.json").read_text(encoding="utf-8")
    )
    assert archived["context_budget"] == {"warn_threshold": 0.25}


@pytest.mark.parametrize("value", [1.5, -0.1, 2])
def test_request_warn_threshold_out_of_range_rejected(
    tmp_path: Path, value: float
) -> None:
    launched: list[str] = []
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        launcher=launched.append,
    )
    with pytest.raises(ServiceError) as failure:
        service.start_research(
            {
                "question": "What changed?",
                "deliverable": "Cited brief.",
                "context_budget": {"warn_threshold": value},
            },
            idempotency_key=f"ctx-bad-req-{value}",
            roster=minimal_qualified_roster(),
        )
    _assert_range_error(failure.value, value)
    assert launched == []
    assert service.list_runs()["runs"] == []


@pytest.mark.parametrize("raw", ["1.5", "-0.1", "2"])
def test_cli_env_warn_threshold_out_of_range_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    raw: str,
) -> None:
    monkeypatch.setenv("RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD", raw)
    roster_path = tmp_path / "roster.json"
    roster_path.write_text(json.dumps(minimal_qualified_roster()), encoding="utf-8")
    service = _service(tmp_path)
    code = main(
        [
            "--root",
            str(tmp_path),
            "start",
            "--question",
            "What changed?",
            "--deliverable",
            "Cited brief.",
            "--idempotency-key",
            f"ctx-bad-env-{raw}",
            "--roster",
            "@" + str(roster_path),
        ],
        service=service,
    )
    captured = capsys.readouterr()
    assert code == 2
    payload = json.loads(captured.out)
    assert payload["error"]["code"] == "INVALID_RESEARCH_REQUEST"
    assert RANGE_FIELD in payload["error"]["message"]
    assert raw in payload["error"]["message"]
    assert service.list_runs()["runs"] == []


def test_cli_env_default_applied_only_when_constructing_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    size = _bytes_for_share(0.09)
    source = _write_source(tmp_path / "corpus.md", size)
    roster_path = tmp_path / "roster.json"
    roster_path.write_text(json.dumps(minimal_qualified_roster()), encoding="utf-8")
    service = _service(tmp_path)
    monkeypatch.setenv("RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD", "0.05")

    flags_code = main(
        [
            "--root",
            str(tmp_path),
            "start",
            "--question",
            "Does the attached corpus change the decision?",
            "--deliverable",
            "A go/no-go with acceptance criteria.",
            "--local-source",
            str(source),
            "--idempotency-key",
            "ctx-cli-env-flags",
            "--roster",
            "@" + str(roster_path),
        ],
        service=service,
    )
    flags_out = json.loads(capsys.readouterr().out)
    assert flags_code == 0
    assert flags_out["context_budget"]["warn_threshold"] == 0.05
    assert flags_out["context_budget"]["warned"] is True
    flags_request = json.loads(
        (tmp_path / "runs" / flags_out["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert flags_request["context_budget"] == {"warn_threshold": 0.05}

    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "question": "Does the attached corpus change the decision?",
                "deliverable": "A go/no-go with acceptance criteria.",
                "local_sources": [str(source)],
            }
        ),
        encoding="utf-8",
    )
    json_code = main(
        [
            "--root",
            str(tmp_path),
            "start",
            "--request",
            "@" + str(request_path),
            "--idempotency-key",
            "ctx-cli-env-json",
            "--roster",
            "@" + str(roster_path),
        ],
        service=service,
    )
    json_out = json.loads(capsys.readouterr().out)
    assert json_code == 0
    assert json_out["context_budget"]["warn_threshold"] == 0.25
    assert json_out["context_budget"]["warned"] is False


def test_service_start_ignores_env_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write_source(tmp_path / "tiny.md", 80)
    monkeypatch.setenv("RESEARCH_SWARM_CONTEXT_BUDGET_WARN_THRESHOLD", "0.00001")
    started = _service(tmp_path).start_research(
        {
            "question": "What does the attached note say?",
            "deliverable": "One cited finding.",
            "local_sources": [str(source)],
        },
        idempotency_key="ctx-threshold-env-ignored",
        roster=minimal_qualified_roster(),
    )
    block = started["context_budget"]
    assert block["warn_threshold"] == 0.25
    assert block["warned"] is False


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
    assert payload["context_budget"] == {"warn_threshold": 0.25}
    assert parsed.context_budget == {"warn_threshold": 0.25}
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
    assert "warn_threshold" in guide
