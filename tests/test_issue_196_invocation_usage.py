"""Issue #196: every provider invocation counts toward usage_budget.actual.

Fixtures keep only the accounting fields of
rs_01M3WFK5B37ZBEPMCAKG75K1FJ provider/attempt-eb5259fd1eb759e5742cfa7e
(stdout.json and stdout.retry-1.json). The sealed receipt of that run is
not rewritten: a seal is immutable. Recomputing from the envelopes is the
check.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.controller import ControllerResult, ResearchController
from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    ScriptedProvider,
)
from research_swarm.retention import RetentionStore
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _hollow_envelope,
    _librarian_envelope,
)
from tests.test_issue_94_cancelled_envelope import (
    _catalog,
    _end_turn_envelope,
    _queued_cli_runner,
)
from tests.test_runtime_contract_policy import invocation

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "issue196"
STDOUT_TOKENS = 385_381
RETRY_TOKENS = 1_957_607
BOTH_TOKENS = STDOUT_TOKENS + RETRY_TOKENS
# Larger than either envelope and smaller than their sum, so counting only
# one invocation does not trip the ceiling.
CUTOFF_BETWEEN_ONE_AND_BOTH = 2_000_000


def _load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _seal(tmp_path: Path, envelopes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="issue-196-seal",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    lease = catalog.acquire_lease(run_id, "test-supervisor")
    catalog.update_run(
        run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    run_root = tmp_path / "runs" / run_id
    for relative, document in envelopes.items():
        path = run_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document), encoding="utf-8")
    archived = json.loads((run_root / "request.v1.json").read_text(encoding="utf-8"))
    service._finalize(
        run_id,
        "BLOCKED",
        {
            "run_id": run_id,
            "request": archived,
            "state": "BLOCKED",
            "route_mode": "SINGLE",
            "route_reason": "Client-selected single member.",
            "selection_mode": "CLIENT_SELECTED",
            "branches": [],
            "attempts": [],
            "sources": [],
            "claims": [],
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
            "stop_reason": "Worker cancelled.",
            "error": {"code": "PARTIAL_PROVIDER_FAILURE", "message": "cancelled"},
            "telemetry": {},
        },
        lease.fencing_token,
    )
    return catalog.archive(run_id).read_json("final/run-receipt.v1.json")


def test_cancelled_twice_seals_the_sum_of_both_envelopes(tmp_path: Path) -> None:
    first = _load("cancelled-retry-1.json")
    second = _load("cancelled-stdout.json")
    assert first["usage"]["total_tokens"] == RETRY_TOKENS
    assert second["usage"]["total_tokens"] == STDOUT_TOKENS
    receipt = _seal(
        tmp_path,
        {
            "provider/attempt-eb5259fd1eb759e5742cfa7e/stdout.retry-1.json": first,
            "provider/attempt-eb5259fd1eb759e5742cfa7e/stdout.json": second,
        },
    )
    budget = receipt["usage_budget"]
    assert budget["actual"] == BOTH_TOKENS
    assert budget["usage_missing"] is False


def test_three_initial_phase_empty_envelopes_are_all_counted(tmp_path: Path) -> None:
    totals = (111, 222, 333)
    envelopes = {
        f"provider/attempt-{index}/stdout.json": {
            "stopReason": "end_turn",
            "num_turns": 1,
            "usage": {
                "input_tokens": total - 1,
                "output_tokens": 1,
                "total_tokens": total,
            },
        }
        for index, total in enumerate(totals, start=1)
    }
    receipt = _seal(tmp_path, envelopes)
    assert receipt["usage_budget"]["actual"] == sum(totals)
    assert receipt["usage_budget"]["usage_missing"] is False


def test_envelope_without_usage_sets_usage_missing(tmp_path: Path) -> None:
    receipt = _seal(
        tmp_path,
        {
            "provider/attempt-1/stdout.json": {
                "stopReason": "cancelled",
                "num_turns": 2,
                "usage": {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11},
            },
            "provider/attempt-1/stdout.retry-1.json": {
                "stopReason": "cancelled",
                "num_turns": 1,
            },
        },
    )
    assert receipt["usage_budget"]["usage_missing"] is True
    assert receipt["usage_budget"]["actual"] is None


def test_cancelled_provider_error_is_what_the_runtime_cutoff_counts(tmp_path: Path) -> None:
    runner = _queued_cli_runner(
        [_load("cancelled-retry-1.json"), _load("cancelled-stdout.json")]
    )
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    details = captured.value.details or {}
    assert details["total_tokens"] == BOTH_TOKENS
    assert "usage_missing_reason" not in details

    controller = ResearchController(ScriptedProvider([]), RetentionStore(tmp_path / "store"))
    result = ControllerResult(
        run_id="run-cutoff",
        request={"usage_budget": {"max_total_tokens": CUTOFF_BETWEEN_ONE_AND_BOTH}},
    )
    controller._note_retrieved_usage(result, captured.value, attempt_id="attempt:1")
    assert result.telemetry["budget_observed_tokens"] == BOTH_TOKENS
    assert controller._budget_halt_reason(result) == "USAGE_BUDGET_EXHAUSTED"


def test_successful_retry_receipt_includes_the_cancelled_invocation(tmp_path: Path) -> None:
    cancelled = _load("cancelled-stdout.json")
    finished = _end_turn_envelope(
        usage={"input_tokens": 10, "output_tokens": 4, "total_tokens": 14}
    )
    runner = _queued_cli_runner([cancelled, finished])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    result = provider.invoke(invocation(tmp_path))
    assert result.receipt.total_tokens == STDOUT_TOKENS + 14


def _with_usage(envelope: dict[str, Any], total: int) -> dict[str, Any]:
    row = dict(envelope)
    row["usage"] = {
        "input_tokens": total - 1,
        "output_tokens": 1,
        "total_tokens": total,
    }
    return row


def test_initial_phase_empty_retries_count_each_attempt(tmp_path: Path) -> None:
    hollow_totals = (100, 250, 400, 80, 20)
    librarian_total = 50
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-196-empty",
        script={
            "branch:roster:librarian": [
                _with_usage(
                    _librarian_envelope(
                        "https://example.com/issue-196-policy",
                        "The official policy names the current pipeline architecture.",
                    ),
                    librarian_total,
                )
            ],
            "branch:roster:red-team": [
                _with_usage(_hollow_envelope(), total) for total in hollow_totals
            ],
        },
    )
    red = [
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:red-team"
    ]
    assert [attempt.outcome["code"] for attempt in red] == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    # The two unused hollow envelopes stay in the script. Only the attempts
    # that ran, including the fresh reassignment, add their tokens.
    assert result.telemetry["budget_observed_tokens"] == librarian_total + sum(
        hollow_totals[:3]
    )
    assert result.telemetry.get("budget_usage_missing") is not True


def test_recompute_reads_envelopes_and_does_not_rewrite_them(tmp_path: Path) -> None:
    from research_swarm.provider import invocation_usage_from_envelopes

    attempt = tmp_path / "provider" / "attempt-1"
    attempt.mkdir(parents=True)
    first = _load("cancelled-retry-1.json")
    second = _load("cancelled-stdout.json")
    (attempt / "stdout.retry-1.json").write_text(json.dumps(first), encoding="utf-8")
    (attempt / "stdout.json").write_text(json.dumps(second), encoding="utf-8")
    before = {
        path.name: path.read_bytes() for path in attempt.iterdir() if path.is_file()
    }
    scanned = invocation_usage_from_envelopes(tmp_path)
    after = {
        path.name: path.read_bytes() for path in attempt.iterdir() if path.is_file()
    }
    assert after == before
    assert scanned is not None
    assert scanned["actual"] == BOTH_TOKENS
    assert scanned["usage_missing"] is False
    assert scanned["invocations"] == 2
