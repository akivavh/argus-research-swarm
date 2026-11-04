"""Native MCP proof is infrastructure evidence; model/tool prose is not."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.mcp_readiness import read_native_mcp_audit, validate_mcp_readiness
from research_swarm.provider import GrokCLIProvider, ProviderError, ResourceEnvelope, physical_attempt_slug, verify_grok_provider_preflight_receipt
from tests.test_runtime_contract_policy import invocation, catalog_result, empty_output
from research_swarm.provider import _build_prompt, ProviderProcessCancelled

SID = "00000000-0000-0000-0000-000000000275"
PID = "00000000-0000-0000-0000-000000000276"
PROMPT = "The complete current lens task."
SERVER = "paper-search-mcp"
CHECKED = "2026-11-02T20:00:00.000Z"


def readiness(code="MCP_READY"):
    value = {
        "schemaVersion": "mcp-readiness.v1", "sessionId": SID,
        "code": code, "phase": "before_prompt", "promptSubmitted": False,
        "checkedAt": CHECKED, "waitMs": 120000 if code == "MCP_READY_TIMEOUT" else 3000, "timeoutMs": 120000,
        "requiredServers": [SERVER], "sessionMcpResolved": code == "MCP_READY",
        "servers": [{"name": SERVER, "status": "connected" if code == "MCP_READY" else "pending"}],
    }
    if code == "MCP_READY":
        value["promptId"] = PID
    return value


def validate(envelope, **kwargs):
    return validate_mcp_readiness(
        [envelope], session_id=SID, expected_servers=(SERVER,), **kwargs,
    )


def test_native_ready_requires_valid_terminal_envelope():
    value = readiness()
    assert validate({"sessionId": SID, "stopReason": "end_turn", "mcpReadiness": value}) == value
    assert validate({"structuredOutput": {"mcpReadiness": value}}) is None
    assert validate({"text": json.dumps({"mcpReadiness": value})}) is None
    assert validate_mcp_readiness(
        [{"sessionId": SID, "stopReason": "end_turn", "mcpReadiness": value}] * 2,
        session_id=SID, expected_servers=(SERVER,),
    ) is None


@pytest.mark.parametrize("field,bad", [
    ("sessionId", PID), ("promptSubmitted", 0), ("waitMs", True),
    ("timeoutMs", 120001), ("checkedAt", "yesterday"), ("phase", "after_prompt"),
    ("requiredServers", [SERVER, SERVER]), ("sessionMcpResolved", False),
    ("servers", [{"name": SERVER, "status": "pending"}]),
    ("servers", [{"name": "unsealed", "status": "connected"}]),
    ("promptId", None),
    ("code", []), ("servers", [{"name": SERVER, "status": []}]),
])
def test_contradictory_or_unbound_ready_is_not_proof(field, bad):
    value = readiness()
    value[field] = bad
    assert validate({"sessionId": SID, "stopReason": "end_turn", "mcpReadiness": value}) is None


def test_pre_prompt_timeout_requires_error_envelope_and_no_prompt_id():
    value = readiness("MCP_READY_TIMEOUT")
    envelope = {"type": "error", "message": "MCP_READY_TIMEOUT", "mcpReadiness": value}
    assert validate(envelope, require_error=True) == value
    assert validate({"text": "MCP_READY_TIMEOUT", "mcpReadiness": value}, require_error=True) is None
    value["promptId"] = PID
    assert validate(envelope, require_error=True) is None


def native_rows(connecting=True):
    warning = (
        "<system-reminder>\nMCP servers currently connecting (tools will become available shortly):\n"
        f"- {SERVER}\n\nDo not attempt to use tools from these servers yet. "
        "If the user's request likely requires one of these servers, "
        "mention that the server is still connecting and proceed with "
        "what you can do in the meantime.\n</system-reminder>"
    )
    history = [{"type": "user", "prompt_index": 0, "content": [{"type": "text", "text": PROMPT}]}]
    events = [{"type": "turn_started", "session_id": SID, "turn_number": 0,
               "conversation_message_count": 0, "ts": "2026-11-02T20:00:00.001Z"}]
    events.append({"type": "prompt_identity_bound", "session_id": SID, "prompt_id": PID,
                   "prompt_index": 0, "ts": "2026-11-02T20:00:00.001Z"})
    if connecting:
        history.append({"type": "user", "synthetic_reason": "system_reminder",
                        "content": [{"type": "text", "text": warning}]})
        events.append({"type": "mcp_connecting_reminder_injected", "session_id": SID,
                       "prompt_id": PID, "prompt_index": 0, "servers": [SERVER],
                       "reminder_sha256": hashlib.sha256(warning.encode()).hexdigest(),
                       "ts": "2026-11-02T20:00:00.002Z"})
    history.append({"type": "assistant", "content": "An empty plan.", "tool_calls": []})
    events.append({"type": "turn_ended", "outcome": "completed", "ts": "2026-11-02T20:00:00.003Z"})
    return history, events


def native_archive(history, events, *, extras=(), metadata_sid=None, session_id=SID):
    files = [
        (f"{session_id}/export_metadata.json", json.dumps({"session_id": metadata_sid or session_id, "exported_at": "2026-11-02T20:00:01Z"}).encode()),
        (f"{session_id}/chat_history.jsonl", ("\n".join(map(json.dumps, history)) + "\n").encode()),
        (f"{session_id}/events.jsonl", ("\n".join(map(json.dumps, events)) + "\n").encode()),
        *extras,
    ]
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in files:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def audit(history, events, **kwargs):
    return read_native_mcp_audit(
        native_archive(history, events, **kwargs), session_id=SID,
        readiness=readiness(), prompt=PROMPT, expected_servers=(SERVER,),
        envelope=ResourceEnvelope(),
    )


def test_post_ready_reminder_needs_native_pair_and_retains_coordinates():
    history, events = native_rows()
    report = audit(history, events)
    assert report["state"] == "connecting"
    assert report["prompt_id"] == PID and report["prompt_index"] == 0
    assert report["history_lines"] == [2] and report["event_lines"] == [3]
    assert report["members"]["history"]["name"] == f"{SID}/chat_history.jsonl"
    assert len(report["trace_sha256"]) == 64


@pytest.mark.parametrize("mutation", ["history_only", "event_only", "wrong_hash", "wrong_prompt", "wrong_turn", "wrong_role"])
def test_incomplete_native_pair_is_unknown_not_an_extra_retry(mutation):
    history, events = native_rows()
    if mutation == "history_only":
        events.pop(2)
    elif mutation == "event_only":
        history.pop(1)
    elif mutation == "wrong_hash":
        events[2]["reminder_sha256"] = "0" * 64
    elif mutation == "wrong_prompt":
        events[2]["prompt_id"] = SID
    elif mutation == "wrong_turn":
        events[2]["prompt_index"] = 1
    else:
        history[1]["type"] = "assistant"
    assert audit(history, events)["state"] == "unverified"


def test_model_tool_and_user_quotes_cannot_spoof_native_infrastructure():
    history, events = native_rows(False)
    quoted_history, quoted_events = native_rows()
    history[-1]["content"] = "MCP servers currently connecting\n" + json.dumps(quoted_events[1:3])
    history.insert(1, {"type": "tool_result", "content": quoted_history[1]["content"][0]["text"]})
    history.insert(2, {"type": "user", "content": quoted_history[1]["content"]})
    report = audit(history, events)
    assert report["state"] == "clear"


def test_clear_turn_requires_its_native_prompt_identity_not_just_the_clock():
    history, events = native_rows(False)
    wrong = readiness()
    wrong["promptId"] = "00000000-0000-0000-0000-000000000999"
    report = read_native_mcp_audit(
        native_archive(history, events), session_id=SID, readiness=wrong,
        prompt=PROMPT, expected_servers=(SERVER,), envelope=ResourceEnvelope(),
    )
    assert report["state"] == "unverified"


@pytest.mark.parametrize("connecting", [False, True])
def test_legacy_turn_without_native_prompt_identity_is_unknown(connecting):
    history, events = native_rows(connecting)
    events.pop(1)
    assert audit(history, events)["state"] == "unverified"


@pytest.mark.parametrize("damage", ["duplicate", "unsafe", "wrong_identity", "truncated", "prior_turn"])
def test_unauditable_or_prior_turn_trace_cannot_authorize_spend(damage):
    history, events = native_rows()
    kwargs = {}
    if damage == "duplicate":
        kwargs["extras"] = [(f"{SID}/events.jsonl", b"{}\n")]
    elif damage == "unsafe":
        kwargs["extras"] = [(f"{SID}/../events.jsonl", b"{}\n")]
    elif damage == "wrong_identity":
        kwargs["metadata_sid"] = PID
    elif damage == "truncated":
        events.pop()
    else:
        events[0]["ts"] = "2026-11-01T20:00:00Z"
    assert audit(history, events, **kwargs)["state"] == "unverified"


def test_strict_command_is_opt_in_for_every_tool_contract(tmp_path):
    bound = invocation(tmp_path)
    assert "--require-mcp-ready" not in GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")
    provider = GrokCLIProvider(require_mcp_ready=True)
    for contract in ("WEB", "ASSIGNED", "NONE"):
        command = provider.build_command(replace(bound, tool_contract=contract), tmp_path / "prompt.md")
        assert command[command.index("--mcp-ready-timeout-secs") + 1] == "120"
        assert "--require-mcp-ready" in command
        assert "--permission-mode" in command and "--sandbox" in command


def fixture_provider(runner, *, strict_help=True):
    def catalog(command, **kwargs):
        result = catalog_result(command)
        if strict_help and "--help" in command:
            result.stdout += "\n--require-mcp-ready\n--mcp-ready-timeout-secs <SECONDS>\n"
        return result
    return GrokCLIProvider(
        runner=runner, catalog_runner=catalog, allow_unisolated_test_provider=True,
        require_mcp_ready=True,
    )


def test_opt_in_missing_capability_blocks_before_invocation(tmp_path):
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        raise AssertionError("inference must be blocked")
    provider = fixture_provider(runner, strict_help=False)
    with pytest.raises(ProviderError, match="MCP") as captured:
        provider.invoke(invocation(tmp_path))
    assert captured.value.code == "BLOCKED_MCP_READINESS_CAPABILITY"
    assert calls == []


def test_strict_preflight_retains_and_revalidates_capability(tmp_path):
    provider = fixture_provider(lambda *a, **k: None)
    receipt = provider.preflight()
    assert receipt["mcp_readiness_capability"]["timeout_ms"] == 120000
    verify_grok_provider_preflight_receipt(receipt)


@pytest.mark.parametrize("code", ["MCP_READY_TIMEOUT", "MCP_READY_UNAVAILABLE", "MCP_READY_UNVERIFIED"])
@pytest.mark.parametrize("trace_state", ["retained", "missing", "nonzero", "timeout", "oserror", "invalid", "foreign"])
def test_pre_prompt_failure_keeps_refusal_and_best_effort_trace(tmp_path, code, trace_state):
    calls = []
    bound = replace(invocation(tmp_path), session_id=SID)
    history, events = native_rows(False)
    raw = native_archive(history, events, session_id=PID if trace_state == "foreign" else SID)

    def runner(command, **kwargs):
        calls.append(command)
        if len(command) > 1 and command[1] == "trace":
            assert command[2] == bound.session_id
            assert "--local" in command
            assert kwargs["timeout"] <= 120
            if trace_state == "timeout":
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            if trace_state == "oserror":
                raise OSError("fixture export unavailable")
            if trace_state in {"retained", "foreign", "invalid"}:
                Path(command[command.index("--output") + 1]).write_bytes(
                    b"invalid native archive" if trace_state == "invalid" else raw
                )
            return subprocess.CompletedProcess(command, 2 if trace_state == "nonzero" else 0, "", "")
        report = readiness(code)
        return subprocess.CompletedProcess(command, 1, json.dumps({
            "type": "error", "message": code, "mcpReadiness": report,
        }), "")
    with pytest.raises(ProviderError) as captured:
        fixture_provider(runner).invoke(bound)
    error = captured.value
    assert error.code == code and error.ambiguous is False
    assert len(calls) == 2
    assert sum(len(command) > 1 and command[1] == "trace" for command in calls) == 1
    assert sum("--require-mcp-ready" in command for command in calls) == 1
    assert "total_tokens" not in error.details
    assert "receipt" not in error.details
    directory = tmp_path / physical_attempt_slug(bound.attempt_id)
    terminal = json.loads((directory / "terminal.json").read_text())
    assert terminal["state"] == "mcp_not_ready" and terminal["mcp_readiness"]["code"] == code
    assert terminal["exit_code"] == 1
    assert not (directory / "receipt.json").exists()
    reconciliation = json.loads((directory / "reconciliation.json").read_text())
    assert reconciliation["session_id"] == bound.session_id
    assert reconciliation["attempt_id"] == bound.attempt_id
    assert reconciliation["reason"] == "mcp_not_ready"
    assert reconciliation["trace_exported"] is (trace_state == "retained")
    if trace_state == "retained":
        assert (directory / "trace.tar.gz").read_bytes() == raw
        assert reconciliation["trace_sha256"] == hashlib.sha256(raw).hexdigest()
    elif trace_state in {"timeout", "oserror", "invalid", "foreign"}:
        assert reconciliation["trace_export_error"] == {
            "timeout": "TimeoutExpired", "oserror": "OSError",
            "invalid": "ProviderError", "foreign": "ProviderError",
        }[trace_state]


def _native_provider_invocation(tmp_path, *, structured=True, cancelled=False, salvage_text=False,
                                connecting=True, bound=None):
    bound = bound or replace(invocation(tmp_path), session_id=SID)
    history, events = native_rows(connecting)
    for row in events:
        if "session_id" in row:
            row["session_id"] = bound.session_id
    ready = readiness()
    ready["sessionId"] = bound.session_id
    history[0]["content"][0]["text"] = _build_prompt(bound).strip()
    history[-1]["model_id"] = "grok-4.6-build"
    raw = native_archive(history, events, session_id=bound.session_id)
    def runner(command, **kwargs):
        if len(command) > 1 and command[1] == "trace":
            Path(command[command.index("--output") + 1]).write_bytes(raw)
            return subprocess.CompletedProcess(command, 0, "{}", "")
        envelope = {"sessionId": bound.session_id, "stopReason": "end_turn", "mcpReadiness": ready,
                    "usage": {"input_tokens": 38, "output_tokens": 3, "total_tokens": 41},
                    "text": "The MCP servers are still connecting."}
        if structured:
            envelope["structured_output"] = empty_output(stop_reason="in_progress")
        if cancelled:
            envelope["stopReason"] = "cancelled"
            envelope["structured_output_error"] = "model did not produce structured output"
        if salvage_text:
            envelope["structured_output"] = None
            envelope["structured_output_error"] = "invalid JSON: trailing characters"
            envelope["text"] = json.dumps(empty_output(summary="Recovered native payload"))
        return subprocess.CompletedProcess(command, 0, json.dumps(envelope), "")
    return fixture_provider(runner), bound


def test_provider_native_trace_and_receipt_preserve_post_ready_diagnostic_and_usage(tmp_path):
    provider, bound = _native_provider_invocation(tmp_path)
    result = provider.invoke(bound)
    assert result.receipt.mcp_history_audit["state"] == "connecting"
    assert result.receipt.total_tokens == 41
    directory = tmp_path / physical_attempt_slug(bound.attempt_id)
    terminal = json.loads((directory / "terminal.json").read_text())
    assert terminal["mcp_history_audit"] == result.receipt.mcp_history_audit
    assert "mcp_readiness" not in replace(result.receipt, mcp_readiness=None).to_dict()
    recovered = provider.reconcile(SID, trace_dir=tmp_path)
    assert recovered.mcp_readiness == result.receipt.mcp_readiness
    assert recovered.mcp_history_audit == result.receipt.mcp_history_audit


def test_missing_worker_output_still_records_actual_post_ready_usage_in_receipt(tmp_path):
    provider, bound = _native_provider_invocation(tmp_path, structured=False)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "MCP_CONNECTING_DURING_ATTEMPT"
    receipt = captured.value.details["receipt"]
    assert receipt["total_tokens"] == 41 and receipt["attempt_id"] == bound.attempt_id
    assert receipt["mcp_history_audit"]["state"] == "connecting"
    assert receipt["observed_backend_model"] == "grok-4.6-build"


def test_strict_cancellation_cannot_retry_before_exporting_native_history(tmp_path):
    provider, bound = _native_provider_invocation(tmp_path, structured=False, cancelled=True)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "STRUCTURED_OUTPUT_ERROR"
    directory = tmp_path / physical_attempt_slug(bound.attempt_id)
    assert not (directory / "attempt-retried.json").exists()
    assert captured.value.details["mcp_history_audit"]["state"] == "connecting"
    assert captured.value.details["total_tokens"] == 41


def test_strict_schema_error_preserves_recoverable_payload_without_another_command(tmp_path):
    provider, bound = _native_provider_invocation(tmp_path, structured=False, cancelled=True, salvage_text=True)
    result = provider.invoke(bound)
    assert result.output.summary == "Recovered native payload"
    assert result.receipt.output_salvage
    assert result.receipt.provider_call_count == 1 and result.receipt.attempt_retried is False
    assert result.receipt.total_tokens == 41
    assert result.receipt.mcp_history_audit["state"] == "connecting"
    assert not (tmp_path / physical_attempt_slug(bound.attempt_id) / "attempt-retried.json").exists()


def test_real_operator_cancel_stays_cancelled_without_infrastructure_recovery(tmp_path):
    calls = []
    def runner(command, **kwargs):
        calls.append(command)
        raise ProviderProcessCancelled(
            stdout=json.dumps({"stopReason": "cancelled", "usage": {"total_tokens": 41},
                               "mcpReadiness": readiness()}), stderr="", termination="fixture_tree_terminated",
            drain="complete",
        )
    bound = replace(invocation(tmp_path), session_id=SID)
    with pytest.raises(ProviderError) as captured:
        fixture_provider(runner).invoke(bound)
    assert captured.value.code == "RUN_CANCELLED"
    assert captured.value.details["total_tokens"] == 41
    assert len(calls) == 1
    terminal = json.loads((tmp_path / physical_attempt_slug(bound.attempt_id) / "terminal.json").read_text())
    assert terminal["state"] == "cancelled"


def _invalid_ready_provider_invocation(tmp_path, *, metered, bound=None):
    bound = bound or replace(invocation(tmp_path), session_id=SID)
    report = readiness()
    report.update(sessionId=bound.session_id, promptId="invalid-native-prompt-id")
    def runner(command, **kwargs):
        assert command[1] != "trace", "an invalid readiness envelope must retain usage before exit"
        envelope = {"sessionId": bound.session_id, "stopReason": "end_turn",
                    "mcpReadiness": report, "structured_output": empty_output()}
        if metered:
            envelope["usage"] = {"input_tokens": 38, "output_tokens": 3, "total_tokens": 41}
        return subprocess.CompletedProcess(command, 0, json.dumps(envelope), "")
    return fixture_provider(runner), bound


@pytest.mark.parametrize("metered", [True, False])
def test_invalid_ready_retains_native_usage_or_explicit_unknown_before_exit(tmp_path, metered):
    provider, bound = _invalid_ready_provider_invocation(tmp_path, metered=metered)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    error = captured.value
    assert error.code == "MCP_READY_UNVERIFIED"
    assert error.details["total_tokens"] == (41 if metered else None)
    assert bool(error.details["usage_missing_reason"]) is not metered
    terminal = json.loads((tmp_path / physical_attempt_slug(bound.attempt_id) / "terminal.json").read_text())
    assert terminal["usage"]["total_tokens"] == (41 if metered else None)
