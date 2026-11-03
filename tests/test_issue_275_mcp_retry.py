"""One shared infrastructure resume preserves the physical ledger and task."""

from dataclasses import replace

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import ProviderError, ScriptedProvider
from tests.test_client_selected_controller import (
    _execute_two_member_panel, _librarian_envelope, _red_team_attempts,
    _red_team_invocations,
)
from tests.test_dynamic_controller import output
from tests.test_issue_275_mcp_readiness import audit, native_rows, readiness


def _panel(tmp_path, monkeypatch, states, *, max_tokens=None):
    original = ScriptedProvider.invoke
    ordinal = 0
    def injected(self, bound):
        nonlocal ordinal
        result = original(self, bound)
        if bound.branch["branch_id"] != "branch:roster:red-team":
            return result
        state = states[ordinal]
        ordinal += 1
        if state == "done":
            return result
        if state.startswith("invalid_ready"):
            from tests.test_issue_275_mcp_readiness import _invalid_ready_provider_invocation
            native, bound = _invalid_ready_provider_invocation(
                tmp_path, metered=state == "invalid_ready_metered", bound=bound,
            )
            return native.invoke(bound)
        if state == "clear_missing_output":
            from tests.test_issue_275_mcp_readiness import _native_provider_invocation
            native, bound = _native_provider_invocation(
                tmp_path, structured=False, connecting=False, bound=bound,
            )
            return native.invoke(bound)
        ready = readiness("MCP_READY_TIMEOUT" if state == "timeout" else "MCP_READY")
        ready["sessionId"] = bound.session_id
        if state == "timeout":
            raise ProviderError("MCP_READY_TIMEOUT", "MCP handshake timed out before prompt",
                                details={"mcp_readiness": ready})
        history, events = native_rows(state in {"connecting", "nonempty_connecting"})
        proof = audit(history, events)
        proof.update(session_id=bound.session_id, prompt_id=ready["promptId"])
        if state == "unverified":
            proof["state"] = "unverified"
        retained = replace(
            result.receipt, provider="grok-cli", total_tokens=41,
            usage_missing_reason=None, mcp_readiness=ready, mcp_history_audit=proof,
        )
        if state == "schema_error":
            raise ProviderError("STRUCTURED_OUTPUT_ERROR", "Unrecoverable schema output", details={
                "total_tokens": 41, "receipt": retained.to_dict(),
                "mcp_readiness": ready, "mcp_history_audit": proof,
            })
        return replace(result, receipt=retained)
    monkeypatch.setattr(ScriptedProvider, "invoke", injected)
    if max_tokens is not None:
        from tests import test_client_selected_controller as fixture
        original_request = fixture.request
        monkeypatch.setattr(fixture, "request", lambda **kw: original_request(
            **kw, usage_budget={"max_total_tokens": max_tokens},
        ))
    return _execute_two_member_panel(tmp_path, suffix="mcp275", script={
        "branch:roster:librarian": [_librarian_envelope(
            "https://example.invalid/policy", "The official source specifies the policy.")],
        "branch:roster:red-team": [
            _librarian_envelope("https://example.invalid/contrary", "A retained contrary source adds evidence.")
            if state == "nonempty_connecting"
            else {"output": output(stop_reason="in_progress")} if state != "done"
            else {"output": output(gaps=[{
                "gap_id": "no-contrary", "claim_id": None, "source_ids": [],
                "cause": "No contrary evidence was found.", "exact_action": "Keep the uncertainty.",
                "decision_change": "No extra claim.", "actionable": True,
            }])} for state in states
        ],
    })


def test_post_ready_native_connecting_empty_resumes_full_task_once(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["connecting", "done"])
    calls = _red_team_invocations(provider)
    attempts = _red_team_attempts(result)
    assert len(calls) == len(attempts) == 2
    first, retry = calls
    assert retry.session_id == first.session_id and retry.resume is True
    assert retry.request == first.request and retry.branch == first.branch
    assert retry.specialist_method == first.specialist_method
    assert retry.allowed_native_tools == first.allowed_native_tools
    assert retry.incomplete_retry is False and retry.retry_instruction is None
    assert retry.contract_retry_code is None and retry.empty_end_turn_resume is False
    assert attempts[0].outcome["code"] == "MCP_CONNECTING_DURING_ATTEMPT"
    assert attempts[0].receipt["total_tokens"] == 41
    assert ResearchController._contract_retry_miss_count(result, first.branch["branch_id"]) == 0


@pytest.mark.parametrize("states", [
    ["timeout", "connecting", "done"], ["connecting", "timeout", "done"],
    ["connecting", "connecting", "done"],
])
def test_timeout_and_post_ready_reminder_share_one_slot_no_third_call(tmp_path, monkeypatch, states):
    result, provider = _panel(tmp_path, monkeypatch, states)
    assert len(_red_team_invocations(provider)) == 2
    assert len(_red_team_attempts(result)) == 2
    assert _red_team_attempts(result)[1].status == "FAILED"


