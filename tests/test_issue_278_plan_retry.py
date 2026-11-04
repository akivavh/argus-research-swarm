"""A useful result survives its plan miss and a bounded repair."""
from copy import deepcopy

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from tests.test_client_selected_controller import _lookup, _member_from_snapshot, _script_by_branch
from tests.test_dynamic_controller import profile_sink, request
from tests.test_issue_270_required_tool_ledger import _envelope
from tests.test_specialist_profiles import profile


def run_member(tmp_path, envelopes, mode="x_first", **changes):
    snapshot = profile(profile_id="issue-278-method", capability="DISCOVERY")
    before = deepcopy(snapshot)
    roster = build_roster(roster_id="issue-278", topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline"},
        members=[_member_from_snapshot(snapshot, member_id="lens")],
        selection_reason="Exercise sealed discovery intent.")
    provider = ScriptedProvider(_script_by_branch({"branch:roster:lens": envelopes}))
    controller = ResearchController(provider, RetentionStore(tmp_path), profile_selection_sink=profile_sink,
        profile_lookup=_lookup({(snapshot["profile_id"], snapshot["version"]): snapshot}))
    result = controller.execute(request(search_plan={"default": mode, "members": {}}, **changes),
                                "run-278", roster=roster)
    assert snapshot == before
    return result, provider, controller


def timed_envelope(name, tools):
    envelope = _envelope(name, tools)
    for index, row in enumerate(envelope["tool_receipts"]):
        row.update(sequence=index, assistant_turn_id="turn-1")
    return envelope


def test_useful_web_result_is_merged_before_x_repair_and_original_miss_survives(tmp_path):
    result, provider, _ = run_member(tmp_path, [timed_envelope("first", ("WebSearch", "WebFetch")),
        timed_envelope("repair", ("XSearch", "WebFetch"))])
    assert len(provider.invocations) == 2
    assert result.state == "COMPLETED" and len(result.claims) == 2
    assert provider.invocations[1].known_claims  # original useful evidence reaches repair
    first, repair = [a for a in result.attempts if a.branch_id == "branch:roster:lens"]
    assert first.status == "COMPLETED"
    assert first.outcome["search_plan"]["missing_tools"] == ["XSearch"]
    assert first.outcome["code"] == "SEARCH_PLAN_NOT_FOLLOWED"
    assert repair.outcome["search_plan"]["compliance"] == "satisfied"
    assert "first action is an XSearch" in provider.invocations[1].retry_instruction
    assert not any((a.outcome or {}).get("code") == "INITIAL_PHASE_EMPTY" for a in result.attempts)
    assert len(result.provider_receipts) == 2


def test_repeated_missing_x_uses_one_shared_cap_and_keeps_every_result(tmp_path):
    result, provider, _ = run_member(tmp_path, [timed_envelope(str(i), ("WebSearch", "WebFetch")) for i in range(5)])
    assert len(provider.invocations) == 5
    assert len(result.claims) == 5
    assert all(a.outcome["search_plan"]["missing_tools"] == ["XSearch"]
               for a in result.attempts if a.branch_id == "branch:roster:lens")
    assert result.telemetry["search_plan"]["members"]["lens"]["final_compliance"] == "missing_tools"
    from research_swarm.roster_delivery import derive_roster_delivery
    delivery = derive_roster_delivery(result.to_dict())
    assert delivery["merged"] == 1 and delivery["complete"] == 0
    assert delivery["search_plan_misses"][0]["member_id"] == "lens"


def useful_then_empty():
    from tests.test_client_selected_controller import _hollow_envelope
    envelopes = [timed_envelope("useful", ("WebSearch", "WebFetch")),
                 *[_hollow_envelope("in_progress") for _ in range(4)]]
    for envelope in envelopes:
        envelope["usage"] = {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12}
    return envelopes


def test_useful_delivery_survives_four_empty_repairs_and_checkpoint(tmp_path):
    from research_swarm.controller import ControllerResult
    from research_swarm.roster_delivery import derive_roster_delivery
    result, provider, _ = run_member(tmp_path, useful_then_empty())
    assert len(provider.invocations) == 5 and len(result.claims) == 1
    assert result.state == "COMPLETED"
    assert result.attempts[0].status == "COMPLETED"
    assert all(a.status == "FAILED" for a in result.attempts[1:])
    assert len(result.provider_receipts) == 5
    assert sum(row["total_tokens"] for row in result.provider_receipts) == 60
    restored = ControllerResult.from_checkpoint(result.checkpoint())
    for value in (result, restored):
        delivery = derive_roster_delivery(value.to_dict())
        assert delivery["merged"] == 1 and delivery["complete"] == 0
        assert not delivery["lost_members"]
        assert delivery["search_plan_misses"][0]["member_id"] == "lens"
        assert value.telemetry["search_plan"]["members"]["lens"]["first_attempt"]["missing_tools"] == ["XSearch"]
        assert value.telemetry["search_plan"]["members"]["lens"]["attempt_count"] == 5
        assert value.telemetry["search_plan"]["members"]["lens"]["attempted_calls"] == {
            "XSearch": 0, "WebSearch": 1, "WebFetch": 1}
    assert restored.provider_receipts == result.provider_receipts


