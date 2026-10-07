"""Issue #240: an empty payload after tools is not a finished lens.

The worker schema leaves stop_reason a free string. It has no field that
means "open sources were searched and there is nothing to report". That
declaration is a gap. A payload with no claims, no gaps, no verification
results, and no source in access_state retrieved is empty, whatever the
title says, and retries inside EMPTY_LENS_ATTEMPT_CAP. The #234 exact
title "searching" is the same miss and is not a separate prefix.
"""

from __future__ import annotations

from pathlib import Path

from research_swarm.controller import (
    EMPTY_LENS_RETRY_INSTRUCTION,
    _stop_reason_is_unfinished,
    initial_phase_empty_retry_step,
)
from research_swarm.provider import (
    EXPECTED_BACKEND_MODEL,
    REQUESTED_MODEL,
    TOOL_CONTRACT_WEB,
    ProviderReceipt,
)
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _red_team_attempts,
)
from tests.test_dynamic_controller import claim, output, source

_SHA = "a" * 64
_FETCHING = "Fetching community marketplace READMEs and last-commit dates."
_QUOTE = "The official policy names the current pipeline architecture."
_HONEST_GAP = {
    "gap_id": "nothing-open",
    "claim_id": None,
    "source_ids": [],
    "cause": "Open sources do not contain a citable page for this question.",
    "exact_action": "Record the open-source search as empty and do not invent a source.",
    "decision_change": "The panel can seal without a citation from this lens.",
    "actionable": True,
}


def _receipt(*, tools: int = 1, provider: str = "grok-cli", num_turns: int | None = 3) -> ProviderReceipt:
    rows = tuple(
        {
            "call_id": f"call-{index}",
            "tool_name": "WebFetch",
            "status": "completed",
            "arguments_sha256": _SHA,
            "result_sha256": _SHA,
        }
        for index in range(tools)
    )
    return ProviderReceipt(
        provider=provider,
        requested_model=REQUESTED_MODEL,
        expected_backend_model=EXPECTED_BACKEND_MODEL,
        resolved_model=REQUESTED_MODEL,
        observed_backend_model=EXPECTED_BACKEND_MODEL,
        session_id="session:issue-240",
        attempt_id="attempt:branch:roster:mods:1",
        started_at="2026-10-06T00:00:00Z",
        finished_at="2026-10-06T00:00:01Z",
        exit_code=0,
        prompt_sha256=_SHA,
        prompt_bytes=0,
        schema_sha256=_SHA,
        command_sha256=_SHA,
        tool_names=("WebFetch",) if tools else (),
        tool_receipts=rows,
        trace_sha256=_SHA,
        preflight_sha256=_SHA,
        tool_contract=TOOL_CONTRACT_WEB,
        num_turns=num_turns,
        cli_stop_reasons=("end_turn",),
        termination_reason="completed",
    )


def _empty(stop_reason: str) -> dict:
    return {
        "stop_reason": stop_reason,
        "claims": [],
        "gaps": [],
        "sources": [],
        "verification_results": [],
    }


def _fetching_envelope(stop_reason: str = _FETCHING) -> dict:
    return {
        "output": output(
            stop_reason=stop_reason,
            summary="Official docs are in; the community pages are not.",
            claims=[],
            sources=[],
            gaps=[],
        ),
        "tool_receipts": [
            {
                "call_id": "call-fetch",
                "tool_name": "WebFetch",
                "status": "completed",
                "arguments_sha256": _SHA,
                "result_sha256": _SHA,
            }
        ],
        "tool_names": ["WebFetch"],
        "num_turns": 3,
    }


def test_fetching_title_with_empty_payload_retries() -> None:
    assert _stop_reason_is_unfinished(_FETCHING) is False
    assert (
        initial_phase_empty_retry_step(_empty(_FETCHING), _receipt())
        == EMPTY_LENS_RETRY_INSTRUCTION
    )


def test_searching_title_with_empty_payload_retries_without_a_prefix() -> None:
    """Issue #234's bare title is the same empty payload, not a new prefix."""

    for title in ("searching", "searching..."):
        assert _stop_reason_is_unfinished(title) is False
        assert (
            initial_phase_empty_retry_step(_empty(title), _receipt())
            == EMPTY_LENS_RETRY_INSTRUCTION
        )


def test_any_title_with_empty_payload_and_tools_retries() -> None:
    title = "No novel useful next action remains."
    assert _stop_reason_is_unfinished(title) is False
    assert (
        initial_phase_empty_retry_step(_empty(title), _receipt())
        == EMPTY_LENS_RETRY_INSTRUCTION
    )


def test_retrieved_sources_with_a_claim_do_not_retry() -> None:
    payload = {
        "stop_reason": _FETCHING,
        "claims": [claim("kept", "page", _QUOTE, _QUOTE)],
        "gaps": [],
        "sources": [source("page", "https://example.com/kept", access_state="retrieved")],
    }
    assert initial_phase_empty_retry_step(payload, _receipt()) is None


def test_branch_proposal_is_not_an_empty_payload() -> None:
    payload = _empty("No novel useful next action remains.")
    payload["branch_proposals"] = [{"branch_id": "child"}]
    assert initial_phase_empty_retry_step(payload, _receipt()) is None


def test_explicit_gap_is_a_finished_nothing_to_report() -> None:
    payload = {
        "stop_reason": "Open sources do not contain this fact.",
        "claims": [],
        "gaps": [_HONEST_GAP],
        "sources": [],
    }
    assert _stop_reason_is_unfinished(payload["stop_reason"]) is False
    assert initial_phase_empty_retry_step(payload, _receipt()) is None


def test_empty_payload_without_an_executed_receipt_stays_on_the_old_path() -> None:
    """Scripted fixtures that omit receipts are not this miss."""

    assert (
        initial_phase_empty_retry_step(
            _empty("No useful next action remains."),
            _receipt(tools=0, provider="scripted", num_turns=None),
        )
        is None
    )


def test_one_fetching_empty_retries_and_the_next_attempt_merges(tmp_path: Path) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-240-recover",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-240-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _fetching_envelope(),
                _librarian_envelope(
                    "https://example.com/issue-240-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    red = next(
        branch for branch in result.branches if branch.branch_id == "branch:roster:red-team"
    )
    assert red.status == "MERGED"
    attempts = _red_team_attempts(result)
    assert len(attempts) == 2
    assert (attempts[0].outcome or {}).get("code") == "INITIAL_PHASE_EMPTY"
    assert attempts[1].status == "COMPLETED"
    assert not any(
        row.get("branch_id") == "branch:roster:red-team" and row.get("code") == "NOT_MERGED"
        for row in result.failed_branches
    )


def test_fetching_empty_reaches_the_lost_member_path_only_at_the_cap(
    tmp_path: Path,
) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-240-cap",
        preset=True,
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-240-cap-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [_fetching_envelope() for _ in range(5)],
        },
    )
    assert result.state == "WAITING_FOR_INPUT"
    pending = [
        row for row in result.pending_input_requests if str(row.kind) == "PARTIAL_ROSTER"
    ]
    assert len(pending) == 1
    assert "after 5 attempts" in pending[0].prompt
    attempts = _red_team_attempts(result)
    assert len(attempts) == 5
    assert all((attempt.outcome or {}).get("code") == "INITIAL_PHASE_EMPTY" for attempt in attempts)
