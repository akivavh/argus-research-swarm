from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from research_swarm.archive import RunArchive
from research_swarm.contracts.policy import disposition_for, source_may_support_world_claim
from research_swarm.local_sources import (
    freeze_local_sources, load_local_source_bundle, write_local_source_bundle,
)
from research_swarm.models import IntakeError
from research_swarm.native_workflow import project_deep_research_candidates
from research_swarm.provider import ProviderError, WorkerOutput


@pytest.fixture
def packet():
    return json.loads((Path(__file__).parent / "fixtures/issue173_native_workflow.json").read_text(encoding="utf-8"))


def project(packet):
    return project_deep_research_candidates(**{
        key: packet[key] for key in (
            "parent_session_id", "workflow_id", "script_sha256", "observed_at",
            "state", "journal", "session_documents",
        )
    })


def verdicts(packet, shard=0):
    return packet["journal"][2 + shard]["result"]["output"]["verdicts"]


def assert_pending(result):
    output = WorkerOutput.from_mapping(result.worker_output.to_dict())
    assert not output.verification_results
    sources = {s["source_id"]: s for s in output.sources}
    assert all(not source_may_support_world_claim(s) for s in sources.values())
    for claim in output.claims:
        assert claim["relation"] == "insufficient"
        assert claim["quote"] is claim["locator"] is None
        assert claim["evidence_supports"] is claim["source_says"] is None
        # Even a caller's exact-quote assertion cannot turn a lead into evidence.
        assert disposition_for(claim["relation"], source=sources.get(claim["source_id"], {}),
                               citation_exact=True, actionable_gap=claim["actionable_gap"]) == "followup_required"
    assert result.usage_total is None
    assert result.usage_missing_reason


def test_real_retained_candidates_stay_pending_with_native_provenance(packet):
    before = deepcopy(packet)
    result = project(packet)
    assert packet == before
    assert_pending(result)
    assert len(result.worker_output.claims) == 12
    assert len(result.worker_output.sources) == 13
    assert [c["claim_id"] for c in result.worker_output.claims] == [f"claim-{n}" for n in range(12)]
    assert result.provenance["journal"] == packet["journal"]
    assert result.provenance["state"] == packet["state"]
    assert result.provenance["parent_session_id"] == packet["parent_session_id"]
    assert result.provenance["workflow_id"] == packet["workflow_id"]
    assert len(result.provenance["session_documents_sha256"]) == 10
    assert {c["id"] for c in result.provenance["candidates"]} == {f"claim-{n}" for n in range(12)}


def test_native_job_order_not_journal_completion_order_defines_ids(packet):
    expected = project(packet).worker_output.to_dict()
    packet["journal"].reverse()
    assert project(packet).worker_output.to_dict() == expected


@pytest.mark.parametrize("change", ["false", "blank_evidence", "claim_quote", "native_verification"])
def test_native_assertions_never_supply_argus_evidence(packet, change):
    row = verdicts(packet)[0]
    if change == "false":
        row["supported"] = False
    elif change == "blank_evidence":
        row["evidence"] = ""
    elif change == "claim_quote":
        packet["journal"][0]["result"]["output"]["claims"][0].update(
            quote="alleged exact quotation", evidence_supports=True, relation="supports")
    else:
        row.update(quote="alleged exact quotation", evidence_supports=True, citation_exact=True)
    result = project(packet)
    assert_pending(result)
    assert result.provenance["journal"] == packet["journal"]


def test_homonymous_repository_is_preserved_as_lead_not_target_authority(packet):
    result = project(packet)
    assert_pending(result)
    sources = {s["source_id"]: s for s in result.worker_output.sources}
    for n in (6, 7, 8, 10):
        claim = result.worker_output.claims[n]
        source = sources[claim["source_id"]]
        assert "/lbx154/Argus/" in source["url"]
        assert source["authority"] == "none"
        assert source["kind"] == "lead"
        assert "akivavh" not in source["url"]
    assert any("xai-org/grok-build" in s["url"] for s in sources.values())


