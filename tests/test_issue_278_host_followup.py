"""The host batches all X-only targets without changing claim identity or grants."""

from copy import deepcopy
from dataclasses import replace

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider, _build_prompt
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from tests.test_client_selected_controller import _lookup, _member_from_snapshot
from tests.test_dynamic_controller import artifact, claim, output, profile_sink, request, source
from tests.test_issue_235_retry_prompt_budget import _payload
from tests.test_specialist_profiles import profile


def x_discovery(member="lens", count=2):
    texts = [f"Argus retained finding {member} {i}." for i in range(count)]
    url = f"https://x.com/argus/status/{1 if member == 'lens' else 2}"
    value = {"output": output(sources=[source("x", url, kind="signal",
        authority="social_self_report", scope="about_the_post", access_state="retrieved")],
        claims=[claim(f"finding-{i}", "x", text, text) for i, text in enumerate(texts)]),
        "artifacts": [replace(artifact("x", url, "\n".join(texts)), tool_name="XSearch")],
        "tool_names": ["XSearch"], "tool_receipts": [{"call_id": f"x-{member}",
        "tool_name": "XSearch", "status": "completed", "sequence": 0, "assistant_turn_id": "discovery"}],
        "usage": {"total_tokens": 11}}
    return value


def web_response(bound, *, relation="supports", omit=(), changed=False, url=None, wrong_quote=False):
    targets = bound.target_claim_text_sha256
    known = {c["claim_id"]: c for c in bound.known_claims}
    sources, claims, artifacts = [], [], []
    for index, target in enumerate(targets):
        if index in omit:
            continue
        text = known[target]["text"]
        quote = text if relation == "supports" else f"The primary page refutes: {text}"
        source_id = f"web-{index}"
        locator = url or f"https://example.test/argus/{index}"
        sources.append(source(source_id, locator, kind="material", authority="primary_publisher",
                              scope="about_the_world", access_state="retrieved"))
        claims.append(claim(target, source_id, text + " Changed." if changed else text,
                            "not retained" if wrong_quote else quote, relation=relation))
        artifacts.append(artifact(source_id, locator, quote))
    return {"output": output(sources=sources, claims=claims), "artifacts": artifacts,
            "tool_names": ["WebSearch", "WebFetch"], "usage": {"total_tokens": 13}}


def execute_host(tmp_path, response=web_response, *, members=("lens",), count=2,
                 provider_kind=None, test_mode=None, **changes):
    snapshots = {m: profile(profile_id=f"host-followup-{index}", capability="DISCOVERY",
                           required_tools=["XSearch"]) for index, m in enumerate(members)}
    before = deepcopy(snapshots)
    roster = build_roster(roster_id="host-followup", topology="SINGLE" if len(members) == 1 else "PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline"},
        members=[_member_from_snapshot(snapshots[m], member_id=m) for m in members],
        selection_reason="Exercise per-member X-to-web follow-up.",
        **({"panel_non_substitutability_reason": "Different retained target instances."} if len(members) > 1 else {}))

    def script(bound):
        if getattr(bound, "phase_purpose", "discovery") == "discovery":
            return x_discovery(bound.member_id, count)
        assert bound.phase_purpose == "web_followup"
        return response(bound)

    provider = ScriptedProvider(script)
    controller = ResearchController(provider, RetentionStore(tmp_path), profile_selection_sink=profile_sink,
        profile_lookup=_lookup({(s["profile_id"], s["version"]): s for s in snapshots.values()}),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
        provider_kind=provider_kind, test_mode=test_mode)
    payload = {"search_plan": {"default": "x_first"},
               "branch_budget": {"max_per_lens": 0, "max_total": 0, "max_waves": 0}, **changes}
    result = controller.execute(request(**payload),
        "host-pass", roster=roster)
    assert snapshots == before
    return result, provider, controller


