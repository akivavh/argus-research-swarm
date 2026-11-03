"""Synthetic offline observations do not establish real X availability."""
from copy import deepcopy
from dataclasses import replace
import json
import uuid

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.catalog import Catalog, capacity_benchmark_pack_sha256, validate_capacity_benchmark_pack
from research_swarm.capacity_live import CapacityLiveError, _invocation, _verify_command_contract
from research_swarm.provider import GrokCLIProvider, ProviderArtifact, ProviderError, ScriptedProvider
from research_swarm.models import CatalogError
from tests.test_dynamic_runtime_store import capacity_pack, capacity_result
from tests.test_checkpoint_recovery import _empty_output


V1 = {"version": "web-tools.v1", "allowed_tools": ["WebSearch", "WebFetch"]}
V2 = {"version": "web-tools.v2", "allowed_tools": ["WebSearch", "WebFetch", "XSearch"]}


@pytest.fixture(autouse=True)
def _no_capacity_network(monkeypatch):
    import socket
    def forbidden(*_, **__):
        raise AssertionError("offline capacity validation must not connect a socket")
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def test_exact_capacity_contracts_preserve_original_pack_bytes():
    legacy = capacity_pack()
    assert legacy["pack_sha256"] == "2757a40dc01c9d9ede12213e8790a629a45e7ddc1460d2abc8ca40f574ad7b37"
    assert validate_capacity_benchmark_pack(legacy) == legacy
    modern = capacity_pack(tool_contract=V2)
    modern["version"] = "2"
    modern["pack_sha256"] = capacity_benchmark_pack_sha256(modern)
    assert validate_capacity_benchmark_pack(modern) == modern
    assert modern["pack_sha256"] != legacy["pack_sha256"]


@pytest.mark.parametrize("contract", [
    None, False, "web-tools.v1", [],
    {"version": "web-tools.v3", "allowed_tools": V2["allowed_tools"]},
    {**V1, "allowed_tools": V2["allowed_tools"]}, {**V2, "allowed_tools": V1["allowed_tools"]},
    {**V2, "extra": True}, {**V2, "allowed_tools": [*V2["allowed_tools"], "Bash"]},
    {**V2, "allowed_tools": list(reversed(V2["allowed_tools"]))},
])
def test_unknown_extra_or_mismatched_contract_is_not_a_grant(contract):
    with pytest.raises(CatalogError):
        validate_capacity_benchmark_pack(capacity_pack(tool_contract=contract))


def invocation(tmp_path, contract):
    return _invocation(capacity_pack()["workloads"][0], execution_id=str(uuid.uuid4()),
        concurrency=1, index=0, session_id=str(uuid.uuid4()), provider_root=tmp_path,
        tool_contract=contract)


