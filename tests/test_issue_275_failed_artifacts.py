"""Failed native MCP attempts remain readable through the sealed service archive."""

import base64
import hashlib
import json
from dataclasses import replace

import pytest

from research_swarm.catalog import Catalog
from research_swarm.provider import ProviderError
from research_swarm.service import ResearchService
from tests.test_issue_213_finalize_idempotent import _running_result
from tests.test_issue_275_mcp_readiness import _native_provider_invocation, SID
from tests.test_runtime_contract_policy import invocation


@pytest.mark.parametrize("connecting", [False, True])
def test_failed_native_attempt_artifacts_are_indexed_sealed_and_readable(tmp_path, connecting):
    catalog = Catalog(tmp_path)
    service = ResearchService(root=tmp_path, owner_id="owner", client_id="codex",
                              catalog=catalog, launcher=lambda _: None)
    run, result, token = _running_result(catalog, service)
    directory = catalog.archive(run.run_id).path / "provider"
    bound = replace(invocation(directory), run_id=run.run_id, session_id=SID)
    provider, bound = _native_provider_invocation(directory, structured=False,
                                                  connecting=connecting, bound=bound)
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    error = captured.value
    receipt = error.details["receipt"]
    assert receipt["total_tokens"] == 41
    result["attempts"] = [{"attempt_id": bound.attempt_id, "branch_id": bound.branch["branch_id"], "session_id": SID,
                           "status": "FAILED", "outcome": {"code": error.code}}]
    result["provider_receipts"] = [receipt]
    service._finalize(run.run_id, "COMPLETED", result, token)
    artifacts = service.list_artifacts(run.run_id)["artifacts"]
    provider_artifacts = [row for row in artifacts if row["artifact_id"].startswith("provider-")]
    assert len(provider_artifacts) == 11
    for kind in ("receipt", "trace"):
        artifact = next(row for row in provider_artifacts if row["artifact_id"].startswith(f"provider-{kind}-"))
        readback = service.read_artifact(run.run_id, artifact["artifact_id"])
        raw = base64.b64decode(readback["data_base64"])
        if kind == "receipt":
            assert json.loads(raw) == receipt
        else:
            assert hashlib.sha256(raw).hexdigest() == receipt["trace_sha256"]
    assert service.verify_run(run.run_id)["valid"] is True