def test_default_x_led_plan_executes_one_batch_for_all_targets_with_zero_proposal_budget(tmp_path):
    result, provider, _ = execute_host(tmp_path)
    assert len(provider.invocations) == 2
    discovery, host = provider.invocations
    assert host.phase_purpose == "web_followup" and len(host.target_claim_text_sha256) == 2
    assert set(host.allowed_native_tools) == {"WebSearch", "WebFetch"}
    assert host.member_id == discovery.member_id == "lens"
    assert len(result.claims) == 2 and len(result.evidence) == 4
    assert {c["claim_id"] for c in result.claims} == set(host.target_claim_text_sha256)
    assert all(c["owner_branch_id"] == discovery.branch["branch_id"] for c in result.claims)
    assert all(c["verification_class"] == "x_verified_web" for c in result.claims)
    assert result.request["branch_budget"] == {"max_per_lens": 0, "max_total": 0, "max_waves": 0}
    assert not any(a.outcome.get("code") == "SEARCH_PLAN_NOT_FOLLOWED" for a in result.attempts[1:])
    body = _payload(_build_prompt(host))
    assert set(body["target_claim_text_sha256"]) == set(host.target_claim_text_sha256)
    assert {e["claim_id"] for e in body["known_evidence"]} >= set(host.target_claim_text_sha256)
    assert "XSearch" not in result.telemetry["required_tools_by_branch"].get(host.branch["branch_id"], [])
    assert result.telemetry["web_followup"]["coverage"] == "complete"
    assert all(row["chunk_branch_id"] == host.branch["branch_id"] and row["chunk_index"] == 0
               for row in result.telemetry["web_followup"]["targets"].values())


def test_each_member_keeps_its_own_batch_and_permission_intersection(tmp_path):
    def response(bound):
        value = web_response(bound)
        if bound.member_id == "direct":
            value["tool_names"] = ["WebFetch"]
        return value
    result, provider, _ = execute_host(tmp_path, response, members=("lens", "direct"),
        tool_policy={"members": {"direct": {"deny": ["WebSearch"]}}})
    hosts = [i for i in provider.invocations if getattr(i, "phase_purpose", None) == "web_followup"]
    assert len(hosts) == 2 and len(provider.invocations) == 4
    assert {i.member_id: set(i.allowed_native_tools) for i in hosts} == {
        "lens": {"WebSearch", "WebFetch"}, "direct": {"WebFetch"}}
    assert len(result.claims) == 4 and all(len(i.target_claim_text_sha256) == 2 for i in hosts)


@pytest.mark.parametrize("mode,outcome", [("omit", "target_omitted"), ("wrong_quote", "no_qualifying_web"),
    ("mirror", "no_qualifying_web"), ("changed", "no_qualifying_web"), ("refute", "refuted_web")])
def test_operational_outcome_requires_actual_qualifying_packets_on_the_original_target(tmp_path, mode, outcome):
    def response(bound):
        return web_response(bound, omit=(0,) if mode == "omit" else (),
            changed=mode == "changed", wrong_quote=mode == "wrong_quote",
            url="https://fxtwitter.com/argus/status/44" if mode == "mirror" else None,
            relation="contradicts" if mode == "refute" else "supports")
    result, provider, _ = execute_host(tmp_path, response, count=1)
    assert len(provider.invocations) == 2
    host = provider.invocations[1]
    target = next(iter(host.target_claim_text_sha256))
    target_row = next(c for c in result.claims if c["claim_id"] == target)
    assert target_row["verification_class"] == "only_x"
    assert any(e["claim_id"] == target and e["source_id"].endswith(":x") for e in result.evidence)
    assert result.telemetry["web_followup"]["targets"][target]["outcome"] == outcome
    if mode == "changed":
        assert any(c.get("parent_claim_id") == target and c["claim_id"] != target for c in result.claims)


def test_checkpoint_replay_does_not_rescan_or_dispatch_a_second_host_pass(tmp_path):
    result, provider, controller = execute_host(tmp_path)
    checkpoint = result.checkpoint()
    before = deepcopy(result.evidence)
    restored = controller.execute(result.request, result.run_id, checkpoint=checkpoint)
    assert len(provider.invocations) == 2
    assert restored.evidence == before
    assert restored.telemetry["web_followup"] == result.telemetry["web_followup"]
