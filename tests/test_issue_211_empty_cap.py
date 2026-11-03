"""Issue #211: empty-lens cap is 5.

The second zero-tool attempt resumes the same session (issue #184). A later
still-empty attempt opens a new session. Five zero-tool empties block. Five
empties on a preset reassign the fifth attempt onto a sibling and then park
PARTIAL_ROSTER. The README and the troubleshooting notes state the cap of 5.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.controller import EMPTY_LENS_ATTEMPT_CAP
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


def test_two_empty_plans_and_a_reassignment_success_merge(tmp_path: Path) -> None:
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
                *_hollows(2),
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
        "COMPLETED",
    ]
    assert attempts[1].session_id == attempts[0].session_id
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 3
    assert invocations[0].resume is False
    assert invocations[1].resume is True
    assert invocations[1].session_id == invocations[0].session_id
    assert invocations[2].resume is False
    assert invocations[2].session_id != invocations[0].session_id
    assert str(invocations[2].retry_instruction or "").startswith(
        "Open a new session."
    )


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
    attempts = _red_team_attempts(result)
    assert len(attempts) == 5
    assert [(attempt.outcome or {}).get("code") for attempt in attempts[:4]] == [
        "INITIAL_PHASE_EMPTY"
    ] * 4
    assert (attempts[4].outcome or {}).get("code") == "REASSIGNMENT_EMPTY"
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert invocations[1].resume is True
    assert invocations[1].session_id == invocations[0].session_id
    assert str(invocations[1].retry_instruction or "").startswith(
        "Your first action is a WebSearch tool call"
    )
    assert "you just announced" not in _build_prompt(invocations[1])
    assert invocations[2].resume is False
    assert invocations[2].session_id != invocations[0].session_id
    assert str(invocations[2].retry_instruction or "").startswith("Open a new session.")
    assert invocations[4].resume is False
    assert str(invocations[4].retry_instruction or "").startswith("Reassigned mission:")
    assert result.telemetry["lost_member_reassigned_to"]["reassigned_to"] == (
        "branch:roster:librarian"
    )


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
        "INITIAL_PHASE_EMPTY"
    ] * 5
    assert attempts[1].session_id == attempts[0].session_id
    assert attempts[2].session_id != attempts[0].session_id
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 5
    assert invocations[1].resume is True
    assert invocations[1].session_id == invocations[0].session_id
    assert invocations[2].resume is False
    assert str(invocations[2].retry_instruction or "").startswith("Open a new session.")
    assert "lost_member_reassigned_to" not in result.telemetry
    _terminal, _report, receipt = _seal_controller_result(tmp_path / "seal", result)
    profile_id = str(attempts[0].profile_ref["profile_id"])
    assert receipt["initial_phase_empty_by_profile_id"] == {profile_id: 5}


def test_readme_and_docs_state_empty_lens_cap_of_five() -> None:
    readme = (_ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Empty-lens retries", 1)[1].split("\n## ", 1)[0]
    assert "cap of 5" in section
    assert "same session" in section
    troubleshooting = (_ROOT / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    assert "sealed cap of 5" in troubleshooting
    operating = (_ROOT / "docs" / "operating-model.md").read_text(encoding="utf-8")
    assert "empty-lens retry cap of 5" in operating
