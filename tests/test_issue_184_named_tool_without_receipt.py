"""Issue #184: a named tool is not an executed receipt.

Canary rs_01M3Y6277H27S6MDKJAFJQFXQ5, lens verifier, one turn: tool_names
listed WebFetch and tool_receipts was empty. The stop phrase is a progress
title that is not in the unfinished-prefix list. The empty decision is
structural: zero executed receipts and no claims in the final output.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.controller import (
    EMPTY_LENS_RETRY_INSTRUCTION,
    _receipt_tool_count,
    _stop_reason_is_unfinished,
    initial_phase_empty_retry_step,
)
from research_swarm.provider import (
    EXPECTED_BACKEND_MODEL,
    REQUESTED_MODEL,
    ProviderReceipt,
)
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _red_team_attempts,
    _red_team_invocations,
)
from tests.test_dynamic_controller import claim, output

_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "issue184_verifier_named_tool.json"
)
_LIVE_ATTEMPT = Path(
    r"C:\Users\akiva\AppData\Local\ResearchSwarm\runs"
    r"\rs_01M3Y6277H27S6MDKJAFJQFXQ5"
    r"\provider\attempt-46ea49fcc1d978058d3eb056"
)
_QUOTE = "The official policy names the current pipeline architecture."
_SHA = "a" * 64


def _load_fixture() -> dict[str, Any]:
    fixture = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    receipt_path = _LIVE_ATTEMPT / "receipt.json"
    stdout_path = _LIVE_ATTEMPT / "stdout.json"
    if receipt_path.is_file() and stdout_path.is_file():
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        stdout = json.loads(stdout_path.read_text(encoding="utf-8"))
        structured = stdout["structuredOutput"]
        live = {
            "run_id": fixture["run_id"],
            "attempt_slug": _LIVE_ATTEMPT.name,
            "attempt_id": receipt["attempt_id"],
            "provider": receipt["provider"],
            "tool_contract": receipt["tool_contract"],
            "num_turns": receipt["num_turns"],
            "tool_names": receipt["tool_names"],
            "tool_receipts": receipt["tool_receipts"],
            "cli_stop_reasons": receipt["cli_stop_reasons"],
            "termination_reason": receipt["termination_reason"],
            "stop_reason": structured["stop_reason"],
            "claims": structured.get("claims") or [],
            "sources": structured.get("sources") or [],
            "gaps": structured.get("gaps") or [],
        }
        assert live == fixture
    return fixture


def _receipt(shape: dict[str, Any], **overrides: Any) -> ProviderReceipt:
    values: dict[str, Any] = {
        "provider": shape["provider"],
        "requested_model": REQUESTED_MODEL,
        "expected_backend_model": EXPECTED_BACKEND_MODEL,
        "resolved_model": REQUESTED_MODEL,
        "observed_backend_model": EXPECTED_BACKEND_MODEL,
        "session_id": "session:named-tool",
        "attempt_id": shape["attempt_id"],
        "started_at": "2026-10-02T00:00:00Z",
        "finished_at": "2026-10-02T00:00:01Z",
        "exit_code": 0,
        "prompt_sha256": _SHA,
        "prompt_bytes": 0,
        "schema_sha256": _SHA,
        "command_sha256": _SHA,
        "tool_names": tuple(shape["tool_names"]),
        "tool_receipts": tuple(shape["tool_receipts"]),
        "trace_sha256": _SHA,
        "preflight_sha256": _SHA,
        "tool_contract": shape["tool_contract"],
        "num_turns": shape["num_turns"],
        "cli_stop_reasons": tuple(shape["cli_stop_reasons"]),
        "termination_reason": shape["termination_reason"],
    }
    values.update(overrides)
    return ProviderReceipt(**values)


def _output(shape: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    payload = {
        "stop_reason": shape["stop_reason"],
        "claims": list(shape["claims"]),
        "sources": list(shape["sources"]),
        "gaps": list(shape["gaps"]),
    }
    payload.update(overrides)
    return payload


def test_named_tool_without_executed_receipt_is_empty_and_retries() -> None:
    shape = _load_fixture()
    assert shape["tool_names"]
    assert shape["tool_receipts"] == []
    assert shape["claims"] == []
    assert _stop_reason_is_unfinished(shape["stop_reason"]) is False
    receipt = _receipt(shape)
    assert _receipt_tool_count(receipt) == 0
    assert (
        initial_phase_empty_retry_step(_output(shape), receipt)
        == EMPTY_LENS_RETRY_INSTRUCTION
    )


def test_same_stop_with_an_executed_receipt_and_empty_payload_retries() -> None:
    """Issue #240: a receipt plus an empty payload is a miss, not a finish."""

    shape = _load_fixture()
    receipt = _receipt(
        shape,
        tool_receipts=(
            {
                "call_id": "call-executed",
                "tool_name": "WebFetch",
                "status": "completed",
                "result_sha256": _SHA,
            },
        ),
    )
    assert _receipt_tool_count(receipt) == 1
    assert _stop_reason_is_unfinished(shape["stop_reason"]) is False
    assert (
        initial_phase_empty_retry_step(_output(shape), receipt)
        == EMPTY_LENS_RETRY_INSTRUCTION
    )


def test_named_tool_without_receipts_but_with_claims_is_not_empty() -> None:
    shape = _load_fixture()
    receipt = _receipt(shape)
    finished = _output(
        shape,
        claims=[
            claim(
                "kept",
                "page",
                "A claim was already emitted.",
                "A claim was already emitted.",
            )
        ],
    )
    assert initial_phase_empty_retry_step(finished, receipt) is None


def test_named_tool_without_receipts_dispatches_the_184_retry(tmp_path: Path) -> None:
    shape = _load_fixture()
    named_only = {
        "output": output(
            stop_reason=shape["stop_reason"],
            claims=[],
            sources=[],
            gaps=[],
            summary="Named a tool and returned no claim.",
        ),
        "tool_names": list(shape["tool_names"]),
        "tool_receipts": [],
        "num_turns": shape["num_turns"],
        "cli_stop_reasons": list(shape["cli_stop_reasons"]),
    }
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-184-named-tool",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-184-named-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                named_only,
                _librarian_envelope(
                    "https://example.com/issue-184-named-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )
    attempts = _red_team_attempts(result)
    assert (attempts[0].outcome or {}).get("code") == "INITIAL_PHASE_EMPTY"
    assert attempts[0].receipt["tool_names"] == ["WebFetch"]
    assert attempts[0].receipt["tool_receipts"] == []
    invocations = _red_team_invocations(provider)
    assert len(invocations) == 2
    assert invocations[1].retry_instruction is not None
    assert invocations[1].retry_instruction.startswith(
        "Your first action is a WebSearch tool call"
    )
    red = next(
        branch for branch in result.branches if branch.branch_id == "branch:roster:red-team"
    )
    assert red.status == "MERGED"
