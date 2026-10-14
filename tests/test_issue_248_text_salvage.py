"""Issue #248: salvage concatenated worker JSON left in envelope text.

When the grok CLI sets structuredOutput to null because the model emitted
concatenated objects, those objects live only in text. The last schema-valid
one is the worker answer, and the attempt receipt records that salvage.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    _parse_worker_output,
    physical_attempt_slug,
)
from tests.test_issue_94_cancelled_envelope import (
    _catalog,
    _end_turn_envelope,
    _queued_cli_runner,
)
from tests.test_runtime_contract_policy import empty_output, invocation

PARSE_ERROR = (
    "model output was not valid JSON: trailing characters at line 1 column 328"
)


def _concatenated(*objects: dict[str, Any], indent: int | None) -> str:
    parts = [
        json.dumps(obj, indent=indent, ensure_ascii=False) for obj in objects
    ]
    return "\n".join(parts)


def _envelope(
    text: str,
    *,
    structured_output: Any = None,
    error: str | None = PARSE_ERROR,
    camel: bool = True,
) -> str:
    if camel:
        document = {
            "stopReason": "end_turn",
            "num_turns": 2,
            "structuredOutput": structured_output,
            "structuredOutputError": error,
            "text": text,
        }
    else:
        document = {
            "stop_reason": "end_turn",
            "num_turns": 2,
            "structured_output": structured_output,
            "structured_output_error": error,
            "text": text,
        }
    return json.dumps(document, ensure_ascii=False)


def _five_answers() -> tuple[str, dict[str, Any]]:
    objects = [
        empty_output(summary=f"interim-{index}", stop_reason="starting retrieval")
        for index in range(1, 5)
    ]
    last = empty_output(
        summary="schema-valid-answer",
        stop_reason="Finished the assigned lens.",
    )
    objects.append(last)
    return _concatenated(*objects, indent=None), last


@pytest.mark.parametrize("indent", [None, 2])
def test_envelope_text_salvage_keeps_last_schema_valid_object(indent: int | None) -> None:
    objects = [
        empty_output(summary=f"interim-{index}", stop_reason="starting retrieval")
        for index in range(1, 5)
    ]
    last = empty_output(
        summary="schema-valid-answer",
        stop_reason="Finished the assigned lens.",
    )
    text = _concatenated(*objects, last, indent=indent)
    notes: list[dict[str, Any]] = []
    parsed = _parse_worker_output(_envelope(text), salvage_notes=notes)
    assert parsed == last
    assert notes == [
        {
            "source": "text",
            "reason": "structured_output_json_parse_error",
            "structured_output_error": PARSE_ERROR,
            "selected": "last_schema_valid",
            "json_value_count": 5,
        }
    ]


def test_snake_case_envelope_text_salvage_matches_camel_case() -> None:
    text, last = _five_answers()
    assert _parse_worker_output(_envelope(text, camel=False)) == last


def test_non_json_structured_output_error_does_not_read_text() -> None:
    text, _last = _five_answers()
    with pytest.raises(ProviderError) as captured:
        _parse_worker_output(
            _envelope(text, error="model did not produce structured output")
        )
    assert captured.value.code == "WORKER_OUTPUT_MISSING"
    assert "could not be parsed" in captured.value.message


def test_json_parse_error_without_a_worker_object_stays_missing() -> None:
    with pytest.raises(ProviderError) as captured:
        _parse_worker_output(_envelope("worker finished without a JSON object"))
    assert captured.value.code == "WORKER_OUTPUT_MISSING"


def test_present_structured_output_is_not_replaced_by_text() -> None:
    authoritative = empty_output(summary="authoritative")
    other = empty_output(summary="from text")
    parsed = _parse_worker_output(
        _envelope(json.dumps(other), structured_output=authoritative)
    )
    assert parsed == authoritative


def test_invoke_records_output_salvage_on_attempt_receipt(tmp_path: Path) -> None:
    text, last = _five_answers()
    envelope = json.loads(_envelope(text))
    runner = _queued_cli_runner([envelope])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = invocation(tmp_path)
    result = provider.invoke(bound)
    assert result.output.summary == last["summary"]
    assert result.output.stop_reason == last["stop_reason"]
    assert result.receipt.attempt_retried is False
    assert list(result.receipt.cli_stop_reasons) == ["end_turn"]
    assert result.receipt.output_salvage == {
        "source": "text",
        "reason": "structured_output_json_parse_error",
        "structured_output_error": PARSE_ERROR,
        "selected": "last_schema_valid",
        "json_value_count": 5,
    }
    assert len(runner.worker_commands) == 1
    receipt_path = (
        tmp_path / physical_attempt_slug(bound.attempt_id) / "receipt.json"
    )
    archived = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert archived["output_salvage"] == result.receipt.output_salvage


def test_normal_end_turn_receipt_records_no_text_salvage(tmp_path: Path) -> None:
    runner = _queued_cli_runner([_end_turn_envelope()])
    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=_catalog,
        allow_unisolated_test_provider=True,
    )
    bound = invocation(tmp_path)
    result = provider.invoke(bound)
    assert result.receipt.output_salvage is None
    assert len(runner.worker_commands) == 1
