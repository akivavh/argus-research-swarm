"""Empty-lens in-session resume cap (issue #165).

A CLIENT_SELECTED lens whose first envelopes are a plan JSON with
``sources: []`` and zero tools must not seal ``INITIAL_PHASE_EMPTY``
while the attempt cap still allows another turn. ``WORKER_OUTPUT_MISSING``
on the first attempt uses the same path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from research_swarm.controller import EMPTY_LENS_RETRY_INSTRUCTION
from research_swarm.provider import ProviderError
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _hollow_end_turn_envelope,
    _hollow_envelope,
    _librarian_envelope,
    _red_team_attempts,
    _red_team_invocations,
    _seal_controller_result,
)

_QUOTE = "The official policy names the current pipeline architecture."


def _missing() -> ProviderError:
    return ProviderError("WORKER_OUTPUT_MISSING", "worker returned no output")


def _red_branch(result: Any) -> Any:
    return next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )


def _profile_id(result: Any, branch_id: str) -> str:
    attempt = next(
        item
        for item in result.attempts
        if item.branch_id == branch_id and item.profile_ref
    )
    return str(attempt.profile_ref["profile_id"])


def test_two_empty_plans_then_tools_merges_on_third_attempt(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="empty-cap-recover",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/empty-cap-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_end_turn_envelope("placeholder"),
                _hollow_end_turn_envelope("tooling"),
                _librarian_envelope(
                    "https://example.com/empty-cap-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    red = _red_branch(result)
    assert red.status == "MERGED"
    assert not any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in attempts] == [
        "FAILED",
        "FAILED",
        "COMPLETED",
    ]
    assert attempts[1].retry_of_attempt_id == attempts[0].attempt_id
    assert attempts[2].retry_of_attempt_id == attempts[1].attempt_id
    # Issue #211: retries before the reassignment slot resume one session.
    assert attempts[1].session_id == attempts[0].session_id
    assert attempts[2].session_id == attempts[0].session_id
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 3
    assert invocations[0].resume is False
    assert invocations[1].resume is True
    assert invocations[1].session_id == invocations[0].session_id
    assert invocations[2].resume is True
    assert invocations[2].session_id == invocations[0].session_id
    retry_text = invocations[1].retry_instruction
    assert retry_text is not None
    assert retry_text.startswith("Engine seed for this retry:")
    assert "WebSearch" in retry_text
    assert invocations[2].retry_instruction is not None
    assert invocations[2].retry_instruction.startswith("Engine seed for this retry:")


def test_three_empty_plans_block_at_sealed_cap(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="empty-cap-blocked",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/empty-cap-block-lib",
                    _QUOTE,
                )
            ],
            "branch:roster:red-team": [
                _hollow_end_turn_envelope("placeholder"),
                _hollow_end_turn_envelope("tooling"),
                _hollow_end_turn_envelope("in_progress"),
                _hollow_end_turn_envelope("in_progress"),
                _hollow_end_turn_envelope("in_progress"),
            ],
        },
    )

    red = _red_branch(result)
    assert red.status == "BLOCKED"
    attempts = _red_team_attempts(result)
    assert len(attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in attempts)
    reasons = [(attempt.outcome or {}).get("code") for attempt in attempts]
    assert reasons == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    assert any(
        row.get("code") == "INITIAL_PHASE_EMPTY" for row in result.failed_branches
    )
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert all(item.resume is True for item in invocations[1:4])
    assert all(item.session_id == invocations[0].session_id for item in invocations[1:4])
    assert invocations[4].resume is False
    assert invocations[4].session_id != invocations[0].session_id


def test_worker_output_missing_first_attempt_retries_then_merges(
    tmp_path: Path,
) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="wom-then-tools",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/wom-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _missing(),
                _librarian_envelope(
                    "https://example.com/wom-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    red = _red_branch(result)
    assert red.status == "MERGED"
    assert not any(
        row.get("code") == "WORKER_OUTPUT_MISSING" for row in result.failed_branches
    )
    attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in attempts] == ["FAILED", "COMPLETED"]
    assert (attempts[0].outcome or {}).get("code") == "WORKER_OUTPUT_MISSING"
    assert attempts[1].retry_of_attempt_id == attempts[0].attempt_id
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 2
    assert invocations[1].incomplete_retry is True
    assert invocations[1].contract_retry_code == "WORKER_OUTPUT_MISSING"
    assert invocations[1].retry_instruction == EMPTY_LENS_RETRY_INSTRUCTION


def test_worker_output_missing_at_cap_blocks(
    tmp_path: Path,
) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="wom-cap-blocked",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/wom-cap-lib",
                    _QUOTE,
                )
            ],
            "branch:roster:red-team": [_missing() for _ in range(5)],
        },
    )

    red = _red_branch(result)
    assert red.status == "BLOCKED"
    attempts = _red_team_attempts(result)
    assert len(attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in attempts)
    reasons = [(attempt.outcome or {}).get("code") for attempt in attempts]
    assert reasons == ["WORKER_OUTPUT_MISSING"] * 5
    assert any(
        row.get("code") == "WORKER_OUTPUT_MISSING" for row in result.failed_branches
    )


def test_receipt_counts_empty_resume_attempts_by_profile_id(tmp_path: Path) -> None:
    blocked, _ = _execute_two_member_panel(
        tmp_path / "blocked",
        suffix="receipt-empty-resume-blocked",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/receipt-resume-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
            ],
        },
    )
    recovered, _ = _execute_two_member_panel(
        tmp_path / "recovered",
        suffix="receipt-empty-resume-recovered",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/receipt-resume-lib-ok",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _hollow_envelope("in_progress"),
                _hollow_envelope("in_progress"),
                _librarian_envelope(
                    "https://example.com/receipt-resume-red-ok",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    _terminal, _report, blocked_receipt = _seal_controller_result(
        tmp_path / "seal-blocked", blocked
    )
    blocked_red = _profile_id(blocked, "branch:roster:red-team")
    assert blocked_receipt["empty_resume_attempts_by_profile_id"] == {blocked_red: 4}
    assert blocked_receipt["initial_phase_empty_by_profile_id"] == {blocked_red: 4}

    _terminal, _report, recovered_receipt = _seal_controller_result(
        tmp_path / "seal-recovered", recovered
    )
    recovered_red = _profile_id(recovered, "branch:roster:red-team")
    assert recovered_receipt["empty_resume_attempts_by_profile_id"] == {
        recovered_red: 2
    }
    assert recovered_receipt["initial_phase_empty_by_profile_id"] == {recovered_red: 2}
