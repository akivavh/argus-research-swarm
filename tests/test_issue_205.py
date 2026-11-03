"""Issue #205: an empty end_turn retries the same session with a short prompt.

Canary rs_01M3YRBDMPZP6R5RPEY2E6JEV8, lens constraints, attempt 1: the CLI
named WebFetch, executed nothing, and stopped on end_turn. The retry must
``--resume`` that session and send a short prompt that names one WebSearch
call, not a fresh discovery prompt.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.provider import (
    GrokCLIProvider,
    _build_prompt,
    _sha256_bytes,
)
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    _red_team_attempts,
    _red_team_invocations,
)
from tests.test_dynamic_controller import output

_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "issue205_constraints_empty_end_turn.json"
)
_LIVE_ATTEMPT = Path(
    r"C:\Users\akiva\AppData\Local\ResearchSwarm\runs"
    r"\rs_01M3YRBDMPZP6R5RPEY2E6JEV8"
    r"\provider\attempt-d3684514ad67463071d3f80a"
)
_QUOTE = "The official policy names the current pipeline architecture."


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
            "summary": structured["summary"],
            "claims": structured.get("claims") or [],
            "sources": structured.get("sources") or [],
            "gaps": structured.get("gaps") or [],
        }
        assert live == fixture
    return fixture


def _envelope(shape: dict[str, Any]) -> dict[str, Any]:
    return {
        "output": output(
            stop_reason=shape["stop_reason"],
            summary=shape["summary"],
            claims=[],
            sources=[],
            gaps=[],
        ),
        "tool_names": list(shape["tool_names"]),
        "tool_receipts": [],
        "num_turns": shape["num_turns"],
        "cli_stop_reasons": list(shape["cli_stop_reasons"]),
    }


def test_empty_end_turn_fixture_resumes_with_execute_now_prompt(tmp_path: Path) -> None:
    shape = _load_fixture()
    assert shape["tool_names"] == ["WebFetch"]
    assert shape["tool_receipts"] == []
    assert shape["cli_stop_reasons"] == ["end_turn"]
    assert shape["claims"] == []
    result, provider = _execute_two_member_panel(
        tmp_path,
        suffix="issue-205-resume",
        script={
            "branch:roster:librarian": [
                _librarian_envelope(
                    "https://example.com/issue-205-lib",
                    _QUOTE,
                    source_id="lib-lead",
                )
            ],
            "branch:roster:red-team": [
                _envelope(shape),
                _librarian_envelope(
                    "https://example.com/issue-205-red",
                    _QUOTE,
                    source_id="fetched",
                    claim_id="retry-policy",
                ),
            ],
        },
    )

    attempts = _red_team_attempts(result)
    assert [attempt.status for attempt in attempts] == ["FAILED", "COMPLETED"]
    assert attempts[1].session_id == attempts[0].session_id
    assert list(attempts[0].receipt.get("cli_stop_reasons") or []) == ["end_turn"]
    assert attempts[0].receipt.get("tool_receipts") == []
    invocations = _red_team_invocations(provider)
    assert invocations[1].resume is True
    assert invocations[1].session_id == invocations[0].session_id
    assert invocations[1].contract_retry_code == "INITIAL_PHASE_EMPTY"
    cli = GrokCLIProvider()
    discovery_command = cli.build_command(invocations[0], tmp_path / "discovery.md")
    retry_command = cli.build_command(invocations[1], tmp_path / "retry.md")
    assert "--resume" not in discovery_command
    assert (
        discovery_command[discovery_command.index("--session-id") + 1]
        == invocations[0].session_id
    )
    assert "--session-id" not in retry_command
    assert retry_command[retry_command.index("--resume") + 1] == invocations[0].session_id
    discovery_prompt = _build_prompt(invocations[0])
    retry_prompt = _build_prompt(invocations[1])
    assert retry_prompt == invocations[1].retry_instruction + "\n"
    assert retry_prompt.startswith("Your first action is a WebSearch tool call")
    assert "offline client-selected query" in retry_prompt
    assert retry_prompt != discovery_prompt
    assert "Engine seed" not in retry_prompt
    assert "you just announced" not in retry_prompt
    discovery_hash = _sha256_bytes(discovery_prompt.encode("utf-8"))
    retry_hash = _sha256_bytes(retry_prompt.encode("utf-8"))
    assert attempts[0].receipt["prompt_sha256"] == discovery_hash
    assert attempts[1].receipt["prompt_sha256"] == retry_hash
    assert discovery_hash != retry_hash
