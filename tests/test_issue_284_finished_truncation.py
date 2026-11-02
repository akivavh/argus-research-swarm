"""A source truncation gap does not turn a finished worker into a plan."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.controller import (
    _stop_reason_is_unfinished,
    initial_phase_empty_retry_step,
)
from research_swarm.provider import TOOL_CONTRACT_NONE
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _red_team_attempts,
)
from tests.test_dynamic_controller import claim, source
from tests.test_issue_240_empty_payload_retry import _fetching_envelope, _receipt


_QUOTE = "The retrieved page states the bounded finding."
_FINISHED_TITLES = (
    "Opened 16 papers across arXiv and ACL Anthology with measured bias and mitigation numbers; remaining items are truncated appendices, PDFs, or unopened leads.",
    "Emitted claims from 16 opened papers and recorded gaps for truncated sections and unopened seeded URLs.",
    "Finished execution-as-judge X trail: BoN forks, isolated hidden tests, Team-of-N, TestGen-LLM 2024, PINNACLE cost-per-pass, with truncation and Windows gaps",
    "Archive rate-limited after one truncated r/ClaudeAI quota search; comment trees and council-term searches unopened",
    "Finished PRIMARY_DOC_ANALYSIS of lot yt-solo-4: all 14 assigned transcripts read, practices quoted, source 223 truncation remains a gap.",
    "Finished documentation review of prompt truncation and offload behavior.",
)
_UNREAD_INPUT_TITLES = (
    "Need full offloaded prompt text",
    "Need full assigned document text from the offloaded prompt before emitting claims.",
    "Need full assigned source text from offloaded prompt",
    "Need remainder of truncated local snapshot before listing divergences",
)


def _finished(title: str) -> dict:
    return {
        "stop_reason": title,
        "claims": [claim("finding", "page", _QUOTE, _QUOTE)],
        "sources": [source("page", "https://example.com/kept", access_state="retrieved")],
        "gaps": [],
    }


@pytest.mark.parametrize("title", _FINISHED_TITLES)
@pytest.mark.parametrize("assigned_local_documents", [False, True])
def test_completed_work_can_name_truncated_sources(
    title: str, assigned_local_documents: bool
) -> None:
    assert _stop_reason_is_unfinished(title) is False
    assert initial_phase_empty_retry_step(
        _finished(title),
        _receipt(),
        assigned_local_documents=assigned_local_documents,
    ) is None


@pytest.mark.parametrize("title", _UNREAD_INPUT_TITLES)
@pytest.mark.parametrize("has_partial_claim", [False, True])
def test_unread_offloaded_or_truncated_prompt_still_retries(
    title: str, has_partial_claim: bool
) -> None:
    body = _finished(title)
    if not has_partial_claim:
        body["claims"] = []
        body["sources"] = []
    body["gaps"] = [{"gap_id": "unread-input"}]
    receipt = replace(_receipt(tools=0), tool_contract=TOOL_CONTRACT_NONE)

    assert _stop_reason_is_unfinished(title) is True
    assert initial_phase_empty_retry_step(
        body, receipt, assigned_local_documents=True
    ) == "Read the assigned documents in the prompt and emit claims or gaps."


def test_progress_title_and_empty_payload_keep_their_existing_retries() -> None:
    assert initial_phase_empty_retry_step(
        _finished("Continuing primary documentation retrieval"), _receipt()
    ) is not None
    empty = {"stop_reason": _FINISHED_TITLES[0], "claims": [], "sources": [], "gaps": []}
    assert initial_phase_empty_retry_step(empty, _receipt()) is not None


def test_finished_truncation_result_merges_on_its_first_attempt(tmp_path: Path) -> None:
    finished = _librarian_envelope(
        "https://example.com/issue-284-red", _QUOTE, source_id="kept", claim_id="finding"
    )
    finished["output"]["stop_reason"] = _FINISHED_TITLES[0]
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-284-finished",
        script={
            "branch:roster:librarian": [
                _librarian_envelope("https://example.com/issue-284-lib", _QUOTE)
            ],
            "branch:roster:red-team": [finished],
        },
    )

    attempts = _red_team_attempts(result)
    assert len(attempts) == 1
    assert attempts[0].status == "COMPLETED"
    assert next(b for b in result.branches if b.branch_id == "branch:roster:red-team").status == "MERGED"
    assert not result.failed_branches


def test_executed_tools_are_not_reported_as_unused(tmp_path: Path) -> None:
    result, _provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-284-tools-message",
        script={
            "branch:roster:librarian": [
                _librarian_envelope("https://example.com/issue-284-message-lib", _QUOTE)
            ],
            "branch:roster:red-team": [
                _fetching_envelope(),
                _librarian_envelope("https://example.com/issue-284-message-red", _QUOTE),
            ],
        },
    )

    first = _red_team_attempts(result)[0]
    assert first.tool_receipts
    assert first.outcome["code"] == "INITIAL_PHASE_EMPTY"
    assert "without using tools" not in first.outcome["message"]
    assert "executed tool calls" in first.outcome["message"]

