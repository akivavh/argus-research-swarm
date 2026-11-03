"""The host's TEAM grant, rather than trace content, authorizes board calls."""

from __future__ import annotations

import io
import hashlib
import json
import subprocess
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    _tool_names_from_trace,
    _tool_receipts_from_trace,
    _canonical_bytes,
)
from tests.test_grok_isolation import (
    LocalPreflightRunner,
    _team_inspect,
    context_fixture,
    sterile_inspect,
)
from tests.test_runtime_contract_policy import catalog_result, empty_output, invocation


def _board_record(action: str = "read_board", server: str = "team-board") -> dict:
    return {
        "tool_name": f"{server}__{action}",
        "call_id": "board-read",
        "arguments": {},
        "result": {"untrusted": True, "entries": []},
    }


def _provider(record: dict, *, context=None) -> GrokCLIProvider:
    def runner(command: list[str], **_) -> subprocess.CompletedProcess[str]:
        if len(command) > 1 and command[1] == "trace":
            documents = [
                {
                    "session_id": command[2],
                    "requested_model": "grok-4.6",
                    "resolved_model": "grok-4.6-build",
                },
                record,
            ]
            content = json.dumps(documents).encode()
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                info = tarfile.TarInfo("trace/events.json")
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            Path(command[command.index("--output") + 1]).write_bytes(raw.getvalue())
            return subprocess.CompletedProcess(command, 0, "{}", "")
        return subprocess.CompletedProcess(command, 0, json.dumps(empty_output()), "")

    def catalog(command, **kwargs):
        if context is not None and (
            command[-1] == "--version" or "inspect" in command or "plugin" in command
        ):
            inspect = (
                _team_inspect(context)
                if "team-board" in context.allowlisted_mcp_servers
                else sterile_inspect(context)
            )
            return LocalPreflightRunner(context, inspect=inspect)(command, **kwargs)
        return catalog_result(command)

    return GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        isolation_context=context,
        allow_unisolated_test_provider=True,
    )


def _captured_provider(tmp_path: Path, record: dict, *, board: bool = True):
    tmp_path.mkdir(parents=True, exist_ok=True)
    board_path = tmp_path / "run/runtime/team-board.v1.jsonl" if board else None
    context = context_fixture(tmp_path, team_board_path=board_path)
    binary = context.executable.read_bytes() + b" web_search web_fetch"
    context.executable.write_bytes(binary)
    context = replace(
        context, binary_pin=replace(context.binary_pin, sha256=hashlib.sha256(binary).hexdigest())
    )
    return _provider(record, context=context)


@pytest.mark.parametrize("topology", ["PANEL", "BATCHES", ""])
def test_provider_rejects_board_without_host_team_topology(
    tmp_path: Path, topology: str
) -> None:
    # Request/trace text cannot grant TEAM when the resolved host field does not.
    bound = invocation(tmp_path)
    bound = replace(bound, topology=topology, request={**bound.request, "mode": "TEAM"})
    with pytest.raises(ProviderError) as captured:
        _provider(_board_record()).invoke(bound)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize("action", ["post_coverage", "read_board"])
def test_provider_accepts_only_host_resolved_team_board(
    tmp_path: Path, action: str
) -> None:
    # AUTO request is intentionally retained: topology was resolved by the host.
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="librarian")
    result = _captured_provider(tmp_path / "context", _board_record(action)).invoke(bound)
    assert result.receipt.tool_names == ()
    assert result.receipt.tool_receipts == ()


@pytest.mark.parametrize(
    ("action", "server"),
    [("instruct_sibling", "team-board"), ("read_board", "foreign")],
)
def test_provider_team_still_rejects_extra_actions_and_foreign_server(
    tmp_path: Path, action: str, server: str
) -> None:
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="librarian")
    with pytest.raises(ProviderError) as captured:
        _captured_provider(tmp_path / "context", _board_record(action, server)).invoke(bound)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize("extract", [_tool_names_from_trace, _tool_receipts_from_trace])
