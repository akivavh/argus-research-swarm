"""Explicit live adapter for the sealed local 1→2→4→8 capacity benchmark.

Importing this module and constructing a runner perform no provider work.  The
CLI discovers the runner from ``benchmark-capacity`` when installed.  Each
invocation retains the complete Grok attempt directory outside normal run
archives and independently re-hashes the provider receipt and trace before a
level can be considered green by :class:`research_swarm.catalog.Catalog`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

from .archive import atomic_write, canonical_json, sha256_bytes
from .catalog import capacity_tool_contract, default_archive_root, validate_capacity_benchmark_pack
from .intake import validate_research_request
from .mcp_readiness import _json, _jsonl, _timestamp, read_native_export_members
from .models import EvidenceBranch, validate_evidence_branch
from .provider import (
    EXPECTED_BACKEND_MODEL,
    PAPER_SEARCH_MCP_ALLOW,
    PAPER_SEARCH_MCP_DENY,
    REQUESTED_MODEL,
    TEAM_BOARD_MCP_ALLOW,
    WEB_TOOLS,
    GrokCLIProvider,
    ProviderError,
    ProviderInvocation,
    ProviderReceipt,
    ProviderResult,
    verify_grok_provider_preflight_receipt,
    _grok_x_search_record,
    ResourceEnvelope,
)


_LEVELS = frozenset({1, 2, 4, 8})
_PROVIDER_ARTIFACTS = frozenset(
    {
        "prompt",
        "schema",
        "command",
        "preflight",
        "authorization",
        "session_binding",
        "stdout",
        "stderr",
        "terminal",
        "trace",
        "receipt",
    }
)
_RATE_LIMIT = re.compile(
    r"(?:\b429\b|rate[\s_-]*limit|too many requests|resource[\s_-]*exhausted)",
    re.IGNORECASE,
)
_HEX_SHA256 = re.compile(r"[a-f0-9]{64}")


class _Provider(Protocol):
    def invoke(self, invocation: ProviderInvocation) -> ProviderResult: ...


ProviderFactory = Callable[[Path], _Provider]
SessionIdFactory = Callable[[], uuid.UUID | str]


class CapacityLiveError(RuntimeError):
    """Fail-closed live benchmark construction or integrity failure."""


def _default_provider_factory(cwd: Path) -> GrokCLIProvider:
    return GrokCLIProvider(cwd=cwd, timeout_seconds=None)


def _uuid_value(factory: SessionIdFactory, label: str) -> str:
    try:
        value = str(uuid.UUID(str(factory())))
    except (ValueError, TypeError, AttributeError) as exc:
        raise CapacityLiveError(f"{label} factory must return a UUID") from exc
    return value


def _write_immutable(path: Path, value: Mapping[str, Any]) -> None:
    content = canonical_json(value) + b"\n"
    if path.exists():
        if path.read_bytes() != content:
            raise CapacityLiveError(f"immutable benchmark artifact collision: {path}")
        return
    atomic_write(path, content)


def _is_reparse(path: Path) -> bool:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(
        attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _retained_file(path_value: str, provider_root: Path, label: str) -> Path:
    path = Path(path_value).expanduser().resolve(strict=True)
    root = provider_root.resolve(strict=True)
    try:
        relative = path.relative_to(root)
    except ValueError as exc:
        raise CapacityLiveError(f"{label} escapes the capacity provider archive") from exc
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if _is_reparse(cursor):
            raise CapacityLiveError(f"{label} contains a symlink/reparse point")
    if not path.is_file():
        raise CapacityLiveError(f"{label} is not a retained file")
    return path


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _assert_digest(path: Path, expected: str | None, label: str) -> None:
    if not isinstance(expected, str) or not _HEX_SHA256.fullmatch(expected):
        raise CapacityLiveError(f"{label} receipt hash is missing or malformed")
    if _digest(path) != expected:
        raise CapacityLiveError(f"{label} bytes differ from the provider receipt")


def _verify_command_contract(path: Path, *, tool_contract: Mapping[str, Any] | None = None) -> None:
    selected = capacity_tool_contract(tool_contract)
    try:
        command = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CapacityLiveError("retained provider command is not valid JSON") from exc
    if not isinstance(command, list) or any(not isinstance(item, str) for item in command):
        raise CapacityLiveError("retained provider command must be a string array")
    required_pairs = {
        "--model": REQUESTED_MODEL,
        "--permission-mode": "dontAsk",
        "--sandbox": "read-only",
    }
    for flag, expected in required_pairs.items():
        if flag not in command:
            raise CapacityLiveError(f"retained provider command omits {flag}")
        index = command.index(flag)
        if index + 1 >= len(command) or command[index + 1] != expected:
            raise CapacityLiveError(f"retained provider command changes {flag}")
    if selected["version"] == "web-tools.v2" and "--tools" in command:
        raise CapacityLiveError(
            "retained provider command narrows the built-in tool set with --tools"
        )
    if selected["version"] == "web-tools.v1" and (
        command.count("--tools") != 1 or command[command.index("--tools") + 1] != "WebSearch,WebFetch"
    ):
        raise CapacityLiveError("v1 capacity command must retain its exact web-only tool set")
    for flag in ("--no-memory", "--no-subagents", "--session-id"):
        if flag not in command:
            raise CapacityLiveError(f"retained provider command omits {flag}")
    allowed = [
        command[index + 1]
        for index, item in enumerate(command[:-1])
        if item == "--allow"
    ]
    denied = [
        command[index + 1]
        for index, item in enumerate(command[:-1])
        if item == "--deny"
    ]
    expected_allow = [*selected["allowed_tools"], *PAPER_SEARCH_MCP_ALLOW]
    if any(item.startswith("MCPTool(team-board__") for item in allowed):
        expected_allow = [*expected_allow, *TEAM_BOARD_MCP_ALLOW]
    if allowed != expected_allow:
        raise CapacityLiveError("retained provider command changes web permission rules")
    expected_denied = ([] if selected["version"] == "web-tools.v2" else ["XSearch"]) + list(PAPER_SEARCH_MCP_DENY)
    if denied != expected_denied:
        raise CapacityLiveError("retained provider command changes web permission rules")
    if "--reasoning-effort" in command or "--resume" in command:
        raise CapacityLiveError(
            "capacity command must use provider-default reasoning and a new session"
        )


def _verify_preflight(path: Path, receipt: ProviderReceipt) -> None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CapacityLiveError("retained provider preflight is not valid JSON") from exc
    if not isinstance(value, dict):
        raise CapacityLiveError("retained provider preflight must be an object")
    try:
        verify_grok_provider_preflight_receipt(value)
    except ProviderError as exc:
        raise CapacityLiveError("provider web-capability preflight is invalid") from exc
    reported = value.pop("sha256", None)
    if reported != receipt.preflight_sha256 or sha256_bytes(canonical_json(value)) != reported:
        raise CapacityLiveError("provider preflight hash is not independently reproducible")
    if value.get("requested_model") != REQUESTED_MODEL:
        raise CapacityLiveError("provider preflight requested-model mismatch")
    if value.get("expected_backend_model") != EXPECTED_BACKEND_MODEL:
        raise CapacityLiveError("provider preflight backend-model mismatch")
    aliases = value.get("available_aliases")
    if not isinstance(aliases, list) or REQUESTED_MODEL not in aliases:
        raise CapacityLiveError("provider preflight does not contain the exact requested alias")


def _verify_result(
    result: ProviderResult,
    invocation: ProviderInvocation,
    provider_root: Path,
    tool_contract: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    receipt = result.receipt
    exact = {
        "provider": "grok-cli",
        "requested_model": REQUESTED_MODEL,
        "resolved_model": REQUESTED_MODEL,
        "observed_backend_model": EXPECTED_BACKEND_MODEL,
        "session_id": invocation.session_id,
        "attempt_id": invocation.attempt_id,
        "tool_contract": "WEB",
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
        "provider_call_count": 1,
    }
    for field, expected in exact.items():
        if getattr(receipt, field) != expected:
            raise CapacityLiveError(f"provider receipt {field} drift/mismatch")
    receipt_value = receipt.to_dict()
    selected = capacity_tool_contract(tool_contract)
    if set(receipt.tool_names) - set(selected["allowed_tools"]):
        raise CapacityLiveError("provider receipt contains tools outside the selected contract")
    paths = receipt.provider_artifact_paths
    if set(paths) != _PROVIDER_ARTIFACTS:
        raise CapacityLiveError("provider receipt does not retain the complete attempt directory")
    retained = {
        name: _retained_file(str(paths[name]), provider_root, name)
        for name in sorted(_PROVIDER_ARTIFACTS)
    }
    _assert_digest(retained["prompt"], receipt.prompt_sha256, "prompt")
    _assert_digest(retained["schema"], receipt.schema_sha256, "schema")
    _assert_digest(retained["command"], receipt.command_sha256, "command")
    try:
        authorization_raw = retained["authorization"].read_bytes()
        authorization = json.loads(authorization_raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CapacityLiveError("retained provider authorization is not valid JSON") from exc
    if not isinstance(authorization, dict):
        raise CapacityLiveError("retained provider authorization must be an object")
    if authorization.get("authorization_grant_sha256") != receipt.authorization_grant_sha256:
        raise CapacityLiveError("provider authorization grant hash mismatch")
    try:
        session_binding_raw = retained["session_binding"].read_bytes()
        session_binding = json.loads(session_binding_raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CapacityLiveError("retained provider session binding is not valid JSON") from exc
    if session_binding != {
        "run_id": invocation.run_id,
        "attempt_id": invocation.attempt_id,
        "session_id": invocation.session_id,
        "resume": invocation.resume,
        "tool_contract": invocation.tool_contract,
        "frozen_corpus_sha256": invocation.frozen_corpus_sha256,
        "frozen_corpus_payload_sha256": invocation.frozen_corpus_payload_sha256,
    }:
        raise CapacityLiveError("provider session binding differs from the invocation")
    if selected["version"] == "web-tools.v2":
        # Reuse the archive's identity/null-grant validator without constructing a service.
        from .service import ResearchService, ServiceError
        try:
            ResearchService._validate_grok_attempt_bindings(invocation.run_id, receipt_value, {
                "authorization": authorization_raw, "session_binding": session_binding_raw,
            })
        except ServiceError as exc:
            raise CapacityLiveError("v2 provider authorization/session binding is invalid") from exc
        if set(authorization["allowed_tools"]) != set(selected["allowed_tools"]):
            raise CapacityLiveError("v2 provider authorization differs from the selected grant")
    _assert_digest(retained["stdout"], receipt.stdout_sha256, "stdout")
    _assert_digest(retained["stderr"], receipt.stderr_sha256, "stderr")
    _assert_digest(retained["terminal"], receipt.terminal_sha256, "terminal")
    _assert_digest(retained["trace"], receipt.trace_sha256, "trace")
    _verify_command_contract(retained["command"], tool_contract=selected)
    _verify_preflight(retained["preflight"], receipt)
    try:
        archived_receipt = json.loads(retained["receipt"].read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CapacityLiveError("retained provider receipt is not valid JSON") from exc
    if archived_receipt != receipt_value:
        raise CapacityLiveError("retained provider receipt differs from the returned receipt")
    if selected["version"] == "web-tools.v2":
        archive_root = provider_root.parent.parent.parent.parent
        receipt_value["capacity_tool_evidence"] = _v2_tool_evidence(
            result, retained["trace"].read_bytes(),
            provider_root, archive_root,
        )
        receipt_value["capacity_tool_evidence"]["native_trace"] = {
            "path": retained["trace"].relative_to(archive_root).as_posix(),
            "sha256": receipt.trace_sha256, "size": retained["trace"].stat().st_size,
        }
    trace_digest = _digest(retained["trace"])
    trace = {
        "session_id": invocation.session_id,
        "sha256": trace_digest,
        "integrity_valid": True,
        "path": retained["trace"].relative_to(provider_root.parent.parent).as_posix(),
    }
    stderr = retained["stderr"].read_text(encoding="utf-8", errors="replace")
    return receipt_value, trace, bool(_RATE_LIMIT.search(stderr))


def _v2_tool_evidence(
    result: ProviderResult, raw: bytes, provider_root: Path, archive_root: Path,
) -> dict[str, Any]:
    """Bind known native X completions and captured web bytes; never infer order."""
    sid = result.receipt.session_id
    names = {"metadata": f"{sid}/export_metadata.json", "history": f"{sid}/chat_history.jsonl",
             "updates": f"{sid}/updates.jsonl"}
    member_report = {}
    try:
        retained = read_native_export_members(raw, names, ResourceEnvelope(), member_report)
        metadata = _json(retained["metadata"])
        if not isinstance(metadata, Mapping) or metadata.get("session_id") != sid:
            raise ValueError("native_metadata_identity")
        exported = _timestamp(metadata.get("exported_at")).timestamp()
        history, updates = _jsonl(retained["history"]), _jsonl(retained["updates"])
        completions_input = []
        for row in updates:
            params = row.get("params")
            if (type(row.get("timestamp")) is not int or not 0 <= row["timestamp"] <= exported
                or row.get("method") not in {"session/update", "_x.ai/session/update"}
                or not isinstance(params, Mapping) or params.get("sessionId") != sid
                or not isinstance(params.get("update"), Mapping)):
                raise ValueError("native_update_identity")
            if row["method"] == "session/update":
                completions_input.append(params["update"])
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
        raise CapacityLiveError("v2 native member provenance/session is unverified") from exc
    rows = {row.get("call_id"): row for row in result.receipt.tool_receipts}
    fetch_calls, fetch_results = {}, {}
    for item in history:
        if item.get("type") == "assistant":
            for call in item.get("tool_calls", []):
                if not isinstance(call, Mapping) or call.get("name") != "web_fetch":
                    continue
                call_id, arguments = call.get("id"), call.get("arguments")
                if not isinstance(call_id, str) or not isinstance(arguments, str):
                    raise CapacityLiveError("native WebFetch call identity is invalid")
                if call_id in fetch_calls and fetch_calls[call_id] != arguments:
                    raise CapacityLiveError("native WebFetch call changes arguments")
                fetch_calls[call_id] = arguments
        elif item.get("type") == "tool_result":
            call_id, content = item.get("tool_call_id"), item.get("content")
            if not isinstance(call_id, str) or not isinstance(content, str):
                raise CapacityLiveError("native tool result identity is invalid")
            if call_id in fetch_results and fetch_results[call_id] != content:
                raise CapacityLiveError("native tool result changes content")
            fetch_results[call_id] = content
    completed_fetches = set()
    for update in completions_input:
        if update.get("sessionUpdate") != "tool_call_update":
            continue
        call_id = update.get("toolCallId")
        if not isinstance(call_id, str) or not call_id:
            raise CapacityLiveError("native tool completion lacks call identity")
        output = update.get("rawOutput")
        is_error = (update.get("isError") is True
                    or isinstance(output, Mapping) and output.get("isError") is True)
        if call_id in rows and (update.get("status") in {"failed", "error", "denied"} or is_error):
            raise CapacityLiveError("native tool completion failed or was denied")
        if (call_id in fetch_calls and call_id in fetch_results and update.get("status") == "completed"
            and not is_error):
            if (not isinstance(output, str)
                or sha256_bytes(canonical_json(output)) != sha256_bytes(canonical_json(fetch_results[call_id]))
                or sha256_bytes(canonical_json(output)) != rows.get(call_id, {}).get("result_sha256")):
                raise CapacityLiveError("native WebFetch completion differs from retained result")
            completed_fetches.add(call_id)
    histories, completions = {}, {}
    for role, value in [("history", row) for row in history] + [("updates", row) for row in completions_input]:
        candidate = (value.get("kind") if role == "history" and value.get("type") == "backend_tool_call" else
                     value.get("rawOutput") if role == "updates" and value.get("sessionUpdate") == "tool_call_update"
                     and value.get("status") == "completed" else None)
        if not isinstance(candidate, Mapping):
            continue
        if role == "history" and candidate.get("tool_type") != "x_search":
            continue
        decoded = _grok_x_search_record(candidate)
        if decoded is None:
            continue
        _, call_id, arguments, output, _ = decoded
        if role == "updates" and value.get("toolCallId") != call_id:
            raise CapacityLiveError("native X completion changes call identity")
        bound = {"call_id": call_id, "variant": arguments["variant"],
                 "arguments_sha256": sha256_bytes(canonical_json(arguments)),
                 "result_sha256": sha256_bytes(canonical_json(output))}
        collection = histories if role == "history" else completions
        if call_id in collection and collection[call_id] != bound:
            raise CapacityLiveError("native X call changes identity")
        collection[call_id] = bound
    calls = []
    for call_id, bound in histories.items():
        row = rows.get(call_id, {})
        if (completions.get(call_id) == bound and row.get("tool_name") == "XSearch"
            and row.get("status") == "completed"
            and all(row.get(k) == bound[k] for k in ("arguments_sha256", "result_sha256"))):
            calls.append(bound)
    if not calls:
        raise CapacityLiveError("X runtime capability remains unproven: no matched native completion")
    captures = []
    for artifact in result.artifacts:
        row = rows.get(artifact.tool_call_id, {})
        if (artifact.tool_name != "WebFetch" or not artifact.trace_verified or not artifact.raw_bytes
            or row.get("tool_name") != "WebFetch" or row.get("status") not in {"observed", "completed"}
            or artifact.tool_call_id not in completed_fetches
            or row.get("arguments_sha256") != sha256_bytes(canonical_json(fetch_calls[artifact.tool_call_id]))
            or row.get("result_sha256") != sha256_bytes(canonical_json(fetch_results[artifact.tool_call_id]))
            or row.get("artifact_sha256") != sha256_bytes(artifact.raw_bytes)
            or not artifact.tool_result_sha256 or row.get("result_sha256") != artifact.tool_result_sha256):
            continue
        path = provider_root / "capacity-captures" / (sha256_bytes(canonical_json({
            "session_id": result.receipt.session_id, "call_id": artifact.tool_call_id,
            "sha256": sha256_bytes(artifact.raw_bytes),
        })) + ".bin")
        if path.exists() and path.read_bytes() != artifact.raw_bytes:
            raise CapacityLiveError("capacity capture collision")
        atomic_write(path, artifact.raw_bytes)
        captures.append({"path": path.relative_to(archive_root).as_posix(),
            "sha256": _digest(path), "size": len(artifact.raw_bytes),
            "tool_call_id": artifact.tool_call_id, "tool_result_sha256": artifact.tool_result_sha256})
    if not captures:
        raise CapacityLiveError("v2 requires a retained trace-bound web capture")
    return {"tool_contract": capacity_tool_contract({"version": "web-tools.v2",
        "allowed_tools": ["WebSearch", "WebFetch", "XSearch"]}),
        "x_calls": calls, "web_captures": captures, "native_members": member_report}


def _invocation(
    workload: Mapping[str, Any],
    *,
    execution_id: str,
    concurrency: int,
    index: int,
    session_id: str,
    provider_root: Path,
    tool_contract: Mapping[str, Any] | None = None,
) -> ProviderInvocation:
    selected = capacity_tool_contract(tool_contract)
    request = validate_research_request(
        {
            "schema_version": "research-request.v1",
            "question": workload["question"],
            "deliverable": workload["deliverable"],
            "constraints": [],
            "mode": "SINGLE",
            "visibility": "private",
            "search_plan": {"default": "x_first" if selected["version"] == "web-tools.v2" else "web_first"},
        }
    ).to_dict()
    branch = validate_evidence_branch(
        EvidenceBranch(
            branch_id=f"capacity-{concurrency}-{index + 1}",
            parent_branch_id=None,
            capability=str(workload["capability"]),
            objective=str(workload["objective"]),
            rationale="Sealed capacity calibration workload.",
            idempotency_key=sha256_bytes(
                canonical_json(
                    {
                        "execution_id": execution_id,
                        "concurrency": concurrency,
                        "workload_id": workload["workload_id"],
                    }
                )
            ),
        )
    ).to_dict()
    return ProviderInvocation(
        run_id=f"capacity-{execution_id}",
        attempt_id=f"capacity:{execution_id}:{concurrency}:{index + 1}",
        session_id=session_id,
        branch=branch,
        request=request,
        trace_dir=provider_root,
        allowed_native_tools=tuple(selected["allowed_tools"]),
    )


def create_capacity_runner(
    *,
    root: str | os.PathLike[str] | None = None,
    provider_factory: ProviderFactory | None = None,
    session_id_factory: SessionIdFactory = uuid.uuid4,
    execution_id_factory: SessionIdFactory = uuid.uuid4,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
) -> Callable[[int, Mapping[str, Any]], Mapping[str, Any]]:
    """Create a lazy runner compatible with :meth:`Catalog.benchmark_capacity`.

    The first call creates one immutable execution archive.  A provider is not
    constructed, preflighted, or invoked until that call, which occurs only
    after the CLI's explicit live-confirmation gate.
    """

    archive_root = (
        Path(root).expanduser().resolve() if root is not None else default_archive_root()
    )
    factory = provider_factory or _default_provider_factory
    state_lock = threading.Lock()
    execution_id: str | None = None
    execution_root: Path | None = None
    provider: _Provider | None = None
    bound_pack_sha256: str | None = None
    completed_levels: set[int] = set()
    issued_session_ids: set[str] = set()

    def runner(concurrency: int, benchmark_pack: Mapping[str, Any]) -> Mapping[str, Any]:
        nonlocal execution_id, execution_root, provider, bound_pack_sha256
        if concurrency not in _LEVELS:
            raise CapacityLiveError("capacity concurrency must be one of 1, 2, 4, or 8")
        pack = validate_capacity_benchmark_pack(benchmark_pack)
        with state_lock:
            if concurrency in completed_levels:
                raise CapacityLiveError(f"capacity level {concurrency} cannot be executed twice")
            if execution_id is None:
                execution_id = _uuid_value(execution_id_factory, "execution ID")
                execution_root = (
                    archive_root / "capacity-benchmarks" / f"live-{execution_id}"
                )
                execution_root.mkdir(parents=True, exist_ok=False)
                bound_pack_sha256 = str(pack["pack_sha256"])
                _write_immutable(execution_root / "benchmark-pack.v1.json", pack)
                provider = factory(execution_root)
            elif pack["pack_sha256"] != bound_pack_sha256:
                raise CapacityLiveError("capacity runner cannot switch sealed packs mid-execution")
            completed_levels.add(concurrency)
            assert execution_root is not None and execution_id is not None and provider is not None
            active_root = execution_root
            active_id = execution_id
            active_provider = provider

        level_root = active_root / f"level-{concurrency}"
        provider_root = level_root / "provider"
        provider_root.mkdir(parents=True, exist_ok=False)
        workloads = list(pack["workloads"][:concurrency])
        session_ids = [
            _uuid_value(session_id_factory, f"level {concurrency} session {index + 1}")
            for index in range(concurrency)
        ]
        with state_lock:
            incoming_sessions = set(session_ids)
            if (
                len(incoming_sessions) != concurrency
                or incoming_sessions & issued_session_ids
            ):
                raise CapacityLiveError(
                    "capacity sessions must be distinct UUIDs across every benchmark level"
                )
            issued_session_ids.update(incoming_sessions)
        invocations = [
            _invocation(
                workload,
                execution_id=active_id,
                concurrency=concurrency,
                index=index,
                session_id=session_ids[index],
                provider_root=provider_root,
                tool_contract=pack["config"]["tool_contract"],
            )
            for index, workload in enumerate(workloads)
        ]
        _write_immutable(
            level_root / "level-plan.v1.json",
            {
                "schema_version": "capacity-level-plan.v1",
                "concurrency": concurrency,
                "pack_sha256": pack["pack_sha256"],
                "tool_contract": pack["config"]["tool_contract"],
                "workloads": [
                    {
                        "index": index,
                        "workload_id": workload["workload_id"],
                        "content_sha256": sha256_bytes(canonical_json(workload)),
                        "session_id": session_ids[index],
                        "attempt_id": invocations[index].attempt_id,
                    }
                    for index, workload in enumerate(workloads)
                ],
            },
        )

        # Exact-model preflight is deliberately inside the explicit live call
        # and before all physical sessions. A failed preflight launches none.
        preflight = getattr(active_provider, "preflight", None)
        if callable(preflight):
            preflight()

        barrier = threading.Barrier(concurrency)

        def execute(index: int) -> dict[str, Any]:
            invocation = invocations[index]
            barrier.wait()
            started = monotonic_ns()
            try:
                result = active_provider.invoke(invocation)
                elapsed = max(0, (monotonic_ns() - started) // 1_000_000)
                try:
                    receipt, trace, stderr_rate_limit = _verify_result(
                        result, invocation, provider_root, pack["config"]["tool_contract"]
                    )
                    return {
                        "index": index,
                        "latency_ms": elapsed,
                        "receipt": receipt,
                        "trace": trace,
                        "error": None,
                        "rate_limited": stderr_rate_limit,
                    }
                except Exception as exc:
                    return {
                        "index": index,
                        "latency_ms": elapsed,
                        "receipt": result.receipt.to_dict(),
                        "trace": {
                            "session_id": invocation.session_id,
                            "sha256": (
                                result.receipt.trace_sha256
                                if _HEX_SHA256.fullmatch(result.receipt.trace_sha256 or "")
                                else "0" * 64
                            ),
                            "integrity_valid": False,
                        },
                        "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                        "rate_limited": bool(_RATE_LIMIT.search(str(exc))),
                    }
            except Exception as exc:
                elapsed = max(0, (monotonic_ns() - started) // 1_000_000)
                message = f"{type(exc).__name__}: {str(exc)[:500]}"
                return {
                    "index": index,
                    "latency_ms": elapsed,
                    "receipt": None,
                    "trace": None,
                    "error": message,
                    "rate_limited": bool(_RATE_LIMIT.search(message)),
                }

        with ThreadPoolExecutor(
            max_workers=concurrency, thread_name_prefix=f"capacity-{concurrency}"
        ) as pool:
            futures: list[Future[dict[str, Any]]] = [
                pool.submit(execute, index) for index in range(concurrency)
            ]
            outcomes = [future.result() for future in futures]
        outcomes.sort(key=lambda item: int(item["index"]))
        receipts = [item["receipt"] for item in outcomes if item["receipt"] is not None]
        traces = [item["trace"] for item in outcomes if item["trace"] is not None]
        errors = [
            f"{workloads[int(item['index'])]['workload_id']}: {item['error']}"
            for item in outcomes
            if item["error"] is not None
        ]
        receipt_sessions = [str(item.get("session_id")) for item in receipts]
        trace_sessions = [str(item.get("session_id")) for item in traces]
        independently_matched = (
            len(receipt_sessions) == concurrency
            and len(trace_sessions) == concurrency
            and len(set(receipt_sessions)) == concurrency
            and len(set(trace_sessions)) == concurrency
            and set(receipt_sessions) == set(trace_sessions) == set(session_ids)
            and all(item.get("integrity_valid") is True for item in traces)
        )
        if not independently_matched:
            errors.append("receipt/trace/session integrity failed independent matching")
        return {
            "concurrency": concurrency,
            "provider": "grok-cli",
            "requested_model": REQUESTED_MODEL,
            "resolved_model": REQUESTED_MODEL,
            "observed_backend_model": EXPECTED_BACKEND_MODEL,
            "config_sha256": sha256_bytes(canonical_json(pack["config"])),
            "workloads_sha256": sha256_bytes(canonical_json(pack["workloads"])),
            "errors": errors,
            "rate_limits": sum(bool(item["rate_limited"]) for item in outcomes),
            "trace_integrity": independently_matched,
            "latency_ms": [int(item["latency_ms"]) for item in outcomes],
            "receipts": receipts,
            "traces": traces,
        }

    return runner


__all__ = ["CapacityLiveError", "create_capacity_runner"]
