"""Host work cannot weaken native recovery, ancestry, identity, or phase boundaries."""
from copy import deepcopy
from dataclasses import replace

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import ProviderError, ScriptedProvider, _build_prompt
from research_swarm.web_followup import digest, text_sha256
from tests.test_issue_278_host_followup import execute_host, web_response, x_discovery


@pytest.mark.parametrize("point", ["after_attempt_planned_before_invoke", "after_retrieval_before_merge"])
def test_host_recovers_existing_checkpoint_without_repeating_dispatch(tmp_path, monkeypatch, point):
    saved = {}
    class Crash(BaseException):
        pass
    original = ResearchController._fault
    def fault(controller, current, payload):
        result = controller._active_result
        hosts = [a for a in result.attempts if a.branch_id.startswith("branch:web-followup:")]
        if current == point and hosts and not saved:
            saved.update(controller=controller, checkpoint=deepcopy(result.checkpoint()))
            raise Crash()
        return original(controller, current, payload)
    monkeypatch.setattr(ResearchController, "_fault", fault)
    with pytest.raises(Crash):
        execute_host(tmp_path)
    controller = saved["controller"]
    checkpoint = saved["checkpoint"]
    if point == "after_attempt_planned_before_invoke":
        assert checkpoint["telemetry"]["web_followup"]["executed_target_ids"] == []
    result = controller.execute(checkpoint["request"], checkpoint["run_id"], checkpoint=checkpoint)
    assert len(controller.provider.invocations) == len(result.attempts) == 2
    assert len(result.claims) == 2 and len(result.evidence) == 4
    assert result.telemetry["web_followup"]["coverage"] == "complete"
    block = result.telemetry["web_followup"]
    assert digest(block["manifest"]) == block["manifest_sha256"]
    assert all(row["outcome"] == "pending" for row in block["manifest"]["targets"].values())
    assert all(row["outcome"] == "supported_web" for row in block["targets"].values())


def test_running_host_checkpoint_does_not_blindly_dispatch_again(tmp_path, monkeypatch):
    saved = {}
    class Crash(BaseException):
        pass
    original = ResearchController._checkpoint
    def checkpoint(controller, result):
        original(controller, result)
        if any(a.status == "RUNNING" and a.branch_id.startswith("branch:web-followup:") for a in result.attempts) and not saved:
            saved.update(controller=controller, checkpoint=deepcopy(result.checkpoint()))
            raise Crash()
    monkeypatch.setattr(ResearchController, "_checkpoint", checkpoint)
    with pytest.raises(Crash):
        execute_host(tmp_path)
    controller = saved["controller"]
    result = controller.execute(saved["checkpoint"]["request"], "host-pass", checkpoint=saved["checkpoint"])
    assert len(controller.provider.invocations) == 1
    assert len(result.claims) == len(result.evidence) == 2
    assert any(a.status == "AMBIGUOUS" for a in result.attempts)
    assert result.telemetry["web_followup"]["coverage"] == "partial"


def test_failed_host_usage_remains_attributed_in_checkpoint_and_receipt(tmp_path):
    from research_swarm.web_followup import receipt_block
    def failed(bound):
        raise ProviderError("SOURCE_UNRETRIEVABLE", "Access failed", details={"total_tokens": 3})
    result, _, _ = execute_host(tmp_path, failed)
    block = receipt_block(result.to_dict(), None)
    assert block["metrics"]["run"]["observed_tokens"] == 14
    assert block["metrics"]["members"]["lens"]["phases"]["web_followup"]["observed_tokens"] == 3
    assert result.checkpoint()["telemetry"]["web_followup"]["metrics"]["run"]["observed_tokens"] == 14