def native_export(session_id, documents, damage=None):
    """Pinned native trace_cmd + ConversationItem + SessionUpdateEnvelope layout."""
    import io
    import tarfile
    metadata = {"session_id": session_id, "grok_version": "1.0.46", "os": "windows",
                "arch": "x86_64", "exported_at": "2026-11-03T00:00:05Z", "memtrace_files": 0}
    history = [d for d in documents if d.get("type") == "backend_tool_call"]
    history.append({"type": "assistant", "content": "{}", "model_id": "grok-4.6-build"})
    updates = [{"timestamp": 1793664000, "method": "session/update",
                "params": {"sessionId": session_id, "update": d}}
               for d in documents if "sessionUpdate" in d]
    for record in documents:
        if record.get("tool_name") == "WebFetch":
            history.extend([
                {"type": "assistant", "content": "", "tool_calls": [{"id": record["call_id"],
                    "name": "web_fetch", "arguments": json.dumps(record["arguments"])}]},
                {"type": "tool_result", "tool_call_id": record["call_id"], "content": record["result"]["content"]},
            ])
            updates.append({"timestamp": 1793664000, "method": "session/update", "params": {
                "sessionId": session_id, "update": {"sessionUpdate": "tool_call_update",
                    "toolCallId": record["call_id"], "status": "completed",
                    "rawOutput": record["result"]["content"]}}})
    if damage == "wrong_session":
        metadata["session_id"] = str(uuid.uuid4())
    elif damage == "wrong_update_session":
        updates[-1]["params"]["sessionId"] = str(uuid.uuid4())
    elif damage == "history_role":
        history = [{"type": "tool_result", "tool_call_id": "remote", "content": json.dumps(history)}]
    elif damage == "updates_role":
        updates = history
    elif damage == "history_list":
        history = [history]
    elif damage == "updates_list":
        updates = [updates]
    elif damage == "bare_updates":
        updates = [d["params"]["update"] for d in updates]
    elif damage == "metadata_calls":
        metadata["calls"] = history
        history = [d for d in history if d.get("type") != "backend_tool_call"]
    elif damage == "wrong_method":
        updates[0]["method"] = "tool/result"
    elif damage == "missing_timestamp":
        updates[0].pop("timestamp")
    elif damage == "string_timestamp":
        updates[0]["timestamp"] = str(updates[0]["timestamp"])
    elif damage == "contradictory_history":
        conflict = deepcopy(history[0])
        conflict["kind"]["input"] = '{"query":"different native call arguments"}'
        history.append(conflict)
    elif damage == "contradictory_updates":
        conflict = deepcopy(updates[1])
        conflict["params"]["update"]["rawOutput"]["input"] = '{"query":"different native call arguments"}'
        updates.append(conflict)
    elif damage in {"web_failed", "web_denied", "web_error"}:
        updates[-1]["params"]["update"]["status"] = damage.removeprefix("web_")
    elif damage == "web_is_error":
        updates[-1]["params"]["update"]["rawOutput"] = {"isError": True}
    elif damage == "web_completion_missing":
        updates.pop()
    elif damage == "web_wrong_call":
        updates[-1]["params"]["update"]["toolCallId"] = "foreign-web-call"
    elif damage == "web_result_mismatch":
        updates[-1]["params"]["update"]["rawOutput"] = "DIFFERENT WEB COMPLETION CONTENT"
    elif damage == "duplicate_web_completion":
        conflict = deepcopy(updates[-1])
        conflict["params"]["update"]["rawOutput"] = "DIFFERENT WEB COMPLETION CONTENT"
        updates.append(conflict)
    elif damage == "x_failed":
        updates[1]["params"]["update"]["status"] = "failed"
    elif damage == "x_is_error":
        updates[1]["params"]["update"]["rawOutput"]["isError"] = True
    members = {"export_metadata.json": json.dumps(metadata).encode(),
               "chat_history.jsonl": b"".join(json.dumps(d).encode() + b"\n" for d in history),
               "updates.jsonl": b"".join(json.dumps(d).encode() + b"\n" for d in updates)}
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        for name, content in members.items():
            if damage == "wrong_member" and name == "updates.jsonl":
                name = "tool_results/remote-json-payload.json"
            member = tarfile.TarInfo(f"{session_id}/{name}")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
            if damage == "duplicate_member" and name == "updates.jsonl":
                archive.addfile(member, io.BytesIO(content))
    return raw.getvalue()


@pytest.mark.parametrize("contract,mode", [(V1, "web_first"), (V2, "x_first")])
def test_capacity_invocation_and_native_command_use_only_selected_contract(tmp_path, contract, mode):
    bound = invocation(tmp_path, contract)
    assert bound.request["search_plan"]["default"] == mode
    assert set(bound.allowed_native_tools) == set(contract["allowed_tools"])
    command = GrokCLIProvider().build_command(bound, tmp_path / "prompt.txt")
    path = tmp_path / "command.json"
    path.write_text(json.dumps(command))
    _verify_command_contract(path, tool_contract=contract)
    other = V2 if contract == V1 else V1
    with pytest.raises(CapacityLiveError):
        _verify_command_contract(path, tool_contract=other)
    command += ["--allow", "Bash"]
    path.write_text(json.dumps(command))
    with pytest.raises(CapacityLiveError):
        _verify_command_contract(path, tool_contract=contract)


