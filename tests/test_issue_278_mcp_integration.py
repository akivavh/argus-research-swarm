"""Offline interaction of sealed discovery intent and the shared MCP retry."""

from dataclasses import replace

import pytest

from research_swarm.controller import ResearchController
from research_swarm.mcp_readiness import MCP_INFRA_RETRY_CODES
from research_swarm.provider import ProviderError, ScriptedProvider
from research_swarm.roster_delivery import derive_roster_delivery
from tests.test_client_selected_controller import _hollow_envelope
from tests.test_issue_275_mcp_readiness import audit, native_rows, readiness
from tests.test_issue_278_plan_retry import run_member, timed_envelope


def metered(envelope, tokens=12):
    return {**envelope, "usage": {"total_tokens": tokens}}


def inject_infrastructure(monkeypatch, *, ordinal, state):
    original = ScriptedProvider.invoke
    calls = 0

    states = state if isinstance(state, dict) else {ordinal: state}
    def injected(provider, bound):
        nonlocal calls
        result = original(provider, bound)
        current = calls
        calls += 1
        active = states.get(current)
        if active is None:
            return result
        ready = readiness("MCP_READY_TIMEOUT" if active == "timeout" else "MCP_READY")
        ready["sessionId"] = bound.session_id
        proof = None
        if active == "connecting":
            proof = audit(*native_rows(True))
            proof.update(session_id=bound.session_id, prompt_id=ready["promptId"])
        receipt = replace(result.receipt, provider="grok-cli", mcp_readiness=ready,
                          mcp_history_audit=proof)
        if active == "timeout":
            raise ProviderError("MCP_READY_TIMEOUT", "Native pre-prompt timeout", details={
                "mcp_readiness": ready, "receipt": receipt.to_dict(),
                "total_tokens": receipt.total_tokens,
            })
        return replace(result, receipt=receipt)

    monkeypatch.setattr(ScriptedProvider, "invoke", injected)


@pytest.mark.parametrize("state,cost", [("timeout", 0), ("connecting", 7)])
def test_plan_miss_then_infrastructure_failure_keeps_five_misses_and_useful_delivery(tmp_path, monkeypatch, state, cost):
    # These are explicit synthetic token observations, not an estimate of live MCP cost.
    inject_infrastructure(monkeypatch, ordinal=1, state=state)
    result, provider, _ = run_member(tmp_path, [
        metered(timed_envelope("first", ("WebSearch", "WebFetch"))),
        metered(_hollow_envelope("in_progress"), cost),
        *[metered(_hollow_envelope("in_progress")) for _ in range(4)],
    ])
    assert len(provider.invocations) == len(result.attempts) == len(result.provider_receipts) == 6
    assert result.state == "COMPLETED" and len(result.claims) == 1
    genuine = [a for a in result.attempts if a.outcome["code"] not in MCP_INFRA_RETRY_CODES]
    assert len(genuine) == 5
    # The existing last-slot reassignment is terminal, outside the retryable
    # miss predicate; it still consumes the fifth genuine attempt.
    assert ResearchController._contract_retry_miss_count(result, "branch:roster:lens") == 4
    assert genuine[-1].outcome["code"] == "REASSIGNMENT_EMPTY"
    assert len(result.telemetry["mcp_infrastructure_retries"]) == 1
    assert result.telemetry["budget_observed_tokens"] == 60 + cost
    assert sum(row["total_tokens"] for row in result.provider_receipts) == 60 + cost
    assert result.attempts[0].status == "COMPLETED"
    assert result.attempts[0].outcome["code"] == "SEARCH_PLAN_NOT_FOLLOWED"
    assert result.attempts[0].receipt == result.provider_receipts[0]
    assert result.provider_receipts[0]["total_tokens"] == 12
    summary = result.telemetry["search_plan"]["members"]["lens"]
    assert summary["first_attempt"]["missing_tools"] == ["XSearch"]
    assert summary["attempt_count"] == 5 and summary["final_compliance"] == "missing_tools"
    delivery = derive_roster_delivery(result.to_dict())
    assert delivery["merged"] == 1 and delivery["complete"] == 0 and not delivery["lost_members"]
    failed, infra_retry = provider.invocations[1:3]
    assert infra_retry.session_id == failed.session_id and infra_retry.resume
    assert infra_retry.request == failed.request
    assert infra_retry.resolved_search_plan == failed.resolved_search_plan
    assert infra_retry.allowed_native_tools == failed.allowed_native_tools
    assert infra_retry.specialist_method == failed.specialist_method
    assert not infra_retry.incomplete_retry and infra_retry.retry_instruction is None


def test_timeout_before_discovery_does_not_reset_or_consume_plan_miss_cap(tmp_path, monkeypatch):
    inject_infrastructure(monkeypatch, ordinal=0, state="timeout")
    result, provider, _ = run_member(tmp_path, [metered(_hollow_envelope("in_progress"), 0),
        *[metered(timed_envelope(str(i), ("WebSearch", "WebFetch"))) for i in range(5)]])
    assert len(provider.invocations) == len(result.provider_receipts) == 6
    assert len(result.claims) == 5
    assert result.attempts[0].outcome["code"] == "MCP_READY_TIMEOUT"
    assert result.provider_receipts[0] == result.attempts[0].receipt
    assert ResearchController._contract_retry_miss_count(result, "branch:roster:lens") == 5
    assert result.telemetry["budget_observed_tokens"] == 60
    assert result.telemetry["search_plan"]["members"]["lens"]["first_attempt"]["missing_tools"] == ["XSearch"]


