"""A useful completion must retain the consumed MCP infrastructure allowance."""

import base64
import json

from research_swarm.controller import ControllerResult, ResearchController
from research_swarm.provider import ProviderError, ScriptedProvider
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_client_selected_controller import _librarian_envelope
from tests.test_issue_275_mcp_readiness import readiness


def test_useful_completion_retains_mcp_retry_through_checkpoint_and_seal(tmp_path):
    calls = []

    def timeout(bound):
        report = readiness("MCP_READY_TIMEOUT")
        report["sessionId"] = bound.session_id
        return ProviderError(
            "MCP_READY_TIMEOUT", "MCP handshake timed out before prompt",
            details={"mcp_readiness": report},
        )

    def script(bound):
        calls.append(bound)
        if len(calls) == 1:
            raise timeout(bound)
        assert len(calls) == 2, "the consumed infrastructure slot cannot dispatch again"
        envelope = _librarian_envelope(
            "https://example.invalid/mcp-retry-evidence",
            "The retained fixture proves that useful output followed the MCP retry.",
        )
        envelope["usage"] = {"input_tokens": 38, "output_tokens": 3, "total_tokens": 41}
        return envelope

    provider = ScriptedProvider(script)
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    started = service.start_research(
        {"question": "Does issue 275 retain the infrastructure retry after useful output?",
         "search_plan": {"default": "web_first"},  # Preserve this web-only MCP fixture's original objective.
         "deliverable": "Retain the useful evidence and consumed allowance."},
        roster=minimal_qualified_roster(), idempotency_key="mcp-retry-retention",
    )
    run_id = started["run_id"]
    service.supervise(run_id)
    catalog = service.catalog
    assert str(catalog.get_run(run_id, "owner", "client").state) == "COMPLETED"
    assert len(calls) == 2
    first, retry = calls
    assert retry.session_id == first.session_id and retry.resume is True
    assert retry.request == first.request and retry.branch == first.branch
    assert retry.incomplete_retry is False and retry.retry_instruction is None

    def read(artifact_id):
        return json.loads(base64.b64decode(
            service.read_artifact(run_id, artifact_id)["data_base64"]
        ))

    result = read("controller-result-v1")
    receipt = read("run-receipt-v1")
    checkpoint = catalog.load_checkpoint(run_id, "owner", "client")
    assert checkpoint is not None and len(result["claims"]) == 1
    assert result["attempts"][0]["outcome"]["code"] == "MCP_READY_TIMEOUT"
    assert result["attempts"][1]["status"] == "COMPLETED"
    assert len(receipt["provider_receipts"]) == 1  # timeout submitted no prompt
    assert receipt["provider_receipts"][0]["attempt_id"] == retry.attempt_id
    assert receipt["provider_receipts"][0]["session_id"] == first.session_id
    assert receipt["provider_receipts"][0]["total_tokens"] == 41
    assert receipt["usage_budget"]["actual"] == 41
    assert "controller-result-v1" in receipt["terminal_artifact_ids"]
    assert service.verify_run(run_id)["valid"] is True

    expected = {first.branch["branch_id"]: first.attempt_id}
    assert result["telemetry"].get("mcp_infrastructure_retries") == expected
    assert checkpoint["telemetry"].get("mcp_infrastructure_retries") == expected
    assert catalog.get_run(run_id, "owner", "client").result["telemetry"].get(
        "mcp_infrastructure_retries"
    ) == expected

    restored = ControllerResult.from_checkpoint(checkpoint)
    controller = ResearchController(provider)
    controller._restore_observed_budget(restored)
    branch = next(row for row in restored.branches if row.branch_id == first.branch["branch_id"])
    assert controller._maybe_plan_mcp_retry(
        restored, branch, restored.attempts[-1], timeout(retry), retry, in_flight=0,
    ) is None
    assert len(restored.attempts) == len(calls) == 2
    assert restored.telemetry["mcp_infrastructure_retries"] == expected
    assert restored.telemetry["budget_observed_tokens"] == 41