def test_all_empty_attempts_still_have_no_delivery(tmp_path):
    from tests.test_client_selected_controller import _hollow_envelope
    from research_swarm.roster_delivery import derive_roster_delivery
    result, provider, _ = run_member(tmp_path, [_hollow_envelope("in_progress") for _ in range(5)])
    assert len(provider.invocations) == 5 and not result.claims
    assert result.state == "BLOCKED"
    delivery = derive_roster_delivery(result.to_dict())
    assert delivery["merged"] == delivery["complete"] == 0
    assert len(delivery["lost_members"]) == 1


@pytest.mark.parametrize("recover", [False, True])
def test_empty_repairs_keep_useful_claim_in_sealed_partial_contract(tmp_path, monkeypatch, recover):
    import json
    from research_swarm.service import ResearchService
    from tests.roster_fixtures import minimal_qualified_roster
    from tests.test_checkpoint_recovery import _InjectedProcessDeath
    import research_swarm.catalog as catalog_module
    provider = ScriptedProvider(useful_then_empty())
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    started = service.start_research({"question": "Argus X omission repair", "deliverable": "Retained partial evidence"},
        idempotency_key="repair-exhausted", roster=minimal_qualified_roster())
    run_id = started["run_id"]
    merged_attempt = None
    if recover:
        original_write = catalog_module.atomic_write
        def die_after_useful_merge(path, content):
            nonlocal merged_attempt
            original_write(path, content)
            if path.name == "checkpoint.v1.json":
                attempts = json.loads(content).get("checkpoint", {}).get("attempts", [])
                if (attempts and (attempts[0].get("outcome") or {}).get("code") == "SEARCH_PLAN_NOT_FOLLOWED"
                        and attempts[0]["outcome"].get("staged") is False):
                    merged_attempt = deepcopy(attempts[0])
                    raise _InjectedProcessDeath("useful delivery checkpoint precedes plan repair")
        with monkeypatch.context() as fault:
            fault.setattr(catalog_module, "atomic_write", die_after_useful_merge)
            with pytest.raises(_InjectedProcessDeath):
                service.supervise(run_id)
        assert merged_attempt is not None and len(provider.invocations) == 1
        with service.catalog._transaction() as connection:
            connection.execute("UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?", (run_id,))
    service.supervise(run_id)
    assert service.catalog.get_run(run_id).state == "COMPLETED"
    archive = service.catalog.archive(run_id).path
    receipt = json.loads((archive / "final/run-receipt.v1.json").read_text())
    contract = json.loads((archive / "final/shared-research-contract.v1.json").read_text())
    checkpoint = service.catalog.load_checkpoint(run_id, "owner", "client")
    assert len(provider.invocations) == 5 and len(receipt["provider_receipts"]) == 5
    assert sum(row["total_tokens"] for row in receipt["provider_receipts"]) == 60
    assert receipt["roster_delivery"]["merged"] == 1 and receipt["roster_delivery"]["complete"] == 0
    assert receipt["roster_delivery"]["search_plan_misses"][0]["member_id"] == "principal"
    assert receipt["search_plan"]["members"]["principal"]["first_attempt"]["missing_tools"] == ["XSearch"]
    assert receipt["search_plan"]["members"]["principal"]["attempt_count"] == 5
    assert checkpoint["error"]["code"] == "PARTIAL_PROVIDER_FAILURE"
    assert len(checkpoint["claims"]) == len(contract["claims"]) == 1
    assert checkpoint["attempts"][0]["status"] == "COMPLETED"
    assert all(a["status"] == "FAILED" for a in checkpoint["attempts"][1:])
    if merged_attempt is not None:
        assert checkpoint["attempts"][0] == merged_attempt
    assert service.catalog.verify_run(run_id, "owner", "client").valid