def test_trace_helpers_default_to_no_team_grant(extract) -> None:
    with pytest.raises(ProviderError) as captured:
        extract([_board_record()])
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize("topology", ["PANEL", "BATCHES", "TEAM"])
def test_reconcile_uses_retained_host_allowlist_not_trace_opt_in(
    tmp_path: Path, topology: str
) -> None:
    provider = _captured_provider(
        tmp_path / "context", _board_record(), board=topology == "TEAM"
    )
    bound = replace(invocation(tmp_path), topology=topology, host_member_id="librarian")
    try:
        provider.invoke(bound)
    except ProviderError as exc:
        # Reconciliation must enforce the same rejection on a retained trace.
        assert exc.code == "TRACE_TOOL_POLICY_VIOLATION"
    if topology == "TEAM":
        receipt = provider.reconcile(bound.session_id, trace_dir=tmp_path)
        assert receipt is not None
        assert receipt.tool_names == ()
        assert receipt.tool_receipts == ()
    else:
        with pytest.raises(ProviderError) as captured:
            provider.reconcile(bound.session_id, trace_dir=tmp_path)
        assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize("missing", ["command", "post_coverage", "read_board"])
def test_reconcile_does_not_recover_team_grant_from_trace(
    tmp_path: Path, missing: str
) -> None:
    record = {**_board_record(), "topology": "TEAM", "request": {"mode": "TEAM"}}
    provider = _captured_provider(tmp_path / "context", record)
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="librarian")
    result = provider.invoke(bound)
    command_path = Path(result.receipt.provider_artifact_paths["command"])
    if missing == "command":
        command_path.unlink()
    else:
        command = json.loads(command_path.read_text(encoding="utf-8"))
        pattern_index = command.index(f"MCPTool(team-board__{missing})")
        assert command[pattern_index - 1] == "--allow"
        del command[pattern_index - 1 : pattern_index + 1]
        command_path.write_text(json.dumps(command), encoding="utf-8")
    with pytest.raises(ProviderError) as captured:
        provider.reconcile(bound.session_id, trace_dir=tmp_path)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_one_provider_cannot_carry_team_grant_to_later_panel(tmp_path: Path) -> None:
    provider = _captured_provider(tmp_path / "context", _board_record())
    team = replace(invocation(tmp_path / "team"), topology="TEAM")
    assert provider.invoke(team).receipt.tool_receipts == ()
    panel = replace(invocation(tmp_path / "panel"), topology="PANEL")
    with pytest.raises(ProviderError) as captured:
        provider.invoke(panel)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize(
    ("topology", "board"),
    [("TEAM", False), ("PANEL", True), ("BATCHES", True), ("", True)],
)
def test_provider_requires_both_host_team_and_team_isolation_capture(
    tmp_path: Path, topology: str, board: bool
) -> None:
    provider = _captured_provider(tmp_path / "context", _board_record(), board=board)
    bound = replace(invocation(tmp_path), topology=topology, host_member_id="librarian")
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


@pytest.mark.parametrize("mutation", [
    "binding_missing", "binding_session", "binding_attempt", "binding_run",
    "authorization_missing", "authorization_session", "authorization_attempt",
    "receipt_missing", "receipt_session", "receipt_attempt",
    "command_hash", "trace_hash", "preflight_hash", "command_bytes",
    "command_session", "authorization_digest",
])
def test_reconcile_rejects_unbound_archived_team_grant(
    tmp_path: Path, mutation: str
) -> None:
    provider = _captured_provider(tmp_path / "context", _board_record())
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="librarian")
    result = provider.invoke(bound)
    paths = result.receipt.provider_artifact_paths
    kind, change = mutation.rsplit("_", 1)
    artifact_kind = {"binding": "session_binding", "command": "receipt",
                     "trace": "receipt", "preflight": "receipt"}.get(kind, kind)
    path = Path(paths[artifact_kind])
    if change == "missing":
        path.unlink()
    else:
        document = json.loads(path.read_text(encoding="utf-8"))
        if kind == "command" and change in {"bytes", "session"}:
            command_path = Path(paths["command"])
            command = json.loads(command_path.read_bytes())
            if change == "bytes":
                command.append("--foreign-argument")
            else:
                command[command.index("--session-id") + 1] = "00000000-0000-0000-0000-000000000001"
            command_path.write_text(json.dumps(command), encoding="utf-8")
            if change == "session":
                document["command_sha256"] = hashlib.sha256(command_path.read_bytes()).hexdigest()
        elif change == "digest":
            document["authorization_sha256"] = "0" * 64
        elif change == "hash":
            document[f"{kind}_sha256"] = "0" * 64
        elif change == "session":
            document["session_id"] = "00000000-0000-0000-0000-000000000001"
        elif change == "attempt":
            document["attempt_id"] = "attempt:foreign"
        else:
            document["run_id"] = "run-foreign"
        path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(ProviderError) as captured:
        provider.reconcile(bound.session_id, trace_dir=tmp_path)
    assert captured.value.code == "PROVIDER_ARCHIVE_INVALID"


