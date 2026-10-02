"""Issue #197: structuredOutputError is its own failure and the retry changes.

A cancelled envelope with that field resumes the same session and asks for
the final structured output. command.retry-1.json is the first command;
command.json is the retry. Tool URLs already in the trace stay on the attempt.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    ScriptedProvider,
    physical_attempt_slug,
)
from research_swarm.retention import RetentionStore
from research_swarm.service import _attempts_by_stop_reason
from tests.test_dynamic_controller import request
from tests.test_issue_94_cancelled_envelope import (
    _catalog,
    _end_turn_envelope,
    _load_fixture,
    _prompt_file_from_command,
    _queued_cli_runner,
    _session_id_from_command,
)
from tests.test_runtime_contract_policy import invocation


def _command_args(path: Path) -> list[str]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(document, dict) and isinstance(document.get("argv"), list):
        return [str(item) for item in document["argv"]]
    if isinstance(document, list):
        return [str(item) for item in document]
    raise AssertionError(f"unexpected command file shape: {type(document)}")


def test_structured_output_retry_differs_in_command_retry_file(tmp_path: Path) -> None:
    cancelled = _load_fixture("cancelled.json")
    assert cancelled["structuredOutputError"]
    runner = _queued_cli_runner([cancelled, _end_turn_envelope()])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = replace(invocation(tmp_path), trace_dir=tmp_path / "provider")
    result = provider.invoke(bound)
    attempt_dir = tmp_path / "provider" / physical_attempt_slug(bound.attempt_id)
    first = _command_args(attempt_dir / "command.retry-1.json")
    second = _command_args(attempt_dir / "command.json")
    assert first != second
    assert "--resume" not in first
    assert "--session-id" in first
    assert "--resume" in second
    assert "--session-id" not in second
    live = runner.worker_commands
    assert _prompt_file_from_command(live[0]) != _prompt_file_from_command(live[1])
    final_prompt = (attempt_dir / "prompt.final.md").read_bytes()
    assert b"already retrieved" in final_prompt
    assert final_prompt != (attempt_dir / "prompt.md").read_bytes()
    assert result.receipt.prompt_sha256 == hashlib.sha256(final_prompt).hexdigest()
    assert result.receipt.prompt_bytes == len(final_prompt)
    assert Path(result.receipt.provider_artifact_paths["prompt"]).name == "prompt.final.md"
    counts = _attempts_by_stop_reason([], run_root=tmp_path)
    assert counts["structuredOutputError"] == 1
    assert counts.get("cancelled", 0) == 0


def test_plain_cancel_without_structured_error_still_uses_a_fresh_session(
    tmp_path: Path,
) -> None:
    cancelled = dict(_load_fixture("cancelled.json"))
    cancelled["structuredOutputError"] = None
    runner = _queued_cli_runner([cancelled, _end_turn_envelope()])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = invocation(tmp_path)
    result = provider.invoke(bound)
    commands = runner.worker_commands
    assert "--resume" not in commands[1]
    assert _session_id_from_command(commands[1]) != bound.session_id
    assert result.receipt.attempt_retry_reason == "cancelled"


def _trace_with_search(command: list[str]) -> subprocess.CompletedProcess[str]:
    trace_path = Path(command[command.index("--output") + 1])
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    document = [
        {
            "session_id": command[2],
            "requested_model": "grok-4.6",
            "resolved_model": "grok-4.6-build",
        },
        {
            "tool_name": "WebSearch",
            "call_id": "call-kept",
            "arguments": {"query": "official documentation"},
            "result": [{"url": "https://example.com/kept"}],
            "status": "completed",
        },
    ]
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        content = json.dumps(document).encode()
        info = tarfile.TarInfo("trace/events.json")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    trace_path.write_bytes(raw.getvalue())
    return subprocess.CompletedProcess(command, 0, "{}", "")


def _runner_with_search(envelopes: list[dict[str, Any]]) -> Any:
    remaining = list(envelopes)

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            return _trace_with_search(command)
        if "--prompt-file" not in command:
            raise AssertionError(f"unexpected provider command {command!r}")
        if not remaining:
            raise AssertionError("worker invoked more times than envelopes queued")
        envelope = dict(remaining.pop(0))
        if "--session-id" in command:
            envelope["sessionId"] = command[command.index("--session-id") + 1]
        elif "--resume" in command:
            envelope["sessionId"] = command[command.index("--resume") + 1]
        return subprocess.CompletedProcess(
            command, 0, json.dumps(envelope, ensure_ascii=False), ""
        )

    return runner


def test_failed_structured_retry_keeps_trace_urls(tmp_path: Path) -> None:
    first = _load_fixture("cancelled.json")
    second = _load_fixture("cancelled-second.json")
    provider = GrokCLIProvider(
        runner=_runner_with_search([first, second]),
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "STRUCTURED_OUTPUT_ERROR"
    details = captured.value.details or {}
    urls = [
        url
        for row in details.get("tool_receipts") or []
        for url in row.get("result_urls") or []
    ]
    assert "https://example.com/kept" in urls


def test_controller_keeps_partial_trace_urls_on_the_branch(tmp_path: Path) -> None:
    def fail(_invocation: Any) -> Any:
        raise ProviderError(
            "STRUCTURED_OUTPUT_ERROR",
            "grok CLI envelope stopReason=cancelled after 5 turns "
            "(structuredOutputError: model did not produce structured output)",
            details={
                "retried": True,
                "stop_reason": "cancelled",
                "structured_output_error": "model did not produce structured output",
                "total_tokens": 12,
                "tool_receipts": [
                    {
                        "call_id": "call-kept",
                        "tool_name": "WebSearch",
                        "result_urls": ["https://example.com/kept"],
                    }
                ],
            },
        )

    result = ResearchController(
        ScriptedProvider(fail), RetentionStore(tmp_path)
    ).execute(request(), "run-structured-partial")
    assert result.state == "BLOCKED"
    assert result.failed_branches[0]["code"] == "STRUCTURED_OUTPUT_ERROR"
    assert any(
        "example.com/kept" in str(row.get("url")) for row in result.sources
    )
    assert result.attempts[0].tool_receipts[0]["call_id"] == "call-kept"
    retried = [
        event
        for event in result.journal_events
        if event["event_type"] == "attempt_retried"
    ]
    assert retried[0]["payload"]["reason"] == "structuredOutputError"