def test_host_does_not_erase_an_existing_qualifying_web_contradiction(tmp_path):
    from research_swarm.web_followup import update_outcomes
    result, _, _ = execute_host(tmp_path, count=2)
    target = next(iter(result.telemetry["web_followup"]["targets"].values()))
    web = next(e for e in result.evidence if e["evidence_id"] in target["new_evidence_ids"])
    contradiction = {**deepcopy(web), "evidence_id": "evidence:prior-refutation",
                     "evidence_relation": "contradicts", "disposition": "reject"}
    result.evidence.append(contradiction)
    target["original_evidence_ids"].append(contradiction["evidence_id"])
    update_outcomes(result)
    assert target["outcome"] == "conflicting"
    assert next(f for f in result.followups if f["followup_id"] == target["followup_id"])["state"] == "requested"


def test_identical_social_and_primary_web_bytes_do_not_erase_the_web_source(tmp_path):
    before = {}
    def response(bound):
        before["sources"] = deepcopy(bound.known_sources)
        before["evidence"] = deepcopy(bound.known_evidence)
        return web_response(bound)
    result, provider, _ = execute_host(tmp_path, response, count=1)
    assert len(provider.invocations) == 2
    assert len(result.claims) == 1 and len(result.evidence) == 2
    target = next(iter(result.telemetry["web_followup"]["targets"].values()))
    assert target["outcome"] == "supported_web"
    assert result.claims[0]["verification_class"] == "x_verified_web"
    assert len({e["source_id"] for e in result.evidence}) == 2
    assert all(next(s for s in result.sources if s["source_id"] == row["source_id"]) == row for row in before["sources"])
    assert all(next(e for e in result.evidence if e["evidence_id"] == row["evidence_id"]) == row for row in before["evidence"])
    assert result.telemetry["web_followup"]["metrics"]["run"]["unique_canonical_artifacts"] == 1
    assert result.telemetry["web_followup"]["metrics"]["run"]["independent_corroboration"] == "not_assessed"


def test_conflicting_rows_cannot_alias_a_target_through_the_last_local_id(tmp_path):
    def response(bound):
        value = web_response(bound)
        changed = deepcopy(value["output"]["claims"][0])
        changed["text"] += " Different assertion."
        value["output"]["claims"].insert(0, changed)
        return value
    result, provider, _ = execute_host(tmp_path, response, count=1)
    target = next(iter(provider.invocations[-1].target_claim_text_sha256))
    assert len(result.claims) == len(result.evidence) == 1
    assert text_sha256(result.claims[0]["text"]) == provider.invocations[-1].target_claim_text_sha256[target]
    assert result.attempts[-1].outcome["code"] == "WORKER_DUPLICATE_ID"
    assert result.telemetry["web_followup"]["targets"][target]["outcome"] == "access_failed"


def test_host_proposals_and_new_x_children_do_not_recurse(tmp_path):
    from tests.test_dynamic_controller import proposal
    def response(bound):
        value = web_response(bound, changed=True)
        value["output"]["branch_proposals"] = [proposal("again", ["web-0"], why="Follow another lead.")]
        return value
    result, provider, _ = execute_host(tmp_path, response, count=1,
        branch_budget={"max_per_lens": 4, "max_total": 4, "max_waves": 2})
    assert len(provider.invocations) == 2
    assert len(result.telemetry["web_followup"]["targets"]) == 1
    assert not any(b.branch_id.startswith("branch:proposal:") for b in result.branches)
    assert any(row.get("skip_reason") == "host_followup_phase" for row in result.followups)


