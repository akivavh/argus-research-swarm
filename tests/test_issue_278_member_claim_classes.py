"""Literal issue scope: published claim classes belong in each member receipt."""

import base64
from collections import Counter
from copy import deepcopy
import json

import pytest

from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService
from research_swarm.web_followup import receipt_block
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_issue_278_host_followup import execute_host, web_response, x_discovery


def test_each_member_counts_the_published_evidence_subset_without_cached_ledger_classes(tmp_path):
    result, _, _ = execute_host(tmp_path, members=("one", "two"), count=2)
    owned = {mid: [c for c in result.claims if c["owner_branch_id"] == f"branch:roster:{mid}"]
             for mid in ("one", "two")}
    dropped = owned["one"][1]["claim_id"]
    downgraded = owned["two"][0]["claim_id"]
    original = set(result.telemetry["web_followup"]["targets"][downgraded]["original_evidence_ids"])
    result.claims.append({"claim_id": "claim:unclassified", "text": "No retained evidence.",
                          "owner_branch_id": "branch:roster:one"})
    contract = {"claims": [c for c in result.claims if c["claim_id"] != dropped],
                "evidence_packets": [e for e in result.evidence if e["claim_id"] != dropped
                    and (e["claim_id"] != downgraded or e["evidence_id"] in original)]}
    before_result, before_contract = deepcopy(result.to_dict()), deepcopy(contract)
    block = receipt_block(result.to_dict(), contract, final_claims=result.claims)
    members = block["metrics"]["members"]
    assert members["one"]["published_claim_classes"] == {"unclassified": 1, "x_verified_web": 1}
    assert members["two"]["published_claim_classes"] == {"only_x": 1, "x_verified_web": 1}
    summed = sum((Counter(m["published_claim_classes"]) for m in members.values()), Counter())
    assert dict(summed) == block["metrics"]["run"]["published_claim_classes"]
    assert sum(summed.values()) == len(contract["claims"]) == 4
    assert result.to_dict() == before_result and contract == before_contract


@pytest.mark.parametrize("contract,expected", [(None, None), ({"claims": [], "evidence_packets": []}, {})])
def test_missing_contract_is_unknown_and_empty_published_contract_is_zero(tmp_path, contract, expected):
    result, _, _ = execute_host(tmp_path, members=("one", "two"), count=1)
    metrics = receipt_block(result.to_dict(), contract)["metrics"]
    assert metrics["run"]["published_claim_classes"] == expected
    assert all(m["published_claim_classes"] == expected for m in metrics["members"].values())


def test_native_service_publishes_member_classes_in_both_readback_artifacts(tmp_path):
    def script(bound):
        return (web_response(bound) if bound.phase_purpose == "web_followup"
                else x_discovery(count=1))

    provider = ScriptedProvider(script)
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run = service.start_research({"question": "Verify member class reporting on retained Argus evidence.",
                                 "deliverable": "Published member and run counters."},
        roster=minimal_qualified_roster(), idempotency_key="member-class-publication")
    service.supervise(run["run_id"])

    def read(artifact_id):
        value = service.read_artifact(run["run_id"], artifact_id)
        return json.loads(base64.b64decode(value["data_base64"]))

    blocks = [read("run-receipt-v1")["web_followup"], read("web-followup-v1")]
    for block in blocks:
        assert len(block["metrics"]["members"]) == 1
        member = next(iter(block["metrics"]["members"].values()))
        assert member["published_claim_classes"] == {"x_verified_web": 1}
        assert member["published_claim_classes"] == block["metrics"]["run"]["published_claim_classes"]
    assert len(provider.invocations) == 2
    assert service.verify_run(run["run_id"])["valid"] is True