def test_v2_old_web_metadata_or_alias_cannot_calibrate_x(tmp_path):
    catalog = Catalog(tmp_path)
    pack = capacity_pack(tool_contract=V2)
    called = []
    def runner(level, selected):
        called.append(level)
        result = capacity_result(level, selected)
        for receipt in result["receipts"]:
            receipt.update(tool_names=["XSearch", "WebFetch"], available_tools=V2["allowed_tools"])
        return result
    profile = catalog.benchmark_capacity(pack, runner)
    assert profile["status"] == "uncalibrated"
    assert called == [1]
    assert profile["levels"][0]["status"] == "FAIL"
    assert catalog.capacity_profile() == profile


def native_tool_case(tmp_path, variant="x_keyword_search"):
    from research_swarm.provider import _grok_x_search_record
    from tests.test_runtime_contract_policy import x_search_documents
    bound = invocation(tmp_path, V2)
    documents = x_search_documents(variant=variant)
    native = documents[0]
    decoded = _grok_x_search_record(native["kind"])
    assert decoded is not None
    _, call_id, args, output, status = decoded
    web_arguments = {"url": "https://example.org/issue-278"}
    web_content = "offline primary fixture"
    web_result_sha = sha256_bytes(canonical_json(web_content))
    documents.append({"tool_name": "WebFetch", "call_id": "web-1", "arguments": web_arguments,
                      "result": {"content": web_content}})
    rows = ({"call_id": call_id, "tool_name": "XSearch", "arguments_sha256": sha256_bytes(canonical_json(args)),
             "result_sha256": sha256_bytes(canonical_json(output)), "status": status},
            {"call_id": "web-1", "tool_name": "WebFetch",
             "arguments_sha256": sha256_bytes(canonical_json(json.dumps(web_arguments))),
             "result_sha256": web_result_sha, "artifact_sha256": sha256_bytes(web_content.encode()), "status": "observed"})
    artifact = ProviderArtifact("primary", "https://example.org/issue-278", "text/plain", web_content.encode(),
        tool_call_id="web-1", tool_result_sha256=web_result_sha)
    base = ScriptedProvider([_empty_output()]).invoke(bound)
    result = replace(base, receipt=replace(base.receipt, tool_names=("XSearch", "WebFetch"), tool_receipts=rows),
                     artifacts=(artifact,))
    return result, documents, artifact


@pytest.mark.parametrize("variant", ["x_keyword_search", "x_semantic_search", "x_user_search", "x_thread_fetch"])
def test_live_x_evidence_requires_native_variant_and_bound_web_capture(tmp_path, variant):
    from research_swarm.capacity_live import _v2_tool_evidence
    result, documents, artifact = native_tool_case(tmp_path, variant)
    sid = result.receipt.session_id
    native = documents[0]
    proof = _v2_tool_evidence(result, native_export(sid, documents), tmp_path, tmp_path)
    assert proof["tool_contract"] == V2
    assert proof["x_calls"][0]["variant"] == variant
    assert proof["web_captures"][0]["sha256"] == sha256_bytes(artifact.raw_bytes)
    for unproven in ([native], [{"type": "assistant", "content": json.dumps(native)}],
                      [{"type": "tool_result", "content": native}],
                      [{"type": "backend_tool_call", "kind": {**native["kind"], "name": "x_unknown_search"}}]):
        with pytest.raises((CapacityLiveError, ProviderError)):
            _v2_tool_evidence(result, native_export(sid, unproven), tmp_path, tmp_path)
    wrong_identity = deepcopy(documents)
    wrong_identity[2]["toolCallId"] = "foreign-call"
    with pytest.raises(CapacityLiveError, match="identity"):
        _v2_tool_evidence(result, native_export(sid, wrong_identity), tmp_path, tmp_path)
    with pytest.raises(CapacityLiveError):
        _v2_tool_evidence(replace(result, artifacts=()), native_export(sid, documents), tmp_path, tmp_path)
    with pytest.raises(CapacityLiveError):
        _v2_tool_evidence(replace(result, artifacts=(replace(artifact, tool_result_sha256="c" * 64),)),
                          native_export(sid, documents), tmp_path, tmp_path)


