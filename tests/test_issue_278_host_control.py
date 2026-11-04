"""Host pass uses existing halt/recovery contracts and real byte boundaries."""
from dataclasses import replace
import base64
import json

import pytest

from research_swarm.provider import ProviderError, ScriptedProvider, _build_prompt
from tests.test_issue_278_host_followup import execute_host, web_response


def test_budget_halt_before_host_keeps_every_target_explicitly_unattempted(tmp_path):
    result, provider, _ = execute_host(tmp_path, usage_budget={"max_total_tokens": 11})
    assert len(provider.invocations) == 1 and len(result.claims) == 2
    assert result.telemetry["budget_stop_reason"] == "USAGE_BUDGET_EXHAUSTED"
    block = result.telemetry["web_followup"]
    assert len(block["targets"]) == 2 and block["coverage"] == "partial"
    assert all(r["outcome"] == "skipped_budget" and not r["attempt_ids"] for r in block["targets"].values())


def test_unknown_live_usage_stops_host_without_losing_discovery(tmp_path, monkeypatch):
    original = ScriptedProvider.invoke
    def unknown(provider, invocation):
        value = original(provider, invocation)
        return replace(value, receipt=replace(value.receipt, provider="grok-cli", total_tokens=None,
            usage_missing_reason="USAGE_UNOBSERVED"))
    monkeypatch.setattr(ScriptedProvider, "invoke", unknown)
    result, provider, _ = execute_host(tmp_path, provider_kind="grok_cli_live", test_mode=False,
                                       usage_budget={"max_total_tokens": 100})
    assert len(provider.invocations) == 1 and len(result.claims) == 2
    assert result.telemetry["budget_stop_reason"] == "USAGE_UNOBSERVED"
    assert all(r["outcome"] == "skipped_budget" for r in result.telemetry["web_followup"]["targets"].values())


def test_cancel_during_host_keeps_original_evidence_and_explicit_pending_outcomes(tmp_path):
    def cancelled(bound):
        raise ProviderError("RUN_CANCELLED", "operator stopped host follow-up", details={"total_tokens": 5})
    result, provider, _ = execute_host(tmp_path, cancelled)
    assert result.state == "CANCELLED" and len(provider.invocations) == 2
    assert len(result.claims) == len(result.evidence) == 2
    assert all(r["outcome"] == "cancelled" for r in result.telemetry["web_followup"]["targets"].values())
    assert result.telemetry["web_followup"]["coverage"] == "partial"
    from research_swarm.web_followup import receipt_block
    assert receipt_block(result.to_dict(), None)["metrics"]["run"]["observed_tokens"] == 16


def _large_discovery(monkeypatch, *, chars, count):
    from tests import test_issue_278_host_followup as fixture
    original = fixture.x_discovery
    def large(member, ignored):
        value = original(member, count)
        for index, row in enumerate(value["output"]["claims"]):
            row["text"] = row["quote"] = f"Target {index}: " + "x" * chars
        content = "\n".join(c["text"] for c in value["output"]["claims"]).encode()
        value["artifacts"] = [replace(value["artifacts"][0], raw_bytes=content)]
        return value
    monkeypatch.setattr(fixture, "x_discovery", large)


def test_split_only_after_real_full_batch_limit_and_keep_all_targets_once(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=6000, count=3)
    result, provider, _ = execute_host(tmp_path)
    hosts = [i for i in provider.invocations if i.phase_purpose == "web_followup"]
    assert len(hosts) > 1
    assert all(len(_build_prompt(i).encode()) <= 36000 for i in hosts)
    block = result.telemetry["web_followup"]
    selected = [cid for host in hosts for cid in host.target_claim_text_sha256]
    assert len(selected) == len(set(selected)) == len(block["targets"]) == 3
    assert block["packing"]["lens"]["full_prompt_bytes"] > 36000
    assert block["packing"]["lens"]["split_reason"] == "prompt_byte_limit"
    assert block["coverage"] == "complete"


def test_irreducible_closure_is_reported_before_any_host_dispatch(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=60000, count=1)
    result, provider, _ = execute_host(tmp_path)
    assert len(provider.invocations) == 1 and len(result.claims) == 1
    block = result.telemetry["web_followup"]
    assert block["coverage"] == "partial"
    assert next(iter(block["targets"].values()))["outcome"] == "prompt_budget_exceeded"


def test_nonmaterial_source_does_not_verify_a_material_target(tmp_path):
    def nonmaterial(bound):
        value = web_response(bound)
        for source in value["output"]["sources"]:
            source["kind"] = "lead"
        return value
    result, _, _ = execute_host(tmp_path, nonmaterial)
    assert all(c["verification_class"] == "only_x" for c in result.claims)
    assert all(r["outcome"] == "no_qualifying_web" for r in result.telemetry["web_followup"]["targets"].values())