@pytest.mark.parametrize("member_id", ["lens", "public trail", "léns", "l" * 90])
def test_primary_plan_summary_uses_exact_public_member_id(tmp_path, member_id):
    from research_swarm.prefixed_ids import safe_id
    from research_swarm.roster_delivery import derive_roster_delivery
    snapshot = profile(profile_id="public-member-id", capability="DISCOVERY")
    roster = build_roster(roster_id="public-member-id", topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline"},
        members=[_member_from_snapshot(snapshot, member_id=member_id)],
        selection_reason="Public member IDs retain their own plan summaries.")
    provider = ScriptedProvider([timed_envelope("observed", ("XSearch", "WebSearch", "WebFetch"))])
    controller = ResearchController(provider, RetentionStore(tmp_path), profile_selection_sink=profile_sink,
        profile_lookup=_lookup({(snapshot["profile_id"], snapshot["version"]): snapshot}))
    result = controller.execute(request(search_plan={"default": "web_first", "members": {member_id: "x_first"}}),
        "member-id", roster=roster)
    assert provider.invocations[0].member_id == member_id
    assert provider.invocations[0].branch["branch_id"] == safe_id("branch", f"roster:{member_id}")
    summary = result.telemetry["search_plan"]["members"]
    assert set(summary) == {member_id}
    assert summary[member_id]["final_compliance"] == "satisfied"
    assert derive_roster_delivery(result.to_dict())["complete"] == 1


def test_failed_x_call_is_not_a_missing_x_omission(tmp_path):
    envelope = timed_envelope("failed-x", ("XSearch", "WebFetch"))
    envelope["tool_receipts"][0]["status"] = "failed"
    result, provider, _ = run_member(tmp_path, [envelope])
    assert len(provider.invocations) == 1
    observation = next(a for a in result.attempts if a.branch_id == "branch:roster:lens").outcome["search_plan"]
    assert observation["missing_tools"] == []
    assert observation["failed_calls"]["XSearch"] == 1
    assert observation["completed_calls"]["XSearch"] == 0


def test_parallel_retry_requires_both_channels_in_one_observed_turn(tmp_path):
    result, provider, _ = run_member(tmp_path, [timed_envelope("first", ("WebSearch", "WebFetch")),
        timed_envelope("repair", ("XSearch", "WebSearch", "WebFetch"))], mode="parallel")
    assert len(provider.invocations) == 2
    assert "both XSearch and WebSearch" in provider.invocations[1].retry_instruction
    assert result.telemetry["search_plan"]["members"]["lens"]["final_compliance"] == "satisfied"


def test_unobservable_order_never_becomes_satisfied_or_a_retry_loop(tmp_path):
    result, provider, _ = run_member(tmp_path, [_envelope("x", ("XSearch", "WebFetch"))])
    assert len(provider.invocations) == 1
    assert result.telemetry["search_plan"]["members"]["lens"]["final_compliance"] == "order_unobservable"
    from research_swarm.roster_delivery import derive_roster_delivery
    assert derive_roster_delivery(result.to_dict())["complete"] == 0


def test_old_checkpoint_does_not_get_new_default_or_reinvoke(tmp_path):
    result, provider, controller = run_member(tmp_path, [timed_envelope("old", ("WebSearch", "WebFetch"))], mode="web_first")
    checkpoint = result.checkpoint()
    checkpoint["request"].pop("search_plan")
    checkpoint["request"]["schema_version"] = "research-request.v1.1"
    checkpoint["telemetry"].pop("search_plan")
    raw = deepcopy(checkpoint["request"])
    restored = controller.execute(raw, result.run_id, checkpoint=checkpoint)
    assert restored.request == raw and "search_plan" not in restored.request
    assert len(provider.invocations) == 1


def test_sealed_receipt_keeps_original_miss_with_no_eligible_host_targets(tmp_path):
    import json
    from research_swarm.service import ResearchService
    from tests.roster_fixtures import minimal_qualified_roster
    provider = ScriptedProvider([timed_envelope("first", ("WebSearch", "WebFetch")),
                                 timed_envelope("repair", ("XSearch", "WebFetch"))])
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    started = service.start_research({"question": "Argus native X evidence", "deliverable": "Bounded findings"},
        idempotency_key="receipt-plan", roster=minimal_qualified_roster())
    service.supervise(started["run_id"])
    receipt = json.loads((service.catalog.archive(started["run_id"]).path / "final/run-receipt.v1.json").read_text())
    block = receipt["search_plan"]
    assert block["declared"]["default"] == "x_first"
    assert block["members"]["principal"]["first_attempt"]["missing_tools"] == ["XSearch"]
    assert block["members"]["principal"]["final_compliance"] == "satisfied"
    assert len(block["attempts"]) == 2 and len(receipt["provider_receipts"]) == 2
    assert service.capabilities()["search_plan"]["host_web_followup"] is True
    assert receipt["web_followup"]["coverage"] == "not_applicable"
    assert receipt["web_followup"]["targets"] == {}