def test_unknown_history_stops_without_empty_ladder_or_infrastructure_retry(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["unverified", "done"])
    assert len(_red_team_invocations(provider)) == 1
    assert _red_team_attempts(result)[0].outcome["code"] == "MCP_HISTORY_UNVERIFIED"


def test_genuine_empty_uses_existing_ladder_without_infrastructure_slot(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["clear", "done"])
    calls = _red_team_invocations(provider)
    assert len(calls) == 2 and calls[1].incomplete_retry is True
    assert _red_team_attempts(result)[0].outcome["code"] == "INITIAL_PHASE_EMPTY"
    assert result.telemetry.get("mcp_infrastructure_retries", {}) == {}


def test_nonempty_work_keeps_native_diagnostic_without_forcing_retry(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["nonempty_connecting", "done"])
    assert len(_red_team_invocations(provider)) == 1
    attempt = _red_team_attempts(result)[0]
    assert attempt.receipt["mcp_history_audit"]["state"] == "connecting"
    assert attempt.receipt["tool_receipts"]
    assert attempt.status == "COMPLETED"
    assert result.telemetry.get("mcp_infrastructure_retries", {}) == {}


def test_unrecoverable_schema_failure_keeps_first_call_receipt_and_no_retry(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["schema_error", "done"])
    attempt = _red_team_attempts(result)[0]
    assert len(_red_team_invocations(provider)) == 1
    assert attempt.receipt["total_tokens"] == 41
    assert any(row.get("attempt_id") == attempt.attempt_id and row.get("total_tokens") == 41
               for row in result.provider_receipts)


def test_post_ready_retry_preserves_usage_and_stops_at_sealed_budget(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["connecting", "done"], max_tokens=41)
    assert len(_red_team_invocations(provider)) == 1
    assert result.telemetry["budget_observed_tokens"] >= 41
    assert result.telemetry["budget_stop_reason"] == "USAGE_BUDGET_EXHAUSTED"


def test_infrastructure_failure_does_not_reduce_the_five_genuine_empty_slots(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["timeout", *(["clear"] * 5), "done"])
    assert len(_red_team_invocations(provider)) == 6
    assert ResearchController._contract_retry_miss_count(result, "branch:roster:red-team") == 5


def test_checkpoint_rebuild_of_infrastructure_retry_also_has_full_task_flags(tmp_path, monkeypatch):
    original = ResearchController._build_provider_invocation
    rebuilt = []
    def observe(self, result, branch, attempt):
        bound = original(self, result, branch, attempt)
        if attempt.retry_of_attempt_id and result.telemetry.get("mcp_infrastructure_retries", {}).get(branch.branch_id) == attempt.retry_of_attempt_id:
            rebuilt.append(bound)
        return bound
    monkeypatch.setattr(ResearchController, "_build_provider_invocation", observe)
    _panel(tmp_path, monkeypatch, ["connecting", "done"])
    assert rebuilt and all(bound.resume and not bound.incomplete_retry
                           and bound.retry_instruction is None for bound in rebuilt)


@pytest.mark.parametrize("metered", [True, False])
def test_invalid_ready_usage_stops_dispatch_and_survives_checkpoint_once(tmp_path, monkeypatch, metered):
    state = "invalid_ready_metered" if metered else "invalid_ready_unknown"
    result, provider = _panel(tmp_path, monkeypatch, [state, "done"], max_tokens=41)
    assert len(_red_team_invocations(provider)) == 1
    assert result.telemetry["budget_stop_reason"] == (
        "USAGE_BUDGET_EXHAUSTED" if metered else "USAGE_UNOBSERVED"
    )
    before = result.telemetry["budget_observed_tokens"]
    controller = ResearchController(provider)
    controller._restore_observed_budget(result)
    controller._restore_observed_budget(result)
    assert result.telemetry["budget_observed_tokens"] == before == (41 if metered else 0)
    assert result.telemetry.get("mcp_infrastructure_retries", {}) == {}


def test_clear_native_missing_output_keeps_the_failed_physical_receipt_before_retry(tmp_path, monkeypatch):
    result, provider = _panel(tmp_path, monkeypatch, ["clear_missing_output", "done"])
    first = _red_team_attempts(result)[0]
    assert first.outcome["code"] == "WORKER_OUTPUT_MISSING"
    assert first.receipt["total_tokens"] == 41
    assert first.receipt["mcp_history_audit"]["state"] == "clear"
    rows = [row for row in result.provider_receipts if row.get("attempt_id") == first.attempt_id]
    assert len(rows) == 1 and rows[0] == first.receipt
    assert result.telemetry["budget_observed_tokens"] == 41
