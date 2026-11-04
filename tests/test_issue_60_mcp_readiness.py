"""TEAM readiness uses the closed server set in its native isolation capture."""

import copy
import hashlib
import json
import subprocess
from dataclasses import replace

import pytest

from research_swarm.provider import (
    GrokCLIProvider, ProviderError, _canonical_bytes, verify_grok_provider_preflight_receipt,
)
from tests.test_issue_60_trace_authorization import _captured_provider, _board_record
from tests.test_issue_275_mcp_readiness import _native_provider_invocation, readiness, SID
from tests.test_runtime_contract_policy import invocation

PAPER = "paper-search-mcp"
BOARD = "team-board"


def _ready_provider(tmp_path, *, board=True):
    provider = _captured_provider(tmp_path, _board_record(), board=board)
    original = provider._catalog_runner

    def catalog(command, **kwargs):
        result = original(command, **kwargs)
        if "--help" in command:
            result.stdout += "\n--require-mcp-ready\n--mcp-ready-timeout-secs <SECONDS>\n"
        return result

    provider._catalog_runner = catalog
    provider.require_mcp_ready = True
    return provider


@pytest.mark.parametrize("board", [False, True])
def test_readiness_preflight_names_exactly_the_sealed_native_servers(tmp_path, board):
    provider = _ready_provider(tmp_path, board=board)
    receipt = provider.preflight()
    expected = [PAPER, BOARD] if board else [PAPER]
    assert list(provider._isolation_context.allowlisted_mcp_servers) == expected
    assert receipt["mcp_readiness_capability"]["required_servers"] == expected
    verify_grok_provider_preflight_receipt(receipt)


@pytest.mark.parametrize("servers", [[PAPER], [PAPER, "foreign"], [PAPER, BOARD, "foreign"]])
def test_team_preflight_rejects_missing_or_foreign_servers_even_when_rehashed(tmp_path, servers):
    receipt = copy.deepcopy(_ready_provider(tmp_path).preflight())
    receipt["mcp_readiness_capability"]["required_servers"] = servers
    receipt.pop("sha256")
    receipt["sha256"] = hashlib.sha256(_canonical_bytes(receipt)).hexdigest()
    with pytest.raises(ProviderError) as captured:
        verify_grok_provider_preflight_receipt(receipt)
    assert captured.value.code == "BLOCKED_MCP_READINESS_CAPABILITY"


def test_team_native_readiness_and_reconciliation_retain_both_servers(tmp_path):
    provider = _ready_provider(tmp_path / "context")
    bound = replace(invocation(tmp_path), session_id=SID, topology="TEAM", host_member_id="librarian")
    native, bound = _native_provider_invocation(tmp_path, connecting=False, bound=bound)

    def runner(command, **kwargs):
        result = native._runner(command, **kwargs)
        if len(command) > 1 and command[1] == "trace":
            return result
        envelope = json.loads(result.stdout)
        report = envelope["mcpReadiness"]
        report["requiredServers"] = [PAPER, BOARD]
        report["servers"].append({"name": BOARD, "status": "connected"})
        return subprocess.CompletedProcess(command, result.returncode, json.dumps(envelope), result.stderr)

    provider._runner = runner
    result = provider.invoke(bound)
    assert result.receipt.mcp_readiness["requiredServers"] == [PAPER, BOARD]
    assert result.receipt.mcp_history_audit["state"] == "clear"
    assert result.receipt.total_tokens == 41
    recovered = provider.reconcile(bound.session_id, trace_dir=tmp_path)
    assert recovered.mcp_readiness == result.receipt.mcp_readiness
    assert recovered.mcp_history_audit == result.receipt.mcp_history_audit

    def forbidden(*args, **kwargs):
        raise AssertionError("Archived TEAM readiness must not probe the current home or binary.")

    reader = GrokCLIProvider(
        executable=str(tmp_path / "unavailable-grok.exe"), runner=forbidden,
        catalog_runner=forbidden, allow_unisolated_test_provider=True, require_mcp_ready=True,
    )
    archived = reader.reconcile(bound.session_id, trace_dir=tmp_path)
    assert archived.mcp_readiness == result.receipt.mcp_readiness
    assert archived.mcp_history_audit == result.receipt.mcp_history_audit


def test_team_pre_prompt_timeout_keeps_its_native_classification(tmp_path):
    provider = _ready_provider(tmp_path / "context")
    bound = replace(invocation(tmp_path), session_id=SID, topology="TEAM", host_member_id="librarian")
    report = readiness("MCP_READY_TIMEOUT")
    report["requiredServers"] = [PAPER, BOARD]
    report["servers"].append({"name": BOARD, "status": "pending"})

    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, json.dumps({
            "type": "error", "message": "MCP_READY_TIMEOUT", "mcpReadiness": report,
        }), "")

    provider._runner = runner
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "MCP_READY_TIMEOUT"
    assert captured.value.details["mcp_readiness"] == report
    assert "total_tokens" not in captured.value.details