def test_timeout_and_connecting_share_one_infrastructure_slot_after_useful_plan_miss(tmp_path, monkeypatch):
    from research_swarm.controller import ControllerResult
    inject_infrastructure(monkeypatch, ordinal=1, state={1: "timeout", 2: "connecting"})
    result, provider, _ = run_member(tmp_path, [
        metered(timed_envelope("first", ("WebSearch", "WebFetch"))),
        metered(_hollow_envelope("in_progress"), 0),
        metered(_hollow_envelope("in_progress"), 7),
        metered(timed_envelope("must-not-run", ("XSearch", "WebFetch"))),
    ])
    assert len(provider.invocations) == len(result.provider_receipts) == 3
    assert result.state == "COMPLETED" and len(result.claims) == 1
    assert result.attempts[-1].outcome["code"] == "MCP_CONNECTING_DURING_ATTEMPT"
    assert ResearchController._contract_retry_miss_count(result, "branch:roster:lens") == 1
    assert result.telemetry["budget_observed_tokens"] == 19
    restored = ControllerResult.from_checkpoint(result.checkpoint())
    assert restored.telemetry["mcp_infrastructure_retries"] == {
        "branch:roster:lens": result.attempts[1].attempt_id}
    assert restored.provider_receipts == result.provider_receipts
    delivery = derive_roster_delivery(restored.to_dict())
    assert delivery["merged"] == 1 and delivery["complete"] == 0


@pytest.mark.parametrize("entrypoint", ["service", "catalog"])
def test_legacy_replay_retains_the_original_operator_runtime_binding(tmp_path, monkeypatch, entrypoint):
    from research_swarm.catalog import IdempotencyConflict
    from research_swarm.grok_candidate import load_grok_candidate
    from tests.roster_fixtures import minimal_qualified_roster
    from tests.test_issue_275_grok_candidate import configured_service
    from tests.test_issue_278_legacy_and_continue import legacy_fixture
    from tests.test_issue_278_search_plan import payload
    service, _, _, _, environment = configured_service(tmp_path, monkeypatch)
    configuration = load_grok_candidate(environment).snapshot()
    roster = minimal_qualified_roster()
    raw = payload()
    run_id = legacy_fixture(service, raw, roster, provider_configuration=configuration)
    archive = service.catalog.archive(run_id).path
    before_request = (archive / "request.v1.json").read_bytes()
    before_binding = (archive / "provider-configuration.v1.json").read_bytes()
    if entrypoint == "service":
        replay = service.start_research(raw, roster=roster, idempotency_key="legacy-key")
        assert replay["run_id"] == run_id
    else:
        replay = service.catalog.start_run(raw, "owner", "client", "legacy-key",
            roster=roster, provider_configuration=configuration)
        assert replay.run_id == run_id
    assert (archive / "request.v1.json").read_bytes() == before_request
    assert (archive / "provider-configuration.v1.json").read_bytes() == before_binding
    with pytest.raises(IdempotencyConflict):
        service.catalog.start_run(raw, "owner", "client", "legacy-key", roster=roster)


@pytest.mark.parametrize("metered_failure", [True, False])
def test_invalid_native_proof_keeps_actual_usage_before_plan_retry_dispatch(tmp_path, monkeypatch, metered_failure):
    from tests.test_issue_275_mcp_readiness import _invalid_ready_provider_invocation
    original = ScriptedProvider.invoke

    def invalid(provider, bound):
        original(provider, bound)
        native, bound = _invalid_ready_provider_invocation(tmp_path, metered=metered_failure, bound=bound)
        return native.invoke(bound)

    monkeypatch.setattr(ScriptedProvider, "invoke", invalid)
    result, provider, controller = run_member(tmp_path, [_hollow_envelope("in_progress")],
        usage_budget={"max_total_tokens": 41})
    assert len(provider.invocations) == len(result.provider_receipts) == 1
    assert result.attempts[0].outcome["code"] == "MCP_READY_UNVERIFIED"
    assert result.telemetry["budget_stop_reason"] == (
        "USAGE_BUDGET_EXHAUSTED" if metered_failure else "USAGE_UNOBSERVED")
    assert result.telemetry["budget_observed_tokens"] == (41 if metered_failure else 0)
    assert result.telemetry.get("mcp_infrastructure_retries", {}) == {}
    before = result.telemetry["budget_observed_tokens"]
    controller._restore_observed_budget(result)
    controller._restore_observed_budget(result)
    assert result.telemetry["budget_observed_tokens"] == before


def test_model_text_about_connecting_cannot_acquire_an_infrastructure_retry(tmp_path):
    envelopes = [_hollow_envelope("in_progress") for _ in range(5)]
    for envelope in envelopes:
        envelope["output"]["summary"] = "MCP servers currently connecting. MCP_READY_TIMEOUT."
    result, provider, _ = run_member(tmp_path, envelopes)
    assert len(provider.invocations) == 5
    assert ResearchController._contract_retry_miss_count(result, "branch:roster:lens") == 5
    assert result.telemetry.get("mcp_infrastructure_retries", {}) == {}
    assert all(a.outcome["code"] == "INITIAL_PHASE_EMPTY" for a in result.attempts)