@pytest.mark.parametrize("damage", [
    "wrong_session", "wrong_update_session", "history_role", "updates_role", "history_list", "updates_list",
    "bare_updates", "metadata_calls", "wrong_method", "missing_timestamp", "string_timestamp",
    "contradictory_history", "contradictory_updates", "wrong_member", "duplicate_member",
    "web_failed", "web_denied", "web_error", "web_is_error", "web_completion_missing", "web_wrong_call",
    "web_result_mismatch", "duplicate_web_completion",
    "x_failed", "x_is_error",
])
def test_native_provenance_cannot_be_replaced_by_matching_payload_or_capture(tmp_path, damage):
    from research_swarm.capacity_live import _v2_tool_evidence
    result, documents, _ = native_tool_case(tmp_path)
    raw = native_export(result.receipt.session_id, documents, damage)
    with pytest.raises((CapacityLiveError, ProviderError)):
        _v2_tool_evidence(result, raw, tmp_path, tmp_path)


@pytest.mark.parametrize("status", ["failed", "error", "denied"])
def test_failed_web_receipt_cannot_be_promoted_by_a_native_completion(tmp_path, status):
    from research_swarm.capacity_live import _v2_tool_evidence
    result, documents, _ = native_tool_case(tmp_path)
    rows = tuple({**row, "status": status} if row["tool_name"] == "WebFetch" else row
                 for row in result.receipt.tool_receipts)
    result = replace(result, receipt=replace(result.receipt, tool_receipts=rows))
    with pytest.raises(CapacityLiveError):
        _v2_tool_evidence(result, native_export(result.receipt.session_id, documents), tmp_path, tmp_path)


@pytest.mark.parametrize("contract,damage", [(V1, None), (V2, "capture"), (V2, "trace"), (V2, "remote_member"),
    (V2, "web_result_mismatch"), (V2, "duplicate_web_completion"),
    (V2, "artifact_bytes_mismatch"),
    *[(V2, kind) for kind in ("auth_without_x", "auth_extra_tool", "auth_wrong_run", "auth_wrong_session",
                             "auth_wrong_attempt", "auth_wrong_model", "auth_invalid_state", "auth_nonnull_grant_path")]])