def test_infra_allowance_is_shared_with_discovery_without_a_new_host_slot(tmp_path, monkeypatch):
    from tests.test_dynamic_controller import output
    from tests.test_issue_275_mcp_readiness import audit, native_rows, readiness
    original = ScriptedProvider.invoke
    calls = 0
    def injected(provider, bound):
        nonlocal calls
        value = original(provider, bound)
        calls += 1
        ready = readiness("MCP_READY_TIMEOUT" if calls == 1 else "MCP_READY")
        ready["sessionId"] = bound.session_id
        if calls == 1:
            receipt = replace(value.receipt, total_tokens=0, mcp_readiness=ready)
            raise ProviderError("MCP_READY_TIMEOUT", "native readiness timeout", details={
                "mcp_readiness": ready, "receipt": receipt.to_dict(), "total_tokens": 0})
        if bound.phase_purpose == "web_followup":
            proof = audit(*native_rows(True))
            proof.update(session_id=bound.session_id, prompt_id=ready["promptId"])
            return replace(value, receipt=replace(value.receipt, provider="grok-cli", total_tokens=7,
                mcp_readiness=ready, mcp_history_audit=proof))
        return value
    monkeypatch.setattr(ScriptedProvider, "invoke", injected)
    result, provider, _ = execute_host(tmp_path, lambda bound: {"output": output(stop_reason="in_progress")})
    assert len(provider.invocations) == 3
    assert len(result.telemetry["mcp_infrastructure_retries"]) == 1
    assert result.telemetry["mcp_infrastructure_retries"]["branch:roster:lens"] == result.attempts[0].attempt_id
    assert all(r["outcome"] == "access_failed" for r in result.telemetry["web_followup"]["targets"].values())
    assert result.telemetry["budget_observed_tokens"] == 18


def test_service_receipt_artifact_and_published_subset_keep_target_history(tmp_path):
    from research_swarm.service import ResearchService
    from tests.roster_fixtures import minimal_qualified_roster
    from tests.test_issue_278_host_followup import x_discovery
    provider = ScriptedProvider(lambda bound: x_discovery("lens") if bound.phase_purpose == "discovery" else web_response(bound))
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None,
                              provider_factory=lambda: provider)
    started = service.start_research({"question": "Argus X-to-web evidence", "deliverable": "Exact dual evidence"},
        roster=minimal_qualified_roster(), idempotency_key="host-receipt")
    service.supervise(started["run_id"])
    receipt = json.loads(base64.b64decode(service.read_artifact(started["run_id"], "run-receipt-v1")["data_base64"]))
    block = receipt["web_followup"]
    artifact = json.loads(base64.b64decode(service.read_artifact(started["run_id"], "web-followup-v1")["data_base64"]))
    assert block == artifact and block["coverage"] == "complete"
    assert block["claims_basis"] == "published_contract"
    assert all(r["published"] is True and r["original_evidence_ids"] and r["new_evidence_ids"] for r in block["targets"].values())
    assert block["metrics"]["run"]["target_claims"] == 2
    assert block["metrics"]["run"]["tool_calls"]["XSearch"] == 1
    assert block["metrics"]["members"]["principal"]["phases"]["web_followup"]["provider_calls"] == 1
    assert service.capabilities()["search_plan"]["host_web_followup"] is True
    assert service.verify_run(started["run_id"])["valid"] is True
    from research_swarm.research_record import RECORD_ARTIFACT_ID
    record = json.loads(base64.b64decode(service.read_artifact(started["run_id"], RECORD_ARTIFACT_ID)["data_base64"]))
    final_ids = {c["claim_id"]: c["proposition_id"] for c in record["claims"]}
    assert all(row["final_proposition_id"] == final_ids[cid] and row["final_proposition_basis"] == "research_record"
               and row["proposition_transition"]["reason"] == "evidence_scope_expanded" for cid, row in block["targets"].items())
    assert block["metrics"]["run"]["published_unique_propositions"] == len(set(final_ids.values()))
    assert receipt["usage_budget"]["estimate"] is None
    assert receipt["usage_budget"]["projection_complete"] is False
    assert receipt["usage_budget"]["host_cost_unmeasured"] is True
    from research_swarm.usage_budget import collect_sealed_usage_samples
    samples = collect_sealed_usage_samples(service.catalog, "owner", "client")
    assert len(samples) == 1 and samples[0]["total_tokens"] == 11


def test_unknown_usage_during_host_chunks_preserves_useful_web_and_stops_remaining(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    from research_swarm.web_followup import receipt_block
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=6000, count=3)
    original = ScriptedProvider.invoke
    def unknown_host(provider, bound):
        value = original(provider, bound)
        if bound.phase_purpose == "web_followup":
            return replace(value, receipt=replace(value.receipt, total_tokens=None, usage_missing_reason="USAGE_UNOBSERVED"))
        return value
    monkeypatch.setattr(ScriptedProvider, "invoke", unknown_host)
    result, provider, _ = execute_host(tmp_path, usage_budget={"max_total_tokens": 100})
    assert len(provider.invocations) == 2 and len(result.claims) == 3 and len(result.evidence) == 4
    assert result.telemetry["budget_stop_reason"] == "USAGE_UNOBSERVED"
    rows = list(result.telemetry["web_followup"]["targets"].values())
    assert sum(row["outcome"] == "supported_web" for row in rows) == 1
    assert sum(row["outcome"] == "skipped_budget" for row in rows) == 2
    run = receipt_block(result.to_dict(), None)["metrics"]["run"]
    assert run["observed_tokens"] == 11 and run["total_tokens"] is None and run["usage_unobserved_attempts"] == 1
