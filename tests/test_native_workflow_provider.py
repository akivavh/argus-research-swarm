from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import tarfile
from types import SimpleNamespace

import pytest

from research_swarm.native_workflow_runtime import NativeWorkflowSnapshot
from research_swarm.native_workflow_worker import NativeWorkflowProvider, native_material_for_invocation
from research_swarm.provider import ProviderError, ProviderInvocation
from test_grok_isolation import LocalPreflightRunner
from test_native_workflow_isolation import context, inspected
from test_native_workflow_worker import request


def packet():
    return json.loads((Path(__file__).parent / "fixtures/issue173_native_workflow.json").read_text())


def trace(sid, profile_body):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for name, content in {
            "export_metadata.json": json.dumps({"session_id": sid}),
            "identity.json": json.dumps({"session_id": sid, "model": "grok-4.6-build"}),
            "system_prompt.txt": profile_body,
        }.items():
            raw = content.encode()
            member = tarfile.TarInfo(sid + "/" + name)
            member.size = len(raw)
            tar.addfile(member, io.BytesIO(raw))
    return stream.getvalue()


def invocation(tmp_path):
    data = packet()
    return ProviderInvocation(run_id="native-worker-fixture", attempt_id="attempt:native:1",
                              session_id=data["parent_session_id"], branch={"branch_id": "native", "capability": "SOURCE_TRACE"},
                              request=request(native_workflow={"breadth": 2, "agent_budget": 9}), trace_dir=tmp_path / "provider")


def snapshot(invocation, ctx, provider_dir, options):
    data = packet()
    state = deepcopy(data["state"])
    state.update(name="deep-research", agent_budget=options["agent_budget"],
                 agents_used=len(state["agents"]), current_phase="Report",
                 journal_path=f"workflows/{data['workflow_id']}/journal.jsonl")
    profile = (ctx.cwd / ".grok/agents/general-purpose.md").read_text().split("---", 2)[2].strip()
    return NativeWorkflowSnapshot(
        parent_session_id=invocation.session_id, workflow_id=data["workflow_id"],
        notice={"sessionId": invocation.session_id, "update": {
            "sessionUpdate": "workflow_updated", **{k: state[k] for k in (
                "run_id", "revision", "status", "name", "agent_budget", "agents_used", "current_phase",
            )},
        }},
        manifest=json.dumps({"version": 4, "script_revision": 0, "state": state}).encode(),
        script=(Path(__file__).parent / "fixtures/issue173_deep_research.rhai").read_bytes(),
        args=json.dumps({"query": invocation.request["question"], **options}).encode(),
        journal=("\n".join(json.dumps(row) for row in data["journal"]) + "\n").encode(),
        report=b"Native report-only source: https://example.org/report-only\n",
        traces={sid: trace(sid, profile) for sid in [invocation.session_id, *[
            sid for sid in data["session_documents"] if sid != data["parent_session_id"]
        ]]},
        shutdown={"exit_code": 0, "forced_termination": False, "stdin_closed": True,
                  "session_close_outcome": "closed"},
        parent_completion_origin={"origin": "native_workflow_completion", "client_keepalive": False},
    )


def provider(tmp_path, *, runtime=snapshot):
    ctx = context(tmp_path, material=native_material_for_invocation(invocation(tmp_path)))
    def fetch(artifact):
        return replace(artifact, raw_bytes=b"Host-captured publisher bytes.", media_type="text/plain",
                       raw_http_response_verified=True, final_url=artifact.url)
    return NativeWorkflowProvider(cwd=ctx.cwd, isolation_context=ctx,
                                  runner=LocalPreflightRunner(ctx, inspect=inspected(ctx)),
                                  artifact_fetcher=fetch, native_runtime=runtime)


def test_default_native_home_uses_a_short_owned_root_instead_of_archive_workspace(tmp_path, monkeypatch):
    from research_swarm import native_workflow_worker as worker

    selected = provider(tmp_path)
    context = selected._isolation_context
    selected._isolation_context = None
    selected._operator_candidate = SimpleNamespace(
        binary_pin=context.binary_pin, executable=context.executable,
        manifest_sha256="a" * 64, assert_unchanged=lambda: None,
    )
    selected.executable = str(context.executable)
    owned = tmp_path / "short-owned-native"
    owned.mkdir()
    calls = []
    def allocate(*, prefix):
        calls.append(prefix)
        return str(owned)
    captured = []
    def prepare(**kwargs):
        captured.append(kwargs)
        return context
    monkeypatch.setattr(worker, "prepare_isolated_grok", prepare)
    monkeypatch.setattr("tempfile.mkdtemp", allocate)
    selected.invoke(invocation(tmp_path))
    assert len(calls) == 1
    assert captured[0]["root"] == owned / "h"
    assert captured[0]["cwd"] == owned / "w"


