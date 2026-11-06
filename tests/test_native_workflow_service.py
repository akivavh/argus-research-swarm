import json
import base64
import hashlib
import io
import tarfile

import pytest

from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from test_isolation_intake import _set_isolation_env
from test_issue_275_grok_candidate import configured_service
from test_native_workflow_worker import request
from test_native_workflow_provider import snapshot
from test_native_workflow_isolation import context, inspected
from test_grok_isolation import LocalPreflightRunner
from research_swarm.native_workflow_worker import NativeWorkflowProvider, native_material_for_invocation
from dataclasses import replace


def service_request():
    return request(usage_budget={"max_total_tokens": 1000000, "ceiling_source": "explicit", "acknowledge_over_estimate": True})


def test_service_selects_native_from_the_sealed_opt_in_and_reports_its_kind(tmp_path, monkeypatch):
    service, manifest, executable, body, env = configured_service(tmp_path, monkeypatch)
    monkeypatch.setattr("research_swarm.native_workflow_worker.QUALIFIED_NATIVE_BINARY_SHA256", body["binary_pin"]["sha256"])
    captured = []
    class SelectedNative:
        def __init__(self, **kwargs):
            captured.append(kwargs)
    monkeypatch.setattr("research_swarm.native_workflow_worker.NativeWorkflowProvider", SelectedNative)
    ensure_minimal_roster_profile(service.root)
    started = service.start_research(service_request(), idempotency_key="native-selected", roster=minimal_qualified_roster())
    controller = service._make_controller(started["run_id"], supervisor_id="s", lease_token="l", fencing_token=1)
    assert len(captured) == 1
    assert captured[0]["operator_candidate"].executable == executable
    assert captured[0]["cwd"] == service.root / "provider-runtime/workspaces" / started["run_id"]
    assert controller.provider_kind == "grok_workflow_live" and controller.test_mode is False
    assert service.get_research(started["run_id"])["provider_kind"] == "grok_workflow_live"
    assert service._configured_provider_context()["provider_kind"] == "grok_cli_live"


def test_unqualified_native_selection_is_refused_before_creating_or_launching_a_run(tmp_path, monkeypatch):
    _set_isolation_env(tmp_path, monkeypatch)
    for key in ("RESEARCH_SWARM_GROK_CANDIDATE_MANIFEST", "RESEARCH_SWARM_GROK_CANDIDATE_SHA256"):
        monkeypatch.delenv(key, raising=False)
    launched = []
    service = ResearchService(root=tmp_path / "archive", owner_id="owner", client_id="client", launcher=launched.append)
    ensure_minimal_roster_profile(service.root)
    with pytest.raises(ServiceError, match="native_workflow"):
        service.start_research(service_request(), idempotency_key="native-unqualified", roster=minimal_qualified_roster())
    assert not launched
    assert not list((service.root / "runs").glob("rs_*"))


def test_controlled_hybrid_runs_through_service_retention_ledger_and_seal(tmp_path, monkeypatch):
    _set_isolation_env(tmp_path, monkeypatch)
    calls = []
    class HybridFixture:
        def invoke(self, invocation):
            calls.append(invocation.session_id)
            owned = tmp_path / "native-owned"
            owned.mkdir()
            ctx = context(owned, material=native_material_for_invocation(invocation))
            def fetch(artifact):
                return replace(artifact, raw_bytes=b"Host-captured source body.\n", media_type="text/plain",
                               raw_http_response_verified=True, final_url=artifact.url)
            selected = NativeWorkflowProvider(cwd=ctx.cwd, isolation_context=ctx,
                runner=LocalPreflightRunner(ctx, inspect=inspected(ctx)), artifact_fetcher=fetch,
                native_runtime=snapshot)
            return selected.invoke(invocation)
        def reconcile(self, session_id, *, trace_dir=None):
            return None
    service = ResearchService(root=tmp_path / "archive", owner_id="owner", client_id="client",
                              launcher=lambda _: None, provider_factory=HybridFixture)
    ensure_minimal_roster_profile(service.root)
    selected_request = service_request()
    selected_request["native_workflow"]["agent_budget"] = 9
    started = service.start_research(selected_request, idempotency_key="hybrid-fixture", roster=minimal_qualified_roster())
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "COMPLETED", terminal
    assert len(calls) == 1
    assert terminal["test_mode"] is True and terminal["provider_kind"] == "injected_controlled"
    verified = service.verify_run(started["run_id"])
    assert verified["valid"] and verified["sealed"] and not verified["errors"]
    root = service.root / "runs" / started["run_id"]
    final = json.loads((root / "final/controller-result.v1.json").read_text())
    receipt = final["provider_receipts"][0]
    assert receipt["native_workflow"]["fixture_runtime"] is True
    assert receipt["total_tokens"] is None
    assert not final.get("verification_results")
    assert all(row.get("disposition") != "adopt" for row in final["evidence"])
    captured = receipt["native_workflow"]["url_dispositions"]
    assert captured and all(row["state"] == "retained" for row in captured)
    assert len(final["retained_artifacts"]) >= len(captured)
    indexed = service.list_artifacts(started["run_id"])["artifacts"]
    bundles = [row for row in indexed if row["relative_path"].endswith("/native-evidence.tar.gz")]
    assert len(bundles) == 1, "native family proof must be accessible through the artifact API"
    raw, offset = bytearray(), 0
    while True:
        page = service.read_artifact(started["run_id"], bundles[0]["artifact_id"], offset=offset, length=65536)
        raw.extend(base64.b64decode(page["data_base64"], validate=True))
        if page["eof"]:
            break
        offset = page["next_offset"]
    assert hashlib.sha256(raw).hexdigest() == receipt["native_workflow"]["evidence_bundle_sha256"]
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        retained = {member.name: archive.extractfile(member).read() for member in archive.getmembers()}
    attempt = root / "provider" / receipt["physical_attempt_slug"]
    expected = {path.relative_to(attempt).as_posix(): path.read_bytes() for path in attempt.rglob("*")
                if path.is_file() and path.name not in {"receipt.json", "native-evidence.tar.gz"}}
    assert retained == expected
