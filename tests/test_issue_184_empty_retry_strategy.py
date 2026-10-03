"""Issue #184: an empty-lens retry must not repeat the same strategy.

Attempt 2 searches the member starter queries, or emits from URLs the previous
attempt already retrieved. Later in-cap retries keep that shape. The last
attempt of the cap is aimed at a sibling that already has claims. That
reassignment is REASSIGNMENT_EMPTY, so it stays out of
initial_phase_empty_by_profile_id.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.provider import _build_prompt
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _hollow_envelope,
    _librarian_envelope,
    _red_team_attempts,
    _red_team_invocations,
    _seal_controller_result,
)

_QUOTE = "The official policy names the current pipeline architecture."


def _profile_id(result, branch_id: str) -> str:
    attempt = next(
        item
        for item in result.attempts
        if item.branch_id == branch_id and item.profile_ref
    )
    return str(attempt.profile_ref["profile_id"])


def test_second_empty_retry_is_seeded_and_last_is_reassigned(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-184-strategy",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-184-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [_hollow_envelope("tooling") for _ in range(5)],
        },
    )
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert invocations[1].retry_instruction != invocations[4].retry_instruction
    assert invocations[1].retry_instruction is not None
    assert invocations[1].retry_instruction.startswith("Engine seed for this retry:")
    assert "offline client-selected query" in invocations[1].retry_instruction
    assert invocations[4].retry_instruction is not None
    assert invocations[4].retry_instruction.startswith("Reassigned mission:")
    assert "branch:roster:librarian" in invocations[4].retry_instruction
    second_prompt = _build_prompt(invocations[1])
    last_prompt = _build_prompt(invocations[4])
    assert "stopped without using tools" not in second_prompt
    assert "stopped without using tools" not in last_prompt
    assert "https://example.com/issue-184-lib" in last_prompt
    assert "seeded_sources" in last_prompt
    attempts = _red_team_attempts(result)
    assert [(attempt.outcome or {}).get("code") for attempt in attempts] == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    _terminal, _report, receipt = _seal_controller_result(tmp_path / "seal", result)
    profile_id = _profile_id(result, "branch:roster:red-team")
    assert receipt["initial_phase_empty_by_profile_id"] == {profile_id: 4}
    assert receipt["lost_member_reassigned_to"]["branch_id"] == "branch:roster:red-team"
    assert receipt["lost_member_reassigned_to"]["reassigned_to"] == "branch:roster:librarian"
    assert receipt["seeded_sources"]["branch:roster:red-team"] >= 1


def test_retrieved_urls_change_the_second_attempt(tmp_path: Path) -> None:
    first = _hollow_envelope("tooling")
    first["tool_receipts"] = [
        {
            "call_id": "call-kept",
            "tool_name": "WebSearch",
            "arguments_sha256": "a" * 64,
            "result_sha256": "b" * 64,
            "status": "completed",
            "result_urls": ["https://example.com/already-retrieved"],
        }
    ]
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-184-retrieved",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-184-retrieved-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                first,
                _librarian_envelope(
                    "https://example.com/issue-184-retrieved-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    red = next(branch for branch in result.branches if branch.branch_id == "branch:roster:red-team")
    assert red.status == "MERGED"
    retry = _red_team_invocations(provider)[1]
    assert retry.retry_instruction is not None
    assert retry.retry_instruction.startswith(
        "Emit claims or gaps from the URLs already retrieved."
    )
    assert "https://example.com/already-retrieved" in _build_prompt(retry)
    assert "stopped without using tools" not in _build_prompt(retry)


def test_reassigned_last_attempt_can_still_merge(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-184-merge",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-184-merge-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                *[_hollow_envelope("tooling") for _ in range(4)],
                _librarian_envelope(
                    "https://example.com/issue-184-merge-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    red = next(branch for branch in result.branches if branch.branch_id == "branch:roster:red-team")
    assert red.status == "MERGED"
    invocations = _red_team_invocations(provider)
    assert invocations[1].retry_instruction != invocations[4].retry_instruction
    assert str(invocations[4].retry_instruction).startswith("Reassigned mission:")
    _terminal, _report, receipt = _seal_controller_result(tmp_path / "seal", result)
    assert receipt["roster_delivery"]["lost_members"] == []
    assert receipt["roster_delivery"]["merged"] == receipt["roster_delivery"]["declared"]
    profile_id = _profile_id(result, "branch:roster:red-team")
    assert receipt["initial_phase_empty_by_profile_id"] == {profile_id: 4}
