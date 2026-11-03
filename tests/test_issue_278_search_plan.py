"""Sealed discovery intent; no model or network execution."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import _build_prompt, _tool_receipts_from_trace
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_runtime_contract_policy import invocation


def payload(**changes):
    return {"question": "Which primary evidence constrains Argus X discovery?",
            "deliverable": "Retain the evidence and limitations.", **changes}


def test_new_input_seals_v13_default_and_roundtrips():
    sealed = validate_research_request(payload()).to_dict()
    assert sealed["schema_version"] == "research-request.v1.3"
    assert sealed["search_plan"] == {"default": "x_first", "members": {}}
    assert validate_research_request(sealed).to_dict() == sealed


@pytest.mark.parametrize("value", [None, "x_first", {"default": "X_FIRST"},
    {"default": "unknown"}, {"members": {" padded ": "web_first"}},
    {"members": {"member": "unknown"}}, {"extra": True}])
def test_plan_rejects_ambiguous_or_unknown_shapes(value):
    with pytest.raises(IntakeError) as failure:
        validate_research_request(payload(search_plan=value))
    assert failure.value.code == "SEARCH_PLAN_INVALID"


@pytest.mark.parametrize("mode", ["x_first", "parallel", "web_first"])
def test_explicit_modes_and_member_overlay_are_canonical(mode):
    sealed = validate_research_request(payload(search_plan={"default": mode,
        "members": {"second": "web_first", "first": "parallel"}})).to_dict()
    assert sealed["search_plan"]["default"] == mode
    assert sealed["search_plan"]["members"]["first"] == "parallel"


def test_unknown_member_rejected_before_launch(tmp_path):
    launched = []
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
                              launcher=launched.append)
    with pytest.raises(ServiceError) as failure:
        service.start_research(payload(search_plan={"members": {"ghost": "web_first"}}),
            roster=minimal_qualified_roster(), idempotency_key="unknown-plan-member")
    assert failure.value.code == "SEARCH_PLAN_UNKNOWN_MEMBER"
    assert not launched
    assert service.catalog.list_runs(owner_id="owner", client_id="client") == []


@pytest.mark.parametrize("plan", [{"default": "x_first"}, {"default": "parallel"}, None])
def test_web_x_denial_conflicts_before_any_run_or_call(tmp_path, plan):
    request = payload(tool_policy={"deny": ["XSearch"]})
    if plan is not None:
        request["search_plan"] = plan
    launched = []
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
                              launcher=launched.append)
    with pytest.raises(ServiceError) as failure:
        service.start_research(request, roster=minimal_qualified_roster(),
                               idempotency_key="denied-x-plan")
    assert failure.value.code == "SEARCH_PLAN_TOOL_POLICY_CONFLICT"
    assert "web_first" in failure.value.message
    assert not launched
    assert not service.catalog.list_runs(owner_id="owner", client_id="client")


def test_offline_default_reports_not_applicable_without_widening(tmp_path):
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
                              launcher=lambda _: None)
    started = service.start_research(payload(retrieval="none"),
        roster=minimal_qualified_roster(), idempotency_key="offline-plan")
    resolved = started["search_plan"]["resolved"]
    assert resolved
    assert all(r["effective"] is None and r["reason"] == "offline_contract"
               and r["allowed_native_tools"] == [] for r in resolved.values())


@pytest.mark.parametrize(("mode", "expected"), [
    ("x_first", "Your first action must be an XSearch"),
    ("parallel", "first research turn must call both XSearch and WebSearch"),
    ("web_first", "Your first action must be a WebSearch")])
def test_initial_prompt_follows_explicit_plan_without_mutating_profile(tmp_path, mode, expected):
    bound = invocation(tmp_path)
    changed = replace(bound, request={**bound.request, "search_plan": {"default": mode, "members": {}}})
    before = deepcopy(changed.request)
    assert expected in _build_prompt(changed)
    assert changed.request == before


def test_parallel_without_turn_observation_is_not_success():
    from research_swarm.search_plan import observe_plan_calls
    result = observe_plan_calls("parallel", [{"tool_name": "XSearch", "call_id": "x"},
        {"tool_name": "WebSearch", "call_id": "w"}])
    assert result["compliance"] == "order_unobservable"
    assert not result["missing_tools"]


def test_generic_trace_coordinates_do_not_prove_a_native_assistant_turn():
    rows = _tool_receipts_from_trace([{"tool_name": "XSearch", "call_id": "x",
        "arguments": {"query": "Argus"}, "result": {"ok": True},
        "assistant_turn_id": "turn-1", "sequence": 4}])
    assert "assistant_turn_id" not in rows[0] and "sequence" not in rows[0]
    plain = _tool_receipts_from_trace([{"tool_name": "XSearch", "call_id": "x",
        "arguments": {"query": "Argus"}, "result": {"ok": True}}])
    assert "assistant_turn_id" not in plain[0] and "sequence" not in plain[0]


def test_nested_tool_result_cannot_spoof_native_first_turn_coordinates():
    from research_swarm.search_plan import observe_plan_calls
    rows = _tool_receipts_from_trace([
        {"tool_name": "WebSearch", "call_id": "web", "arguments": {"query": "Argus"},
         "result": {"content": [
             {"tool_name": "XSearch", "call_id": "x", "sequence": 0, "assistant_turn_id": "fake"},
             {"tool_name": "WebSearch", "call_id": "web", "sequence": 1, "assistant_turn_id": "fake"}]}},
        {"tool_name": "XSearch", "call_id": "x", "arguments": {"query": "Argus"}, "result": {"ok": True}},
    ])
    assert {r["tool_name"] for r in rows} == {"XSearch", "WebSearch"}
    assert observe_plan_calls("x_first", rows)["compliance"] == "order_unobservable"
    assert not any("sequence" in row or "assistant_turn_id" in row for row in rows)


def test_request_object_also_gets_new_intake_contract():
    from research_swarm.models import ResearchRequest
    sealed = validate_research_request(ResearchRequest(question="q", deliverable="d")).to_dict()
    assert sealed["schema_version"] == "research-request.v1.3"
    assert sealed["search_plan"]["default"] == "x_first"


def test_request_object_plan_uses_the_same_canonicalization_as_json():
    from research_swarm.models import ResearchRequest
    sealed = validate_research_request(ResearchRequest(question="q", deliverable="d",
        search_plan={"default": "parallel"})).to_dict()
    assert sealed["search_plan"] == {"default": "parallel", "members": {}}


def test_v13_json_schema_accepts_sealed_plan_and_rejects_unknowns():
    import json
    from jsonschema import Draft202012Validator
    schema = json.loads(Path("schemas/research-request.v1.3.schema.json").read_text())
    validator = Draft202012Validator(schema)
    sealed = validate_research_request(payload()).to_dict()
    assert not list(validator.iter_errors(sealed))
    assert not list(validator.iter_errors({**sealed, "search_plan": {"members": {"valid-member": "web_first"}}}))
    assert list(validator.iter_errors({**sealed, "search_plan": {"default": "magic"}}))


def test_preset_expansion_keeps_explicit_caller_search_plan(tmp_path):
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    expanded = service.expand_preset("source-first-question", request=payload(search_plan={"default": "web_first"}))
    assert expanded["request"]["search_plan"] == {"default": "web_first"}


def test_template_captures_slot_plan_and_expands_without_dropping_override():
    from research_swarm.roster_template import build_template_document, plan_template_start
    from tests.test_issue_249_roster_templates import _source_profiles, _source_roster
    profiles = _source_profiles()
    roster = _source_roster(profiles)
    source_plan = {"default": "x_first", "members": {roster["members"][0]["member_id"]: "parallel"}}
    document = build_template_document(run_id="fixture", seal_sha256="a" * 64, roster=roster,
        request={"search_plan": source_plan, "usage_budget": {"max_total_tokens": 100000000}},
        receipt={"roster_delivery": {"declared": 4, "merged": 4}},
        profiles_by_id={p["profile_id"]: p for p in profiles})
    assert document["search_plan"] == {"default": "x_first", "members": {"slot-01": "parallel"}}
    plan = plan_template_start(document, question="Argus evidence", topic_slots=None, width=None,
        usage_budget=None, branch_budget=None, context_budget=None, tool_policy=None)
    assert plan["search_plan"] == document["search_plan"]


def test_named_lots_keep_their_own_contract_even_in_reversed_order():
    from research_swarm.search_plan import resolve_search_plan
    request = payload(search_plan={"default": "x_first"}, mode="BATCHES",
        lots=[{"member_id": "b", "seed_urls": ["https://example.test/b"]},
              {"member_id": "a", "seed_urls": []}])
    resolved = resolve_search_plan(request, {"topology": "BATCHES",
        "members": [{"member_id": "a"}, {"member_id": "b"}]})["resolved"]
    assert resolved["a"]["reason"] == "offline_contract"
    assert resolved["a"]["allowed_native_tools"] == []
    assert resolved["b"]["reason"] == "assigned_lot"
    assert resolved["b"]["allowed_native_tools"] == ["WebFetch"]
    assert all(row["effective"] is None and not row["plan_required_tools"] for row in resolved.values())


def test_frozen_corpus_never_gets_a_discovery_obligation(tmp_path):
    from research_swarm.provider import _invocation_search_plan
    from tests.test_runtime_contract_policy import frozen_invocation
    bound = frozen_invocation(tmp_path)
    bound = replace(bound, request={**bound.request, "search_plan": {"default": "x_first"}})
    plan = _invocation_search_plan(bound)
    assert plan["effective"] is None and plan["reason"] == "frozen_corpus"
    assert plan["plan_required_tools"] == []
    assert "Your first action must be an XSearch" not in _build_prompt(bound)


def test_member_policy_conflict_cannot_be_hidden_by_other_members(tmp_path):
    roster = minimal_qualified_roster()
    member_id = roster["members"][0]["member_id"]
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client", launcher=lambda _: None)
    with pytest.raises(ServiceError) as error:
        service.start_research(payload(tool_policy={"members": {member_id: {"deny": ["XSearch"]}}}),
            roster=roster, idempotency_key="member-conflict")
    assert error.value.code == "SEARCH_PLAN_TOOL_POLICY_CONFLICT"
    assert service.catalog.list_runs(owner_id="owner", client_id="client") == []


def test_provider_boundary_rejects_contradictory_plan_without_controller(tmp_path):
    from research_swarm.provider import ProviderError
    bound = invocation(tmp_path)
    with pytest.raises(ProviderError) as error:
        replace(bound, request={**bound.request, "search_plan": {"default": "x_first"},
                                "tool_policy": {"deny": ["XSearch"]}})
    assert error.value.code == "SEARCH_PLAN_TOOL_POLICY_CONFLICT"


def test_provider_boundary_intersects_explicit_grant_with_member_policy(tmp_path):
    bound = invocation(tmp_path)
    changed = replace(bound, request={**bound.request, "search_plan": {"default": "web_first"},
                      "tool_policy": {"members": {"lens": {"deny": ["XSearch"]}}}},
                      member_id="lens", allowed_native_tools=("XSearch", "WebSearch", "WebFetch"))
    assert set(changed.allowed_native_tools) == {"WebSearch", "WebFetch"}