def test_hybrid_provider_retains_family_and_citations_and_emits_honest_partial_usage(tmp_path):
    result = provider(tmp_path).invoke(invocation(tmp_path))
    receipt = result.receipt.to_dict()
    assert receipt["provider"] == "grok-workflow-fixture"
    native = receipt["native_workflow"]
    assert native["workflow_id"] == packet()["workflow_id"]
    assert len(native["session_traces"]) == len(packet()["session_documents"])
    assert native["parent_completion_origin"]["client_keepalive"] is False
    assert native["url_dispositions"] and all(x["state"] == "retained" for x in native["url_dispositions"])
    assert any(x["url"] == "https://example.org/report-only" for x in native["url_dispositions"])
    assert receipt["total_tokens"] is None and receipt["usage_missing_reason"]
    assert "mcp_readiness" not in receipt
    assert not result.output.verification_results
    assert all(c["relation"] == "insufficient" and c["quote"] is None for c in result.output.claims)
    assert list((tmp_path / "provider").rglob("script.rhai"))
    assert list((tmp_path / "provider").rglob("receipt.json"))
    assert list((tmp_path / "provider").rglob("schema.json"))
    assert list((tmp_path / "provider").rglob("session-binding.json"))
    assert list((tmp_path / "provider").rglob("worker-output.json"))


@pytest.mark.parametrize("corruption", ["script", "session", "args", "shutdown", "report"])
def test_invalid_native_family_never_becomes_a_provider_result(tmp_path, corruption):
    def invalid(*args):
        captured = snapshot(*args)
        if corruption == "script":
            return replace(captured, script=captured.script + b"\n")
        if corruption == "session":
            return replace(captured, parent_session_id="00000000-0000-4000-8000-000000000999")
        if corruption == "args":
            return replace(captured, args=b"{}")
        if corruption == "report":
            return replace(captured, report=b"")
        return replace(captured, shutdown={"exit_code": 1, "forced_termination": True})
    with pytest.raises(ProviderError):
        provider(tmp_path, runtime=invalid).invoke(invocation(tmp_path))
    assert not list((tmp_path / "provider").rglob("receipt.json"))
    terminals = list((tmp_path / "provider").rglob("terminal.json"))
    assert len(terminals) == 1
    assert json.loads(terminals[0].read_text())["state"] == "native_workflow_failed"


def test_an_injected_native_context_cannot_reuse_material_from_another_attempt(tmp_path):
    selected = provider(tmp_path)
    inv = invocation(tmp_path)
    changed = replace(inv, request={**inv.request, "deliverable": "Different sealed task material"})
    with pytest.raises(ProviderError, match="material"):
        selected.invoke(changed)


def test_duplicate_native_prompt_member_is_not_accepted_as_material_proof(tmp_path):
    def duplicate(*args):
        captured = snapshot(*args)
        state = json.loads(captured.manifest)["state"]
        sid = next(row["agent_id"] for row in state["agents"] if row.get("phase") == "Research" and row.get("state") == "done")
        stream = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(captured.traces[sid]), mode="r:gz") as original:
            members = [(member.name, original.extractfile(member).read()) for member in original.getmembers()]
        members.append(next(row for row in members if row[0].endswith("system_prompt.txt")))
        with tarfile.open(fileobj=stream, mode="w:gz") as archive:
            for name, raw in members:
                item = tarfile.TarInfo(name)
                item.size = len(raw)
                archive.addfile(item, io.BytesIO(raw))
        return replace(captured, traces={**captured.traces, sid: stream.getvalue()})
    with pytest.raises(ProviderError) as refused:
        provider(tmp_path, runtime=duplicate).invoke(invocation(tmp_path))
    assert refused.value.code == "NATIVE_WORKFLOW_TRACE_INVALID"


def test_native_reconciliation_does_not_dispatch_a_cli_recovery_attempt(tmp_path, monkeypatch):
    selected = provider(tmp_path)
    def forbidden(*args, **kwargs):
        raise AssertionError("native reconciliation must use retained proof only")
    monkeypatch.setattr(selected, "_export_trace", forbidden)
    assert selected.reconcile(packet()["parent_session_id"], trace_dir=tmp_path / "provider") is None


def test_native_reconciliation_recovers_the_retained_receipt_without_dispatch(tmp_path, monkeypatch):
    selected = provider(tmp_path)
    inv = invocation(tmp_path)
    completed = selected.invoke(inv)
    def forbidden(*args, **kwargs):
        raise AssertionError("native reconciliation must not dispatch a new process")
    monkeypatch.setattr(selected, "_export_trace", forbidden)
    recovered = selected.reconcile(inv.session_id, trace_dir=inv.trace_dir)
    assert recovered is not None
    assert recovered.to_dict() == completed.receipt.to_dict()


def test_native_reconciliation_refuses_a_changed_family_evidence_bundle(tmp_path):
    selected = provider(tmp_path)
    inv = invocation(tmp_path)
    completed = selected.invoke(inv)
    bundle = Path(completed.receipt.provider_artifact_paths["native_evidence"])
    bundle.write_bytes(bundle.read_bytes() + b"unexpected trailing bytes")
    assert selected.reconcile(inv.session_id, trace_dir=inv.trace_dir) is None