def test_web_first_fetch_only_retry_never_asks_for_a_denied_search(tmp_path):
    from tests.test_client_selected_controller import _hollow_envelope
    result, provider, _ = run_member(tmp_path, [_hollow_envelope("in_progress"),
        timed_envelope("repair", ("WebFetch",))], mode="web_first",
        tool_policy={"allow": ["WebFetch"]})
    assert result.state == "COMPLETED" and len(provider.invocations) == 2
    instruction = provider.invocations[1].retry_instruction
    assert "WebFetch" in instruction and "WebSearch" not in instruction and "XSearch" not in instruction
    assert provider.invocations[1].allowed_native_tools == ("WebFetch",)


@pytest.mark.parametrize("tools", [("WebFetch",), ("WebSearch", "WebFetch")])
def test_fresh_web_retry_bypasses_failed_method_on_the_permitted_surface(tmp_path, tools):
    from research_swarm.provider import _build_prompt
    from tests.test_client_selected_controller import _hollow_envelope
    from tests.test_issue_235_retry_prompt_budget import _payload
    result, provider, _ = run_member(tmp_path, [_hollow_envelope("in_progress"),
        _hollow_envelope("in_progress"), timed_envelope("repair", tools)], mode="web_first",
        tool_policy={"allow": list(tools)})
    assert result.state == "COMPLETED" and len(provider.invocations) == 3
    first, second, fresh = provider.invocations
    assert first.session_id == second.session_id and fresh.session_id != second.session_id
    assert fresh.allowed_native_tools == tuple(sorted(tools))
    body = _payload(_build_prompt(fresh))
    assert "specialist_method" not in body
    assert body["request"]["question"] == fresh.request["question"]
    assert body["request"]["deliverable"] == fresh.request["deliverable"]
    assert body["branch"]["objective"] == fresh.branch["objective"]
    if tools == ("WebFetch",):
        assert "WebFetch" in fresh.retry_instruction
        assert "WebSearch" not in fresh.retry_instruction and "XSearch" not in fresh.retry_instruction


@pytest.mark.parametrize("mode", ["x_first", "parallel"])
@pytest.mark.parametrize("member_id", ["lens", "public trail"])
def test_proposal_child_empty_retry_inherits_the_proposing_member_override(tmp_path, mode, member_id):
    from tests.test_client_selected_controller import _hollow_envelope
    from tests.test_dynamic_controller import proposal
    from tests.test_issue_101_branch_budget import _execute_single
    from research_swarm.prefixed_ids import safe_id
    snapshot = profile(profile_id="proposal-plan", capability="SOURCE_TRACE")
    roster = build_roster(roster_id="proposal-plan", topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline"},
        members=[_member_from_snapshot(snapshot, member_id=member_id)],
        selection_reason="A proposal retains its proposing member's discovery plan.")
    tools = ("XSearch", "WebSearch", "WebFetch") if mode == "parallel" else ("XSearch", "WebFetch")
    parent = timed_envelope("parent", tools)
    parent["output"]["branch_proposals"] = [proposal("new-lead", ["page-parent"],
        why="A distinct primary lead needs its own bounded follow-up.")]
    children = [_hollow_envelope("in_progress"), timed_envelope("child", tools)]

    parent_branch = safe_id("branch", f"roster:{member_id}")
    def script(invocation):
        return parent if invocation.branch["branch_id"] == parent_branch else children.pop(0)

    result, provider = _execute_single(tmp_path, run_id="proposal-plan", snapshot=snapshot,
        roster=roster, script=script, payload=request(search_plan={"default": "web_first",
            "members": {member_id: mode}},
            branch_budget={"max_per_lens": 1, "max_total": 1, "max_waves": 1}))
    child_invocations = [i for i in provider.invocations if i.branch["branch_id"] != parent_branch]
    assert len(child_invocations) == 2 and result.state == "COMPLETED"
    assert all(i.member_id == member_id and i.resolved_search_plan["effective"] == mode for i in child_invocations)
    expected = "both XSearch and WebSearch" if mode == "parallel" else "first action is an XSearch"
    assert expected in child_invocations[1].retry_instruction
    assert result.telemetry["search_plan"]["members"][member_id]["attempt_count"] == 1
    assert result.telemetry["search_plan"]["members"][member_id]["first_attempt"]["branch_id"] == parent_branch
