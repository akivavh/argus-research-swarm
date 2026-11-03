"""A validated terminal pre-prompt error is negative submission evidence."""
import base64
from dataclasses import replace
import json

import pytest

from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_client_selected_controller import _hollow_envelope
from tests.test_issue_275_mcp_readiness import readiness
from tests.test_issue_278_host_followup import x_discovery, web_response
from tests.test_issue_278_mcp_integration import inject_infrastructure


def read(service, run_id, artifact):
    return json.loads(base64.b64decode(service.read_artifact(run_id, artifact)["data_base64"]))


def test_host_terminal_timeout_is_attempted_but_not_executed_through_sealed_readback(tmp_path, monkeypatch):
    inject_infrastructure(monkeypatch, ordinal=0, state={0: "timeout", 2: "timeout"})
    empty = {**_hollow_envelope(), "usage": {"total_tokens": 0}}
    provider = ScriptedProvider([empty, x_discovery("lens"), empty])
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run_id = service.start_research({"question": "Argus native pre-prompt boundary", "deliverable": "Exact evidence"},
        roster=minimal_qualified_roster(), idempotency_key="host-pre-prompt")["run_id"]
    service.supervise(run_id)
    receipt = read(service, run_id, "run-receipt-v1")
    block = read(service, run_id, "web-followup-v1")
    terminal = service.get_research(run_id, include_record=True)
    result = terminal["result"]
    assert len(provider.invocations) == len(result["attempts"]) == len(receipt["provider_receipts"]) == 3
    assert len(result["claims"]) == len(result["evidence"]) == 2
    assert block == receipt["web_followup"]
    assert block["executed_target_ids"] == []
    assert len(block["attempted_target_ids"]) == len(block["targets"]) == 2
    assert result["telemetry"]["web_followup"]["executed_target_ids"] == []
    assert block["coverage"] == "partial"
    host = result["attempts"][-1]
    assert host["attempt_id"] in block["pre_prompt_not_submitted_attempt_ids"]
    assert host["outcome"]["code"] == "MCP_READY_TIMEOUT"
    assert host["receipt"]["mcp_readiness"]["promptSubmitted"] is False and not host["tool_receipts"]
    assert all(row["outcome"] == "access_failed" and row["failure_code"] == "MCP_READY_TIMEOUT"
               and row["attempt_ids"] == [host["attempt_id"]] for row in block["targets"].values())
    assert block["metrics"]["run"]["provider_calls"] == block["metrics"]["run"]["invoked_attempts"] == 3
    assert block["metrics"]["run"]["observed_tokens"] == result["telemetry"]["budget_observed_tokens"] == 11
    assert service.verify_run(run_id)["valid"] is True


@pytest.mark.parametrize("code", ["MCP_READY_TIMEOUT", "MCP_READY_UNAVAILABLE", "MCP_READY_UNVERIFIED"])
def test_native_terminal_pre_prompt_codes_reuse_the_existing_validator(code):
    from types import SimpleNamespace
    from research_swarm.web_followup import _terminal_before_prompt
    from tests.test_issue_275_mcp_readiness import SID
    report = readiness(code)
    attempt = SimpleNamespace(session_id=SID, receipt={"mcp_readiness": report},
        outcome={"code": code, "details": {"mcp_readiness": report}})
    assert _terminal_before_prompt(attempt) is True
    report["sessionId"] = "00000000-0000-0000-0000-000000000999"
    assert _terminal_before_prompt(attempt) is False


def test_snapshot_false_without_a_matching_native_error_is_not_negative_proof():
    from types import SimpleNamespace
    from research_swarm.web_followup import _terminal_before_prompt
    from tests.test_issue_275_mcp_readiness import SID
    report = readiness("MCP_READY")
    attempt = SimpleNamespace(session_id=SID, receipt={"mcp_readiness": report},
        outcome={"code": "MCP_READY_TIMEOUT", "details": {"mcp_readiness": report}})
    assert report["promptSubmitted"] is False and _terminal_before_prompt(attempt) is False


@pytest.mark.parametrize("ready_snapshot", [False, True])
def test_ordinary_useful_host_result_counts_after_a_normal_ready_snapshot_false(tmp_path, monkeypatch, ready_snapshot):
    original = ScriptedProvider.invoke
    def invoke(provider, bound):
        value = original(provider, bound)
        if ready_snapshot and bound.phase_purpose == "web_followup":
            report = readiness("MCP_READY")
            report["sessionId"] = bound.session_id
            return replace(value, receipt=replace(value.receipt, mcp_readiness=report))
        return value
    monkeypatch.setattr(ScriptedProvider, "invoke", invoke)
    provider = ScriptedProvider(lambda bound: x_discovery("lens")
        if bound.phase_purpose == "discovery" else web_response(bound))
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run_id = service.start_research({"question": "Argus observed host response", "deliverable": "Exact dual evidence"},
        roster=minimal_qualified_roster(), idempotency_key="host-ready-positive")["run_id"]
    service.supervise(run_id)
    receipt = read(service, run_id, "run-receipt-v1")
    block = read(service, run_id, "web-followup-v1")
    assert len(provider.invocations) == 2 and len(block["executed_target_ids"]) == len(block["targets"]) == 2
    assert block["coverage"] == "complete" and all(row["outcome"] == "supported_web" for row in block["targets"].values())
    assert block == receipt["web_followup"]
    if ready_snapshot:
        assert receipt["provider_receipts"][-1]["mcp_readiness"]["promptSubmitted"] is False
    assert service.get_research(run_id)["state"] == "COMPLETED"
    assert service.verify_run(run_id)["valid"] is True