def test_host_prompt_reuses_canonical_claim_and_source_ancestry_closure(tmp_path):
    from tests.test_issue_266_branch_prompt_budget import _context
    from tests.test_issue_235_retry_prompt_budget import _payload
    base = _context(tmp_path, proposal=False)
    bound = replace(base, branch={**base.branch, "branch_id": "branch:web-followup:closure",
        "root_claim_id": None, "source_ids": []}, phase_purpose="web_followup",
        target_claim_text_sha256={"claim:own": text_sha256("Retained parent finding.")},
        known_claims=(*base.known_claims, {"claim_id": "claim:ancestor", "text": "Parent.", "parent_claim_id": None}),
        known_sources=(*base.known_sources,
            {"source_id": "source:canonical-peer", "branch_id": "branch:roster:peer", "discovered_via": "source:version"},
            {"source_id": "source:version", "version_of_source_id": "source:ancestor"}),
        known_evidence=({"evidence_id": "evidence:canonical", "claim_id": "claim:own", "source_id": "source:canonical-peer"},))
    claims = [dict(c) for c in bound.known_claims]
    next(c for c in claims if c["claim_id"] == "claim:own")["parent_claim_id"] = "claim:ancestor"
    bound = replace(bound, known_claims=tuple(claims))
    body = _payload(_build_prompt(bound))
    assert {c["claim_id"] for c in body["known_claims"]} == {"claim:own", "claim:ancestor"}
    assert {s["source_id"] for s in body["known_sources"]} == {"source:canonical-peer", "source:version", "source:ancestor"}
    assert len(body["known_evidence"]) == 1 and body["phase_purpose"] == "web_followup"


def test_budget_during_chunks_preserves_completed_work_and_all_unsubmitted_targets(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    from tests.test_issue_278_host_control import _large_discovery
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=6000, count=3)
    result, provider, _ = execute_host(tmp_path, usage_budget={"max_total_tokens": 24})
    assert len(provider.invocations) == 2
    assert result.telemetry["budget_observed_tokens"] == 24
    rows = list(result.telemetry["web_followup"]["targets"].values())
    assert sum(r["outcome"] == "supported_web" for r in rows) == 1
    assert sum(r["outcome"] == "skipped_budget" for r in rows) == 2
    assert len(result.claims) == 3 and len(result.evidence) == 4
    assert result.telemetry["web_followup"]["coverage"] == "partial"


def test_legacy_host_gap_preserves_a_note_without_opening_new_owner_input(tmp_path):
    from research_swarm.retention import RetentionStore
    from tests.test_dynamic_controller import request, output
    def script(bound):
        if bound.phase_purpose == "discovery":
            return x_discovery()
        return {"output": output(gaps=[{"gap_id": f"no-web-{index}", "claim_id": cid, "source_ids": [],
            "cause": "No primary web material was retrievable.", "exact_action": "Check primary publisher access.",
            "decision_change": "Primary publication could verify the target.", "actionable": True}
            for index, cid in enumerate(bound.target_claim_text_sha256)]), "usage": {"total_tokens": 3}}
    provider = ScriptedProvider(script)
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(
        request(search_plan={"default": "x_first"}), "legacy-host-gap")
    assert len(provider.invocations) == 2 and len(result.claims) == len(result.evidence) == 2
    assert not result.pending_input_requests
    assert result.state == "COMPLETED"
    assert all(row["outcome"] == "no_qualifying_web" for row in result.telemetry["web_followup"]["targets"].values())
    assert any("No primary web material" in row["gap"] for row in result.followups)


