"""Issue #223: an incomplete native completion is dropped, not fatal.

Fixtures are the failing nodes from the retained traces:

- rs_01M45D6RN47B7ZB90M7AYYGASX lens didactics, WebSearch status failed
- rs_01M45PSXH71MZ0QPCW4WE9G4BD lens reality, WebSearch status failed
- rs_01M4206K46ZF6BRTH9A8WBAPY1 lens constraints, WebFetch with no completed update

A completed WebSearch that lacks a URL still fails closed. An explicit WebFetch
payload that is not an incomplete native completion still fails closed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.controller import (
    EMPTY_LENS_RETRY_INSTRUCTION,
    _stop_reason_is_unfinished,
    initial_phase_empty_retry_step,
)
from research_swarm.provider import (
    EXPECTED_BACKEND_MODEL,
    REQUESTED_MODEL,
    TOOL_CONTRACT_WEB,
    ProviderError,
    ProviderReceipt,
    WorkerOutput,
    _artifacts_from_trace,
    _tool_receipts_from_trace,
)

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "issue223"
_SHA = "a" * 64
_STOP = "No useful action remains."


def _load(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


def _output() -> WorkerOutput:
    return WorkerOutput.from_mapping(
        {
            "summary": "done",
            "sources": [],
            "claims": [],
            "branch_proposals": [],
            "gaps": [],
            "coverage": [],
            "stop_reason": _STOP,
        }
    )


def _search_start(call_id: str) -> dict:
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": "Web search:",
        "kind": "search",
        "status": "in_progress",
        "rawInput": {"variant": "WebSearch", "backend": True},
    }


def _completed_open_page(call_id: str) -> dict:
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": "completed",
        "title": "Web search:",
        "rawOutput": {
            "action": {"type": "open_page", "url": "https://example.com/kept"},
            "id": call_id,
            "status": "completed",
        },
    }


def _receipt(tool_receipts: list[dict]) -> ProviderReceipt:
    return ProviderReceipt(
        provider="grok-cli",
        requested_model=REQUESTED_MODEL,
        expected_backend_model=EXPECTED_BACKEND_MODEL,
        resolved_model=REQUESTED_MODEL,
        observed_backend_model=EXPECTED_BACKEND_MODEL,
        session_id="session:issue-223",
        attempt_id="attempt:issue-223",
        started_at="2026-10-05T00:00:00Z",
        finished_at="2026-10-05T00:00:01Z",
        exit_code=0,
        prompt_sha256=_SHA,
        prompt_bytes=0,
        schema_sha256=_SHA,
        command_sha256=_SHA,
        tool_names=("WebSearch",),
        tool_receipts=tuple(tool_receipts),
        trace_sha256=_SHA,
        preflight_sha256=_SHA,
        tool_contract=TOOL_CONTRACT_WEB,
        num_turns=2,
        cli_stop_reasons=("end_turn",),
        termination_reason="completed",
    )


@pytest.mark.parametrize(
    "fixture_name",
    ["didactics-websearch-update.json", "reality-websearch-update.json"],
)
def test_failed_websearch_update_is_dropped_and_sibling_stays(fixture_name: str) -> None:
    failed = _load(fixture_name)
    failed_id = failed["toolCallId"]
    sibling_id = "search-sibling-completed"
    documents = [
        _search_start(failed_id),
        failed,
        _completed_open_page(sibling_id),
    ]
    receipts = _tool_receipts_from_trace(documents)
    assert [row["call_id"] for row in receipts] == [sibling_id]
    assert receipts[0]["tool_name"] == "WebSearch"
    assert receipts[0]["result_sha256"]
    kept = _receipt(receipts)
    # The failed search is gone. The kept receipt still has an empty payload,
    # so issue #240 retries it. The title is not what decides.
    assert (
        initial_phase_empty_retry_step(
            {"stop_reason": _STOP, "claims": [], "sources": [], "gaps": []},
            kept,
        )
        == EMPTY_LENS_RETRY_INSTRUCTION
    )


@pytest.mark.parametrize(
    "fixture_name",
    ["didactics-websearch-update.json", "reality-websearch-update.json"],
)
def test_only_failed_websearch_uses_the_existing_empty_retry(fixture_name: str) -> None:
    failed = _load(fixture_name)
    documents = [_search_start(failed["toolCallId"]), failed]
    assert _tool_receipts_from_trace(documents) == []
    assert _stop_reason_is_unfinished(_STOP) is False
    body = {"stop_reason": _STOP, "claims": [], "sources": [], "gaps": []}
    assert (
        initial_phase_empty_retry_step(body, _receipt([]))
        == EMPTY_LENS_RETRY_INSTRUCTION
    )
    body["claims"] = [{"claim_id": "c1", "text": "kept"}]
    assert initial_phase_empty_retry_step(body, _receipt([])) is None


def test_constraints_incomplete_webfetch_is_not_a_receipt_and_does_not_fail() -> None:
    request = _load("constraints-webfetch-request.json")
    update = _load("constraints-webfetch-update.json")
    sibling = {
        "name": "web_fetch",
        "id": "call-sibling-fetch",
        "arguments": {"url": "https://example.com/kept"},
        "result": "kept page text",
    }
    documents = [request, update, sibling]
    receipts = _tool_receipts_from_trace(documents)
    ids = [row["call_id"] for row in receipts]
    assert request["id"] not in ids
    assert "call-sibling-fetch" in ids
    artifacts = list(
        _artifacts_from_trace(documents, _output(), tool_receipts=receipts)
    )
    assert artifacts == []


def test_explicit_webfetch_without_incomplete_update_still_fails_closed() -> None:
    request = _load("constraints-webfetch-request.json")
    with pytest.raises(ProviderError) as captured:
        list(
            _artifacts_from_trace(
                [request],
                _output(),
                tool_receipts=[
                    {
                        "call_id": "different-fetch",
                        "tool_name": "WebFetch",
                        "result_sha256": _SHA,
                    }
                ],
            )
        )
    assert captured.value.code == "TRACE_ARTIFACT_RECEIPT_MISSING"
