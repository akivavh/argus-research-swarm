"""Issue #94: grok CLI stopReason=cancelled is retried once in place."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import uuid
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
from tests.test_dynamic_controller import output, request
from tests.test_runtime_contract_policy import (
    catalog_result,
    empty_output,
    invocation,
)
from tests.test_tool_policy_source_origin import _seal_receipt


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "issue94"


def _load_fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _end_turn_envelope(**changes: Any) -> dict[str, Any]:
    payload = empty_output()
    document = {
        "stopReason": "end_turn",
        "num_turns": 4,
        "structuredOutput": payload,
        "structuredOutputError": None,
        "sessionId": str(uuid.uuid4()),
        "text": json.dumps(payload, ensure_ascii=False),
        "usage": {"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
    }
    document.update(changes)
    return document


def _session_id_from_command(command: list[str]) -> str:
    if "--session-id" in command:
        return command[command.index("--session-id") + 1]
    if "--resume" in command:
        return command[command.index("--resume") + 1]
    raise AssertionError(f"worker command has no session id: {command!r}")


def _prompt_file_from_command(command: list[str]) -> str:
    return command[command.index("--prompt-file") + 1]


def _is_worker_command(command: list[str]) -> bool:
    return "--prompt-file" in command


def _trace_for_session(command: list[str]) -> subprocess.CompletedProcess[str]:
    trace_path = Path(command[command.index("--output") + 1])
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        content = json.dumps(
            {
                "session_id": command[2],
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6-build",
            }
        ).encode()
        info = tarfile.TarInfo("trace/events.json")
        info.size = len(content)
        archive.addfile(info, io.BytesIO(content))
    trace_path.write_bytes(raw.getvalue())
    return subprocess.CompletedProcess(command, 0, "{}", "")


def _catalog(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
    return catalog_result(command)


def _queued_cli_runner(envelopes: list[dict[str, Any]]) -> Any:
    remaining = list(envelopes)
    worker_commands: list[list[str]] = []

    def runner(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            return _trace_for_session(command)
        if not _is_worker_command(command):
            raise AssertionError(f"unexpected provider command {command!r}")
        worker_commands.append(list(command))
        if not remaining:
            raise AssertionError("worker invoked more times than envelopes queued")
        envelope = dict(remaining.pop(0))
        envelope["sessionId"] = _session_id_from_command(command)
        return subprocess.CompletedProcess(
            command, 0, json.dumps(envelope, ensure_ascii=False), ""
        )

    runner.worker_commands = worker_commands  # type: ignore[attr-defined]
    return runner


def test_cancelled_then_end_turn_retries_once_and_completes(tmp_path: Path) -> None:
    cancelled = _load_fixture("cancelled.json")
    assert cancelled["stopReason"] == "cancelled"
    assert cancelled["structuredOutput"] is None
    runner = _queued_cli_runner([cancelled, _end_turn_envelope()])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = invocation(tmp_path)
    result = provider.invoke(bound)
    commands = runner.worker_commands
    assert len(commands) == 1 + 1
    assert "--resume" not in commands[0]
    assert "--resume" in commands[1]
    first_session = _session_id_from_command(commands[0])
    assert first_session == bound.session_id
    assert commands[1][commands[1].index("--resume") + 1] == first_session
    assert _prompt_file_from_command(commands[0]) != _prompt_file_from_command(
        commands[1]
    )
    prompt_path = Path(_prompt_file_from_command(commands[0]))
    assert prompt_path.is_file()
    assert result.receipt.attempt_retried is True
    assert result.receipt.attempt_retry_reason == "structuredOutputError"
    assert result.receipt.session_id == first_session
    assert list(result.receipt.cli_stop_reasons) == ["cancelled", "end_turn"]
    attempt_dir = tmp_path / physical_attempt_slug(bound.attempt_id)
    retried = json.loads(
        (attempt_dir / "attempt-retried.json").read_text(encoding="utf-8")
    )
    assert retried["reason"] == "structuredOutputError"
    assert retried["stop_reason"] == "cancelled"
    assert retried["num_turns"] == 2
    assert retried["structured_output_error"] == (
        "model did not produce structured output"
    )
    stdout = json.loads((attempt_dir / "stdout.json").read_text(encoding="utf-8"))
    assert stdout["stopReason"] == "end_turn"
    first_stdout = json.loads(
        (attempt_dir / "stdout.retry-1.json").read_text(encoding="utf-8")
    )
    assert first_stdout["stopReason"] == "cancelled"


def test_controller_completed_attempt_emits_one_attempt_retried(
    tmp_path: Path,
) -> None:
    provider = ScriptedProvider(
        [
            {
                "output": output(),
                "attempt_retried": True,
                "attempt_retry_reason": "cancelled",
                "cli_stop_reasons": ("cancelled", "end_turn"),
            }
        ]
    )
    result = ResearchController(
        provider, RetentionStore(tmp_path)
    ).execute(request(), "run-cancelled-retry")
    assert result.state == "COMPLETED"
    retried = [
        event
        for event in result.journal_events
        if event["event_type"] == "attempt_retried"
    ]
    assert len(retried) == 1
    assert retried[0]["payload"]["reason"] == "cancelled"
    assert result.attempts[0].status == "COMPLETED"
    assert result.attempts[0].receipt["attempt_retried"] is True


def test_cancelled_twice_emits_worker_cancelled(tmp_path: Path) -> None:
    first = _load_fixture("cancelled.json")
    second = _load_fixture("cancelled-second.json")
    runner = _queued_cli_runner([first, second])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = invocation(tmp_path)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "STRUCTURED_OUTPUT_ERROR"
    assert captured.value.code != "WORKER_OUTPUT_MISSING"
    assert "2" in captured.value.message
    assert "model did not produce structured output" in captured.value.message
    assert len(runner.worker_commands) == 2
    assert captured.value.details is not None
    assert captured.value.details["retried"] is True
    assert captured.value.details["num_turns"] == 2


def test_end_turn_unparseable_stays_worker_output_missing_without_retry(
    tmp_path: Path,
) -> None:
    envelope = _load_fixture("end_turn_unparseable.json")
    assert envelope["stopReason"] == "end_turn"
    assert envelope["structuredOutput"] is None
    runner = _queued_cli_runner([envelope])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "WORKER_OUTPUT_MISSING"
    assert "could not be parsed" in captured.value.message
    assert len(runner.worker_commands) == 1
    assert captured.value.details is None or not captured.value.details.get("retried")


def test_run_receipt_counts_attempts_by_stop_reason(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "q", "deliverable": "d"},
        result_extra={
            "provider_receipts": [
                {
                    "attempt_id": "attempt:1",
                    "cli_stop_reasons": ["cancelled", "end_turn"],
                    "tool_receipts": [],
                },
                {
                    "attempt_id": "attempt:2",
                    "cli_stop_reasons": ["cancelled"],
                    "tool_receipts": [],
                },
            ]
        },
    )
    assert receipt["attempts_by_stop_reason"] == {
        "cancelled": 2,
        "end_turn": 1,
    }


def test_existing_provider_parse_still_treats_cancelled_text_as_missing() -> None:
    from research_swarm.provider import _parse_worker_output

    cancelled = _load_fixture("cancelled.json")
    with pytest.raises(ProviderError) as captured:
        _parse_worker_output(json.dumps(cancelled))
    assert captured.value.code == "WORKER_OUTPUT_MISSING"