@pytest.mark.parametrize("change", [
    "duplicate", "contradictory", "foreign", "missing", "wrong_shard", "not_bool",
])
def test_invalid_verdict_binding_is_rejected(packet, change):
    rows = verdicts(packet)
    if change in {"duplicate", "contradictory"}:
        other = deepcopy(rows[0])
        if change == "contradictory":
            other["supported"] = not other["supported"]
        rows.append(other)
    elif change == "foreign":
        rows[0]["claim_id"] = "claim-999"
    elif change == "missing":
        rows.pop()
    elif change == "wrong_shard":
        rows[0], verdicts(packet, 1)[0] = verdicts(packet, 1)[0], rows[0]
    else:
        rows[0]["supported"] = "true"
    with pytest.raises(ProviderError, match="NATIVE_WORKFLOW_INVALID"):
        project(packet)


@pytest.mark.parametrize("change", [
    "workflow", "duplicate_agent", "foreign_agent", "duplicate_job", "missing_job",
    "foreign_session", "mixed_session", "missing_session", "extra_session", "aliased_session", "script", "incomplete",
])
def test_family_and_physical_session_binding_is_required(packet, change):
    foreign = "00000000-0000-4000-8000-000000000001"
    parent = packet["parent_session_id"]
    child = packet["journal"][0]["result"]["agent_id"]
    if change == "workflow":
        packet["state"]["run_id"] = "wf_foreign"
    elif change == "duplicate_agent":
        packet["state"]["agents"].append(deepcopy(packet["state"]["agents"][0]))
    elif change == "foreign_agent":
        packet["journal"][0]["result"]["agent_id"] = foreign
    elif change == "duplicate_job":
        packet["journal"].append(deepcopy(packet["journal"][0]))
    elif change == "missing_job":
        packet["journal"].pop(2)
    elif change == "foreign_session":
        packet["session_documents"][child] = [{"session_id": foreign}]
    elif change == "mixed_session":
        packet["session_documents"][parent] += packet["session_documents"][child]
    elif change == "missing_session":
        del packet["session_documents"][child]
    elif change == "extra_session":
        packet["session_documents"][foreign] = [{"session_id": foreign}]
    elif change == "aliased_session":
        alias = child.upper()
        agent = next(a for a in packet["state"]["agents"] if a["agent_id"] == child)
        packet["state"]["agents"].append({**agent, "agent_id": alias})
        packet["session_documents"][alias] = deepcopy(packet["session_documents"][child])
    elif change == "script":
        packet["script_sha256"] = "0" * 64
    else:
        packet["state"]["status"] = "active"
    with pytest.raises(ProviderError):
        project(packet)


def test_non_http_locator_is_kept_in_provenance_without_fabricated_url(packet):
    packet["journal"][0]["result"]["output"]["claims"][0]["source_locator"] = "private/local.md:7"
    result = project(packet)
    assert_pending(result)
    assert result.worker_output.claims[0]["source_id"] is None
    assert result.provenance["candidates"][0]["source_locator"] == "private/local.md:7"


def test_declared_private_target_uses_existing_local_snapshot_intake(tmp_path):
    # Offline private-repository stand-in: no web fallback or provider call.
    target = tmp_path / "target-contract.md"
    raw = b"# Declared target\nAccepted work belongs to the target repository.\n"
    target.write_bytes(raw)
    bundle = freeze_local_sources([str(target)])
    archive = RunArchive.from_run_dir(tmp_path / "material-only")
    manifest = write_local_source_bundle(archive, bundle)
    loaded = load_local_source_bundle(archive.path)
    assert loaded["source_set_sha256"] == manifest["source_set_sha256"]
    document = loaded["documents"][0]
    assert document["content_utf8"] == raw.decode()
    assert document["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert "path" not in json.dumps(document)
    assert not archive.seal_path.exists()  # A material bundle is not a sealed research run.
    retained = manifest["sources"][0]["retained_artifact"]
    assert retained["tool_name"] == "HostLocalSource"
    assert retained["raw_http_response_verified"] is False
    (archive.path / retained["raw_path"]).write_bytes(raw + b"changed")
    with pytest.raises(IntakeError):
        load_local_source_bundle(archive.path)
