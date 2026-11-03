"""Read back real sealed publication, including an injected valid subset choice."""
import base64
from copy import deepcopy
from dataclasses import replace
import json

from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_issue_278_host_followup import x_discovery, web_response


def test_subset_and_repeated_terminal_readback_keep_final_native_proposition_links(tmp_path, monkeypatch):
    import research_swarm.publication as publication
    original = publication.publish_controller_result
    dropped = []
    def subset(result, **kwargs):
        full = original(result, **kwargs)
        assert full.contract_kind == "full"
        selected = deepcopy(result)
        cid = selected.claims[-1]["claim_id"]
        dropped.append(cid)
        selected.claims = [c for c in selected.claims if c["claim_id"] != cid]
        selected.evidence = [e for e in selected.evidence if e["claim_id"] != cid]
        selected.followups = [f for f in selected.followups if f.get("claim_id") != cid]
        selected.ledger_revisions = [e for e in selected.ledger_revisions if e["claim_id"] != cid]
        # Only subset selection is injected. Native artifact/citation/schema
        # verification and final sealing run against the actual retained bytes.
        document = compile_shared_contract(selected, **kwargs).to_dict()
        return replace(full, contract_document=document, contract_kind="subset",
            omitted={**full.omitted, "omitted_claims": [cid]})
    monkeypatch.setattr(publication, "publish_controller_result", subset)
    provider = ScriptedProvider(lambda bound: x_discovery("lens")
        if bound.phase_purpose == "discovery" else web_response(bound))
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    started = service.start_research({"question": "Argus target provenance", "deliverable": "Exact dual evidence"},
        roster=minimal_qualified_roster(), idempotency_key="subset-history")
    run_id = started["run_id"]
    service.supervise(run_id)
    def read(artifact):
        return json.loads(base64.b64decode(service.read_artifact(run_id, artifact)["data_base64"]))
    receipt = read("run-receipt-v1")
    from research_swarm.research_record import RECORD_ARTIFACT_ID
    record = read(RECORD_ARTIFACT_ID)
    contract = read("shared-research-contract-v1")
    block = receipt["web_followup"]
    assert len(provider.invocations) == 2 and len(dropped) == 1
    assert len(block["targets"]) == 2 and len(contract["claims"]) == 1
    final = {c["claim_id"]: c["proposition_id"] for c in record["claims"]}
    omitted = block["targets"][dropped[0]]
    assert omitted["publication_outcome"] == "omitted_from_publication" and omitted["published"] is False
    assert omitted["outcome"] == "supported_web" and omitted["new_evidence_ids"] and omitted["original_evidence_ids"]
    assert all(row["final_proposition_id"] == final[cid] and
               row["proposition_transition"]["to"] == final[cid]
               for cid, row in block["targets"].items())
    assert block["metrics"]["run"]["published_unique_propositions"] == block["metrics"]["run"]["published_targets"] == 1
    assert service.verify_run(run_id)["valid"] is True
    service.supervise(run_id)
    assert len(provider.invocations) == 2 and read("web-followup-v1") == block


def test_equal_canonical_bytes_keep_two_retrieval_provenances_in_the_sealed_contract(tmp_path):
    provider = ScriptedProvider(lambda bound: x_discovery("lens", count=1)
        if bound.phase_purpose == "discovery" else web_response(bound))
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="client",
        launcher=lambda _: None, provider_factory=lambda: provider)
    run = service.start_research({"question": "Argus identical payload provenance", "deliverable": "Exact dual evidence"},
        roster=minimal_qualified_roster(), idempotency_key="equal-bytes-provenance")
    service.supervise(run["run_id"])
    def read(name):
        return json.loads(base64.b64decode(service.read_artifact(run["run_id"], name)["data_base64"]))
    contract = read("shared-research-contract-v1")
    block = read("web-followup-v1")
    assert len(provider.invocations) == len(contract["evidence_packets"]) == len(contract["source_graph"]) == 2
    assert len({s["artifact_ref"]["sha256"] for s in contract["source_graph"]}) == 1
    x_source = next(s for s in contract["source_graph"] if "x.com/" in s["url"])
    assert x_source["kind"] == "signal" and x_source["authority"] == "social_self_report" and x_source["scope"] == "about_the_post"
    assert next(iter(block["targets"].values()))["outcome"] == "supported_web"
    assert block["metrics"]["run"]["published_claim_classes"]["x_verified_web"] == 1
    assert block["metrics"]["run"]["unique_canonical_artifacts"] == 1
    assert service.verify_run(run["run_id"])["valid"] is True


def test_unclassified_rows_remain_explicit_in_before_and_published_counters(tmp_path):
    from research_swarm.web_followup import freeze_manifest, receipt_block
    from tests.test_issue_278_host_followup import execute_host
    result, _, _ = execute_host(tmp_path)
    result.claims.append({"claim_id": "claim:unclassified", "text": "No classified origin.",
                          "owner_branch_id": "branch:roster:lens"})
    frozen = freeze_manifest(result)
    assert frozen["before_followup"]["claim_classes"] == {"unclassified": 1, "x_verified_web": 2}
    block = receipt_block(result.to_dict(), {"claims": result.claims, "evidence_packets": result.evidence})
    assert block["metrics"]["run"]["published_claim_classes"] == {"unclassified": 1, "x_verified_web": 2}
