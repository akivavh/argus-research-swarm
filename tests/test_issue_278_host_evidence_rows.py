"""Multiple evidence rows must retain a frozen host target without duplicate IDs."""

from copy import deepcopy
from hashlib import sha256

import pytest

from research_swarm.controller import ResearchController
from research_swarm.provider import _build_prompt
from tests.test_dynamic_controller import artifact
from tests.test_issue_278_host_followup import execute_host, web_response


def evidence_rows(bound, *, second_relation="supports"):
    value = web_response(bound)
    rows = []
    for index, original in enumerate(value["output"]["claims"]):
        target = original["claim_id"]
        first = {**original, "claim_id": f"packet-{index}-first", "parent_claim_id": target}
        second = {**first, "claim_id": f"packet-{index}-second",
                  "source_id": f"second-{index}", "relation": second_relation,
                  "quote": f"Second primary observation: {original['text']}"}
        original_source = value["output"]["sources"][index]
        url = f"https://second.example.test/argus/{index}"
        value["output"]["sources"].append(
            {**original_source, "source_id": second["source_id"], "url": url})
        value["artifacts"].append(artifact(second["source_id"], url, second["quote"]))
        rows.extend((first, second))
    value["output"]["claims"] = rows
    return value


@pytest.mark.parametrize("relation,outcome", [("supports", "supported_web"),
                                               ("contradicts", "conflicting")])
def test_unique_evidence_rows_keep_every_quote_relation_and_artifact_on_the_target(
        tmp_path, relation, outcome):
    emitted = []

    def response(bound):
        value = evidence_rows(bound, second_relation=relation)
        emitted.extend(deepcopy(value["output"]["claims"]))
        return value

    result, provider, _ = execute_host(tmp_path, response, count=2)
    host = provider.invocations[-1]
    targets = result.telemetry["web_followup"]["targets"]
    assert len(provider.invocations) == 2
    assert len(result.claims) == 2 and len(result.evidence) == 6
    assert {c["claim_id"] for c in result.claims} == set(host.target_claim_text_sha256)
    assert all(c["owner_branch_id"] == provider.invocations[0].branch["branch_id"]
               for c in result.claims)
    assert all(t["outcome"] == outcome for t in targets.values())
    sources = {s["source_id"]: s for s in result.sources}
    for row in emitted:
        target = row["parent_claim_id"]
        packets = [p for p in result.evidence if p["claim_id"] == target
                   and p["evidence_id"] in targets[target]["new_evidence_ids"]
                   and (p.get("citation") or {}).get("quote") == row["quote"]]
        assert len(packets) == 1
        packet = packets[0]
        assert packet["evidence_relation"] == row["relation"]
        assert packet["citation"]["artifact_sha256"] == sources[packet["source_id"]]["artifact_ref"]["sha256"]
        assert sha256((row["quote"] + "\n").encode()).hexdigest() == packet["citation"]["artifact_sha256"]
        assert packet["evidence_id"] in targets[target]["new_evidence_ids"]
    assert all(len(t["new_evidence_ids"]) == 2 for t in targets.values())
    staged = result.attempt_outputs[host.attempt_id]["claims"]
    assert len(staged) == len(emitted)
    assert all(row.get("parent_claim_id") != row["claim_id"] for row in staged)


def test_host_prompt_separates_evidence_row_identity_from_canonical_target(tmp_path):
    _, provider, _ = execute_host(tmp_path)
    host = provider.invocations[-1]
    for text in (_build_prompt(host), host.branch["objective"]):
        assert "unique claim_id" in text
        assert "parent_claim_id" in text
        assert "exact target text" in text


def test_evidence_row_binding_preserves_the_canonical_claims_existing_parent(tmp_path, monkeypatch):
    from tests import test_issue_278_host_followup as helpers

    original = helpers.x_discovery

    def discovery(member, count):
        value = original(member, count)
        first, second = value["output"]["claims"]
        second["parent_claim_id"] = first["claim_id"]
        return value

    monkeypatch.setattr(helpers, "x_discovery", discovery)
    result, provider, _ = execute_host(tmp_path, evidence_rows, count=2)
    host = provider.invocations[-1]
    before = {c["claim_id"]: c.get("parent_claim_id") for c in host.known_claims}
    assert len(before) == 2 and sum(parent is not None for parent in before.values()) == 1
    assert {c["claim_id"]: c.get("parent_claim_id") for c in result.claims} == before
    assert all(row.get("parent_claim_id") == before[row["claim_id"]]
               for row in result.attempt_outputs[host.attempt_id]["claims"])
    assert all(t["outcome"] == "supported_web"
               for t in result.telemetry["web_followup"]["targets"].values())


def test_changed_text_is_a_child_and_cannot_adjudicate_its_parent_target(tmp_path):
    def response(bound):
        value = evidence_rows(bound)
        for row in value["output"]["claims"]:
            row["text"] += " A different assertion."
        return value

    result, _, _ = execute_host(tmp_path, response, count=1)
    target = next(iter(result.telemetry["web_followup"]["targets"].values()))
    assert target["outcome"] == "no_qualifying_web"
    assert target["new_evidence_ids"] == []
    assert len(result.claims) == 3 and len(result.evidence) == 3
    assert all(c.get("parent_claim_id") == target["claim_id"]
               for c in result.claims if c["claim_id"] != target["claim_id"])


@pytest.mark.parametrize("mismatch", ["owner", "member", "frozen_text"])
def test_parent_binding_rejects_changed_canonical_owner_or_frozen_binding(tmp_path, monkeypatch, mismatch):
    original = ResearchController._namespace_provider_result

    def namespace(controller, result, branch, attempt, provider_result):
        if branch.branch_id.startswith("branch:web-followup:"):
            result = deepcopy(result)
            target = next(iter(result.telemetry["web_followup"]["targets"].values()))
            if mismatch == "owner":
                next(c for c in result.claims if c["claim_id"] == target["claim_id"])["owner_branch_id"] = "branch:other"
            elif mismatch == "member":
                target["member_id"] = "other-member"
            else:
                target["text"] += " Changed after freeze."
        return original(controller, result, branch, attempt, provider_result)

    monkeypatch.setattr(ResearchController, "_namespace_provider_result", namespace)
    result, _, _ = execute_host(tmp_path, evidence_rows, count=1)
    target = next(iter(result.telemetry["web_followup"]["targets"].values()))
    assert target["new_evidence_ids"] == []
    assert target["outcome"] == "no_qualifying_web"
    assert len(result.claims) == 3 and len(result.evidence) == 3


def test_parent_outside_the_current_members_frozen_batch_cannot_alias(tmp_path):
    def response(bound):
        value = evidence_rows(bound)
        foreign = next(c for c in bound.known_claims
                       if c["owner_branch_id"] != f"branch:roster:{bound.member_id}")
        for row in value["output"]["claims"]:
            row["parent_claim_id"] = foreign["claim_id"]
            row["text"] = foreign["text"]
        return value

    result, _, _ = execute_host(tmp_path, response, members=("lens", "other"), count=1)
    targets = result.telemetry["web_followup"]["targets"]
    assert all(t["new_evidence_ids"] == [] and t["outcome"] == "target_omitted"
               for t in targets.values())
    assert len(result.claims) == 6 and len(result.evidence) == 6
