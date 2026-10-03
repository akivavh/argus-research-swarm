"""Issue #211: empty-lens cap is 5, and retries resume the same session.

Four empty attempts and a fifth success merge. Five empties park
PARTIAL_ROSTER on a preset, or reach reassignment on a roster without one.
The README and the troubleshooting notes state that cap.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.controller import EMPTY_LENS_ATTEMPT_CAP
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _hollow_envelope,
    _librarian_envelope,
    _red_team_attempts,
    _red_team_invocations,
    _seal_controller_result,
)

_QUOTE = "The official policy names the current pipeline architecture."
_ROOT = Path(__file__).resolve().parents[1]


def _hollows(count: int) -> list[dict]:
    return [_hollow_envelope("in_progress") for _ in range(count)]


def _red(result):
    return next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:red-team"
    )


def test_empty_lens_cap_constant_is_five() -> None:
    assert EMPTY_LENS_ATTEMPT_CAP == 5


def test_four_empty_attempts_and_a_fifth_success_merge(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-211-recover",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-211-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                *_hollows(4),
                _librarian_envelope(
                    "https://example.com/issue-211-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    assert _red(result).status == "MERGED"
    attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in attempts] == [
        "FAILED",
        "FAILED",
        "FAILED",
        "FAILED",
        "COMPLETED",
    ]
    assert len({attempt.session_id for attempt in attempts[:4]}) == 1
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert invocations[0].resume is False
    assert all(item.resume is True for item in invocations[1:4])
    assert all(item.session_id == invocations[0].session_id for item in invocations[1:4])
    assert invocations[4].resume is False
    assert invocations[4].session_id != invocations[0].session_id
    assert str(invocations[4].retry_instruction or "").startswith("Reassigned mission:")


def test_five_empties_on_a_preset_park_partial_roster(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-211-preset",
        preset=True,
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-211-preset-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": _hollows(5),
        },
    )
    assert result.state == "WAITING_FOR_INPUT"
    pending = [
        row
        for row in result.pending_input_requests
        if str(row.kind) == "PARTIAL_ROSTER"
    ]
    assert len(pending) == 1
    assert "accept_partial" in pending[0].prompt
    assert "after 5 attempts" in pending[0].prompt
    red = _red(result)
    assert red.status == "WAITING_FOR_INPUT"
    assert not str(red.next_possible_step or "").startswith("Reassigned mission:")
    attempts = _red_team_attempts(result)
    assert len(attempts) == 5
    assert all(attempt.status == "FAILED" for attempt in attempts)
    assert len({attempt.session_id for attempt in attempts}) == 1
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert invocations[0].resume is False
    assert all(item.resume is True for item in invocations[1:])
    assert all(item.session_id == invocations[0].session_id for item in invocations)


def test_five_empties_on_a_roster_reach_reassignment(tmp_path: Path) -> None:
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-211-roster",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-211-roster-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": _hollows(5),
        },
    )
    assert result.state == "COMPLETED"
    assert _red(result).status == "BLOCKED"
    attempts = _red_team_attempts(result)
    assert [(attempt.outcome or {}).get("code") for attempt in attempts] == [
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "INITIAL_PHASE_EMPTY",
        "REASSIGNMENT_EMPTY",
    ]
    assert len({attempt.session_id for attempt in attempts[:4]}) == 1
    assert attempts[4].session_id != attempts[0].session_id
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert all(item.resume is True for item in invocations[1:4])
    assert invocations[4].resume is False
    assert str(invocations[4].retry_instruction or "").startswith("Reassigned mission:")
    assert "branch:roster:librarian" in str(invocations[4].retry_instruction)
    noted = result.telemetry["lost_member_reassigned_to"]
    assert noted["branch_id"] == "branch:roster:red-team"
    assert noted["reassigned_to"] == "branch:roster:librarian"
    _terminal, _report, receipt = _seal_controller_result(tmp_path / "seal", result)
    profile_id = str(attempts[0].profile_ref["profile_id"])
    assert receipt["initial_phase_empty_by_profile_id"] == {profile_id: 4}


def test_readme_and_docs_state_empty_lens_cap_of_five() -> None:
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Empty-lens retries", 1)[1].split("\n## ", 1)[0]
    assert "cap of 5" in section
    assert "same session" in section
    troubleshooting = (_ROOT / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    assert "sealed cap of 5" in troubleshooting
    operating = (_ROOT / "docs" / "operating-model.md").read_text(encoding="utf-8")
    assert "empty-lens retry cap of 5" in operating