def test_selected_contract_runs_through_native_adapter_fixture_and_catalog(tmp_path, contract, damage):
    """Full local adapter/retention path, with every subprocess/network call injected."""
    import io
    import subprocess
    import tarfile
    from pathlib import Path
    from research_swarm.capacity_live import create_capacity_runner
    from tests.test_runtime_contract_policy import catalog_result, empty_output, x_search_documents
    commands = []
    def command_runner(command, **_):
        commands.append(command)
        if len(command) > 1 and command[1] == "trace":
            documents = [{"session_id": command[2], "requested_model": "grok-4.6",
                          "resolved_model": "grok-4.6-build"}]
            if contract == V2:
                documents.extend(x_search_documents())
            documents.append({"tool_name": "WebFetch", "call_id": "fetch-primary",
                              "arguments": {"url": "https://example.org/issue-278"},
                              "result": {"content": "offline issue 278 capacity capture"}, "status": "completed"})
            if damage == "remote_member":
                raw = io.BytesIO()
                with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                    data = json.dumps(documents).encode()
                    member = tarfile.TarInfo("tool_results/remote-json-payload.json")
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
                content = raw.getvalue()
            else:
                content = native_export(command[2], documents, damage if damage not in {"capture", "trace"} else None)
            Path(command[command.index("--output") + 1]).write_bytes(content)
            return subprocess.CompletedProcess(command, 0, "{}", "")
        sources = [{"source_id": "primary", "parent_source_id": None, "kind": "material",
                    "url": "https://example.org/issue-278", "title": "Offline fixture",
                    "publisher": "fixture", "authority": "primary_publisher", "scope": "about_source_content",
                    "observed_at": "2026-11-03", "access_state": "retrieved", "exact_gap": None}]
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output(sources=sources)), "")
    def factory(_):
        provider = GrokCLIProvider(runner=command_runner, catalog_runner=lambda command, **_: catalog_result(command),
                                   allow_unisolated_test_provider=True)
        original = provider.invoke
        def invoke(bound):
            result = original(bound)
            if damage == "artifact_bytes_mismatch":
                return replace(result, artifacts=tuple(replace(a, raw_bytes=b"DIFFERENT CAPTURE BYTES") for a in result.artifacts))
            if isinstance(damage, str) and damage.startswith("auth_"):
                path = Path(result.receipt.provider_artifact_paths["authorization"])
                authorization = json.loads(path.read_text())
                changes = {
                    "auth_without_x": ("allowed_tools", ["WebSearch", "WebFetch"]),
                    "auth_extra_tool": ("allowed_tools", ["WebFetch", "WebSearch", "XSearch", "Bash"]),
                    "auth_wrong_run": ("run_id", "foreign-run"),
                    "auth_wrong_session": ("session_id", str(uuid.uuid4())),
                    "auth_wrong_attempt": ("attempt_id", "foreign-attempt"),
                    "auth_wrong_model": ("requested_model", "other-model"),
                    "auth_invalid_state": ("authorization_state", "fabricated-state"),
                    "auth_nonnull_grant_path": ("authorization_grant_path", "grants/fixture-only"),
                }
                key, value = changes[damage]
                authorization[key] = value
                path.write_text(json.dumps(authorization))
            return result
        provider.invoke = invoke
        return provider
    pack = capacity_pack(tool_contract=contract)
    if contract == V2:
        pack.update(pack_id="offline-issue-278-v2", version="2")
        pack["pack_sha256"] = capacity_benchmark_pack_sha256(pack)
    catalog = Catalog(tmp_path)
    runner = create_capacity_runner(root=tmp_path, provider_factory=factory)
    profile = catalog.benchmark_capacity(pack, runner)
    if (damage in {"remote_member", "web_result_mismatch", "duplicate_web_completion", "artifact_bytes_mismatch"}
        or isinstance(damage, str) and damage.startswith("auth_")):
        assert profile["status"] == "uncalibrated", "contradictory provider proof cannot calibrate capacity"
        assert profile["levels"][0]["status"] == "FAIL"
        assert all(level["status"] == "NOT_RUN" for level in profile["levels"][1:])
        return
    assert profile["status"] == "CALIBRATED", profile["levels"]
    assert profile["chosen_max_concurrency"] == 8
    assert catalog.capacity_profile() == profile
    assert profile["config_sha256"] == sha256_bytes(canonical_json(pack["config"]))
    model_commands = [c for c in commands if "--single" in c or "--prompt-file" in c]
    assert len(model_commands) == 15
    for command in model_commands:
        allows = [command[i + 1] for i, flag in enumerate(command[:-1]) if flag == "--allow"]
        assert ("XSearch" in allows) == (contract == V2)
    if contract == V2:
        evidence = json.loads((tmp_path / profile["levels"][0]["evidence"]["path"]).read_text())
        receipt = evidence["runner_result"]["receipts"][0]
        capture = receipt["capacity_tool_evidence"]["web_captures"][0]
        path = (tmp_path / capture["path"]) if damage == "capture" else Path(receipt["trace_path"])
        path.write_bytes(b"drift")
        with pytest.raises(CatalogError, match="drift"):
            catalog.capacity_profile()