def test_reconcile_valid_old_team_capture_needs_no_available_binary(tmp_path: Path) -> None:
    writer = _captured_provider(tmp_path / "context", _board_record())
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="librarian")
    result = writer.invoke(bound)
    binding = json.loads(Path(result.receipt.provider_artifact_paths["session_binding"]).read_text())
    assert "topology" not in binding

    def forbidden(*args, **kwargs):
        __tracebackhide__ = True
        raise AssertionError("An already retained TEAM trace needs no live CLI probe.")

    reader = GrokCLIProvider(
        executable=str(tmp_path / "unavailable-grok.exe"),
        runner=forbidden, catalog_runner=forbidden,
        allow_unisolated_test_provider=True,
    )
    receipt = reader.reconcile(bound.session_id, trace_dir=tmp_path)
    assert receipt is not None
    assert receipt.tool_names == ()
    assert receipt.tool_receipts == ()


def test_reconcile_rejects_team_grant_with_non_team_preflight(tmp_path: Path) -> None:
    team = _captured_provider(tmp_path / "team-context", _board_record())
    bound = replace(invocation(tmp_path / "team"), topology="TEAM")
    result = team.invoke(bound)
    non_team = _captured_provider(tmp_path / "panel-context", {}, board=False)
    other = non_team.invoke(replace(invocation(tmp_path / "panel"), topology="PANEL"))
    non_team_capture = Path(other.receipt.provider_artifact_paths["preflight"]).read_bytes()
    receipt_path = Path(result.receipt.provider_artifact_paths["receipt"])
    receipt = json.loads(receipt_path.read_bytes())
    receipt["preflight_sha256"] = json.loads(non_team_capture)["sha256"]
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    Path(result.receipt.provider_artifact_paths["preflight"]).write_bytes(non_team_capture)
    with pytest.raises(ProviderError) as captured:
        team.reconcile(bound.session_id, trace_dir=bound.trace_dir)
    assert captured.value.code == "PROVIDER_ARCHIVE_INVALID"


@pytest.mark.parametrize("config_hash", [None, "invalid-config-hash"])
def test_reconcile_requires_configuration_hash_in_native_team_capture(
    tmp_path: Path, config_hash: str | None
) -> None:
    provider = _captured_provider(tmp_path / "context", _board_record())
    bound = replace(invocation(tmp_path), topology="TEAM")
    result = provider.invoke(bound)
    paths = result.receipt.provider_artifact_paths
    preflight_path = Path(paths["preflight"])
    preflight = json.loads(preflight_path.read_bytes())
    isolation = preflight["isolation"]
    if config_hash is None:
        isolation.pop("sterile_config_sha256")
    else:
        isolation["sterile_config_sha256"] = config_hash
    # Internally consistent seals cannot replace the missing native authority.
    isolation.pop("sha256")
    isolation["sha256"] = hashlib.sha256(_canonical_bytes(isolation)).hexdigest()
    preflight["isolation_sha256"] = isolation["sha256"]
    preflight.pop("sha256")
    preflight["sha256"] = hashlib.sha256(_canonical_bytes(preflight)).hexdigest()
    preflight_path.write_bytes(_canonical_bytes(preflight))
    receipt_path = Path(paths["receipt"])
    receipt = json.loads(receipt_path.read_bytes())
    receipt["preflight_sha256"] = preflight["sha256"]
    receipt_path.write_bytes(_canonical_bytes(receipt))
    with pytest.raises(ProviderError) as captured:
        provider.reconcile(bound.session_id, trace_dir=tmp_path)
    assert captured.value.code == "PROVIDER_ARCHIVE_INVALID"