def test_dispatch_rechecks_actual_host_bytes_before_reserving_or_invoking(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    original = ResearchController._build_provider_invocation
    def drift(controller, result, branch, attempt):
        bound = original(controller, result, branch, attempt)
        if bound.phase_purpose == "web_followup" and result is controller._active_result:
            bound = replace(bound, known_sources=tuple({**s, "title": "x" * 60000} for s in bound.known_sources))
        return bound
    monkeypatch.setattr(ResearchController, "_build_provider_invocation", drift)
    result, provider, _ = execute_host(tmp_path)
    assert len(provider.invocations) == 1
    assert len(result.claims) == len(result.evidence) == 2
    assert result.telemetry["budget_observed_tokens"] == 11
    assert all(row["outcome"] == "prompt_budget_exceeded" for row in result.telemetry["web_followup"]["targets"].values())


def test_legacy_host_never_autoselects_a_new_profile(tmp_path):
    from research_swarm.controller import ControllerResult, DynamicAttempt, DynamicBranch
    class Registry:
        def select(self, *_args, **_kwargs):
            raise AssertionError("Host must inherit its owner's binding, never select a new method")
    result = ControllerResult("legacy", {}, route_mode="PANEL")
    branch = DynamicBranch("branch:web-followup:legacy", "branch:principal", "DISCOVERY", "Verify targets.")
    attempt = DynamicAttempt("attempt:host", branch.branch_id, "session")
    controller = ResearchController(ScriptedProvider([]), profile_registry=Registry())
    controller._bind_professional_profile(result, branch, attempt)
    assert not result.profile_selections and attempt.profile_ref is None


def test_member_metrics_and_run_unions_keep_first_use_and_publication_omissions(tmp_path, monkeypatch):
    from research_swarm.web_followup import receipt_block
    from tests import test_issue_278_host_followup as fixture
    original = fixture.x_discovery
    monkeypatch.setattr(fixture, "x_discovery", lambda _member, count: original("lens", count))
    result, _, _ = execute_host(tmp_path, members=("lens", "direct"))
    published = [result.claims[0]]
    packets = [e for e in result.evidence if e["claim_id"] == published[0]["claim_id"]]
    block = receipt_block(result.to_dict(), {"claims": published, "evidence_packets": packets})
    run = block["metrics"]["run"]
    assert run["target_claims"] == 4 and run["published_targets"] == 1
    assert run["unique_sources"] == len(result.sources)
    assert run["published_claim_classes"]["x_verified_web"] == 1
    assert block["before_followup"]["claim_classes"]["only_x"] == 4
    assert block["selected_target_ids"] == sorted(block["targets"])
    assert len(block["settled_target_ids"]) == 4 and not block["remaining_target_ids"]
    assert sum(row["publication_outcome"] == "omitted_from_publication" for row in block["targets"].values()) == 3
    assert all(member["first_attempt"]["attempted_calls"]["XSearch"] == 1
               and member["final_compliance"] == "satisfied" for member in block["metrics"]["members"].values())
    assert sum(m["unique_discovered_sources"] for m in block["metrics"]["members"].values()) > run["unique_sources"]
    assert run["provider_calls"] == 4 and run["observed_tokens"] == 48


def test_host_cannot_gain_a_fresh_infra_slot_from_a_proposal_child(tmp_path):
    result, _, controller = execute_host(tmp_path)
    result.roster_bindings["branch:proposal:child"] = {**result.roster_bindings["branch:roster:lens"]}
    result.telemetry["mcp_infrastructure_retries"] = {"branch:proposal:child": "attempt:child:1"}
    ids = list(result.telemetry["web_followup"]["targets"])
    branches = {b.branch_id: b for b in result.branches}
    branch, _, batch = controller._web_followup_branch(result, branches, "lens", ids, 0)
    result.telemetry["web_followup"]["branches"][branch.branch_id] = batch
    assert controller._retry_scope_key(result, branch) == "branch:proposal:child"


@pytest.mark.parametrize("contract,tools", [("NONE", []), ("ASSIGNED", ["WebFetch"])])
def test_phase_purpose_never_expands_offline_or_assigned_native_grants(contract, tools):
    from research_swarm.search_plan import member_plan
    plan = member_plan({"search_plan": {"default": "x_first"}}, tool_contract=contract, phase="synthesis")
    assert plan["effective"] is None and plan["plan_required_tools"] == []
    assert plan["allowed_native_tools"] == tools


def test_host_finishes_before_adversarial_without_inheriting_discovery_x_requirement(tmp_path):
    from tests.test_issue_114_adversarial_verification import _execute, _adversarial_block, _script_lens_then_verifiers
    from tests.test_dynamic_controller import request
    from tests.test_specialist_profiles import profile
    critic = profile(profile_id="host-order-critic", capability="ADVERSARIAL_CHECK", required_tools=["XSearch"])
    adversarial = _script_lens_then_verifiers(x_discovery("principal"))
    def script(bound):
        return web_response(bound) if bound.phase_purpose == "web_followup" else adversarial(bound)
    result, provider, _, _ = _execute(tmp_path, run_id="host-before-adversarial", verifier=critic,
        payload=request(search_plan={"default": "x_first"}, verification=_adversarial_block(critic)), script=script)
    assert [i.phase_purpose for i in provider.invocations] == ["discovery", "web_followup", "adversarial"]
    for invocation in provider.invocations[1:]:
        assert invocation.resolved_search_plan["plan_required_tools"] == []
        assert not result.telemetry["required_tools_by_branch"].get(invocation.branch["branch_id"])
    assert all(c["verification_class"] == "x_verified_web" for c in result.claims)


def test_chunks_keep_at_most_one_active_batch_per_original_member(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    from tests.test_issue_278_host_control import _large_discovery
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=6000, count=3)
    original = ResearchController._invoke_wave
    observed = []
    def wave(controller, result, entries):
        hosts = [i for _, _, i in entries if i.phase_purpose == "web_followup"]
        if hosts:
            observed.extend(i.member_id for i in hosts)
            assert len(hosts) == len({i.member_id for i in hosts})
        return original(controller, result, entries)
    monkeypatch.setattr(ResearchController, "_invoke_wave", wave)
    result, _, _ = execute_host(tmp_path)
    assert len(observed) == 3 and set(observed) == {"lens"}
    assert result.telemetry["web_followup"]["coverage"] == "complete"


@pytest.mark.parametrize("member", ["public trail", "léns", "m" * 90])
def test_host_manifest_preserves_exact_member_ids_when_branch_ids_are_normalized(tmp_path, member):
    result, provider, _ = execute_host(tmp_path, members=(member,))
    assert len(provider.invocations) == 2
    assert provider.invocations[-1].phase_purpose == "web_followup"
    assert provider.invocations[-1].member_id == member
    block = result.telemetry["web_followup"]
    assert all(row["member_id"] == member and row["outcome"] == "supported_web" for row in block["targets"].values())
    assert block["metrics"]["members"][member]["target_claims"] == 2
    assert block["coverage"] == "complete"


def test_pre_dispatch_host_profile_failure_is_explicit_for_every_target(tmp_path, monkeypatch):
    from research_swarm.controller import ControllerError
    original = ResearchController._resolve_roster_snapshot
    def lookup(controller, member):
        if member.get("lens_origin") == "web_followup":
            raise ControllerError("ROSTER_PROFILE_LOOKUP_FAILED", "Pinned snapshot is unavailable.")
        return original(controller, member)
    monkeypatch.setattr(ResearchController, "_resolve_roster_snapshot", lookup)
    result, provider, _ = execute_host(tmp_path)
    assert len(provider.invocations) == 1 and len(result.claims) == len(result.evidence) == 2
    assert result.state == "FAILED" and result.error["code"] == "ROSTER_PROFILE_LOOKUP_FAILED"
    assert all(row["outcome"] == "access_failed" and row["failure_code"] == "ROSTER_PROFILE_LOOKUP_FAILED"
               for row in result.telemetry["web_followup"]["targets"].values())


def test_cancelled_first_chunk_does_not_relabel_unattempted_chunks_as_access_failures(tmp_path, monkeypatch):
    import research_swarm.provider as provider_module
    from tests.test_issue_278_host_control import _large_discovery
    monkeypatch.setattr(provider_module, "MAX_WORKER_PROMPT_BYTES", 36000)
    _large_discovery(monkeypatch, chars=6000, count=3)
    def cancelled(bound):
        raise ProviderError("RUN_CANCELLED", "Stopped first host chunk", details={"total_tokens": 5})
    result, provider, _ = execute_host(tmp_path, cancelled)
    assert result.state == "CANCELLED" and len(provider.invocations) == 2
    assert len(result.claims) == len(result.evidence) == 3
    rows = list(result.telemetry["web_followup"]["targets"].values())
    assert all(row["outcome"] == "cancelled" and row["failure_code"] == "RUN_CANCELLED" for row in rows)
    assert sum(bool(row["attempt_ids"]) for row in rows) == 1


def test_host_infra_retry_preserves_five_discovery_attempts_and_the_first_miss(tmp_path, monkeypatch):
    from tests import test_issue_278_host_followup as fixture
    from tests.test_client_selected_controller import _hollow_envelope
    from tests.test_issue_278_mcp_integration import inject_infrastructure
    original = fixture.x_discovery
    discovery_calls = 0
    def discovery(member, count):
        nonlocal discovery_calls
        discovery_calls += 1
        return {**_hollow_envelope(), "usage": {"total_tokens": 2}} if discovery_calls < 5 else original(member, count)
    monkeypatch.setattr(fixture, "x_discovery", discovery)
    inject_infrastructure(monkeypatch, ordinal=5, state="timeout")
    result, provider, _ = execute_host(tmp_path)
    assert len(provider.invocations) == len(result.attempts) == len(result.provider_receipts) == 7
    assert len([a for a in result.attempts if a.branch_id == "branch:roster:lens"]) == 5
    host, retry = provider.invocations[-2:]
    assert host.phase_purpose == retry.phase_purpose == "web_followup"
    assert host.session_id == retry.session_id and retry.resume
    assert host.target_claim_text_sha256 == retry.target_claim_text_sha256
    assert host.allowed_native_tools == retry.allowed_native_tools == ("WebFetch", "WebSearch")
    assert result.telemetry["web_followup"]["coverage"] == "complete"
    assert len(result.evidence) == 4 and result.telemetry["budget_observed_tokens"] == 45
    summary = result.telemetry["search_plan"]["members"]["lens"]
    assert summary["attempt_count"] == 5 and summary["first_attempt"]["missing_tools"] == ["XSearch"]
    assert len(result.telemetry["mcp_infrastructure_retries"]) == 1


def test_worker_observed_web_access_failure_is_pending_not_a_no_source_completion(tmp_path):
    def inaccessible(bound):
        value = web_response(bound)
        value["artifacts"] = []
        for row in value["output"]["sources"]:
            row["access_state"] = "inaccessible"
        value["output"]["coverage"] = [{"item_id": row["source_id"], "state": "inaccessible",
            "reason": "Publisher refused access."} for row in value["output"]["sources"]]
        return value
    result, provider, _ = execute_host(tmp_path, inaccessible)
    assert len(provider.invocations) == 2 and len(result.claims) == 2
    assert all(c["verification_class"] == "only_x" for c in result.claims)
    assert all(row["outcome"] == "access_failed" for row in result.telemetry["web_followup"]["targets"].values())
    assert result.telemetry["web_followup"]["coverage"] == "partial"


@pytest.mark.parametrize("kind", ["post_scope", "non_primary", "unverified_bytes"])
def test_host_reuses_primary_world_authority_and_origin_bytes_rules(tmp_path, kind):
    def insufficient(bound):
        value = web_response(bound)
        if kind == "unverified_bytes":
            value["artifacts"] = [replace(a, payload_kind="tool_returned_payload", raw_http_response_verified=False)
                                  for a in value["artifacts"]]
        else:
            for row in value["output"]["sources"]:
                row["scope" if kind == "post_scope" else "authority"] = (
                    "about_the_post" if kind == "post_scope" else "social_self_report")
        return value
    result, provider, _ = execute_host(tmp_path, insufficient)
    assert len(provider.invocations) == 2
    assert all(c["verification_class"] == "only_x" for c in result.claims)
    assert all(row["outcome"] == "no_qualifying_web" for row in result.telemetry["web_followup"]["targets"].values())


def test_host_target_records_native_proposition_transition_when_evidence_scope_grows(tmp_path):
    result, _, _ = execute_host(tmp_path)
    targets = result.telemetry["web_followup"]["targets"]
    for claim in result.claims:
        target = targets[claim["claim_id"]]
        assert target["latest_proposition_id"] == claim["proposition_id"]
        assert target["original_proposition_id"] != claim["proposition_id"]
        assert target["proposition_transition"] == {"from": target["original_proposition_id"],
            "to": claim["proposition_id"], "reason": "evidence_scope_expanded"}
        assert "final_proposition_id" not in target


def test_relabeling_a_retained_x_artifact_is_not_own_web_retrieval(tmp_path):
    def reused(bound):
        value = web_response(bound)
        x_url = next(s["url"] for s in bound.known_sources if s.get("origin") == "x")
        value["artifacts"] = [replace(a, url=x_url) for a in value["artifacts"]]
        return value
    result, provider, _ = execute_host(tmp_path, reused, count=1)
    assert len(provider.invocations) == 2 and len(result.claims) == 1
    assert result.claims[0]["verification_class"] == "only_x"
    assert next(iter(result.telemetry["web_followup"]["targets"].values()))["outcome"] != "supported_web"


def test_member_batch_cannot_alias_a_known_unwhitelisted_target(tmp_path):
    from tests.test_dynamic_controller import artifact
    def response(bound):
        value = web_response(bound)
        # Distinct pages isolate target authorization from changed-content
        # URL/version re-aliasing, which has its own native graph controls.
        for row in value["output"]["sources"]:
            row["url"] = row["url"].replace("/argus/", f"/{bound.member_id}/")
        value["artifacts"] = [replace(a, url=a.url.replace("/argus/", f"/{bound.member_id}/")) for a in value["artifacts"]]
        if bound.member_id == "lens":
            peer = next(c for c in bound.known_claims if c["owner_branch_id"] == "branch:roster:direct")
            for row in value["output"]["claims"]:
                row.update(claim_id=peer["claim_id"], text=peer["text"], quote=peer["text"])
            # One valid ordinary row demonstrates scoping rather than duplicate-ID rejection.
            value["output"]["claims"] = value["output"]["claims"][:1]
            value["artifacts"] = [artifact("web-0", "https://example.test/lens/0", peer["text"])]
        return value
    result, provider, _ = execute_host(tmp_path, response, members=("lens", "direct"))
    assert len(provider.invocations) == 4
    block = result.telemetry["web_followup"]
    assert all(row["outcome"] == "target_omitted" for row in block["targets"].values() if row["member_id"] == "lens")
    assert all(row["outcome"] == "supported_web" for row in block["targets"].values() if row["member_id"] == "direct")
    direct_ids = {row["claim_id"] for row in block["targets"].values() if row["member_id"] == "direct"}
    assert not any(p["claim_id"] in direct_ids and p["owner_branch_id"].startswith("branch:web-followup:host-pass:lens:")
                   for p in result.evidence)


@pytest.mark.parametrize("code", ["PROVIDER_TOOL_UNAVAILABLE", "SOURCE_UNRETRIEVABLE"])
def test_host_failure_keeps_original_evidence_and_all_target_failures(tmp_path, code):
    def failed(bound):
        raise ProviderError(code, "Cannot access the primary web channel", details={"total_tokens": 3})
    result, provider, _ = execute_host(tmp_path, failed)
    assert len(provider.invocations) == 2 and len(result.evidence) == 2
    assert result.telemetry["budget_observed_tokens"] == 14
    assert all(r["failure_code"] == code and r["outcome"] == "access_failed"
               for r in result.telemetry["web_followup"]["targets"].values())
    assert result.telemetry["web_followup"]["coverage"] == "partial"
