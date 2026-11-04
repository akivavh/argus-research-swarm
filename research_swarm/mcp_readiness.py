"""Opt-in MCP receipts from the pinned native runtime, never model prose.

Archive paths, native row roles, current-turn coordinates and a paired runtime
event are all part of the proof. Missing evidence is unknown, not permission
for another provider call. This module never extracts archive members.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import uuid
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

MCP_PREPROMPT_CODES = frozenset({"MCP_READY_TIMEOUT", "MCP_READY_UNAVAILABLE", "MCP_READY_UNVERIFIED"})
MCP_INFRA_RETRY_CODES = frozenset({"MCP_READY_TIMEOUT", "MCP_CONNECTING_DURING_ATTEMPT"})
MCP_FAILURE_CODES = MCP_PREPROMPT_CODES | {"MCP_CONNECTING_DURING_ATTEMPT", "MCP_HISTORY_UNVERIFIED"}
MCP_HELP_MARKERS = ("--require-mcp-ready", "--mcp-ready-timeout-secs <SECONDS>")

# Only fixed parser guard names may leave this module as diagnostic text.
# Library exception messages can contain native payloads or filesystem paths.
_MCP_AUDIT_GUARD_FAILURES = frozenset({
    "timestamp_type", "timestamp_zone", "duplicate_json_key",
    "truncated_native_stream", "native_row_type", "compressed_limit",
    "unsafe_or_duplicate_member", "uncompressed_limit", "native_member_type",
    "native_member_missing", "export_identity", "export_before_snapshot",
    "current_turn_ambiguous", "turn_identity", "incomplete_current_turn",
    "native_clock_order", "native_session_conflict",
    "native_prompt_identity_missing_or_mismatched",
    "current_prompt_missing_or_ambiguous", "history_rebuilt_or_compacted",
    "incomplete_native_history", "native_pair_missing_or_ambiguous",
    "native_pair_mismatch",
})


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _timestamp(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("timestamp_type")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp.utcoffset() != timezone.utc.utcoffset(stamp):
        raise ValueError("timestamp_zone")
    return stamp


def validate_mcp_readiness(
    values: Sequence[Any], *, session_id: str, expected_servers: Sequence[str],
    require_error: bool = False, timeout_ms: int = 120000,
) -> dict[str, Any] | None:
    """Accept exactly one native terminal envelope, without descending into it."""
    terminals = [value for value in values if isinstance(value, dict) and (
        value.get("type") == "error" or "stopReason" in value
    )]
    if len(terminals) != 1:
        return None
    terminal = terminals[0]
    report = terminal.get("mcpReadiness")
    if not isinstance(report, dict):
        return None
    code = report.get("code")
    if not isinstance(code, str):
        return None
    is_error = terminal.get("type") == "error"
    if require_error != is_error or (is_error and (
        code not in MCP_PREPROMPT_CODES or terminal.get("message") != code
    )) or (not is_error and (
        code != "MCP_READY" or terminal.get("sessionId") != session_id
    )):
        return None
    if (report.get("schemaVersion") != "mcp-readiness.v1"
        or report.get("sessionId") != session_id
        or report.get("phase") != "before_prompt"
        or report.get("promptSubmitted") is not False
        or not _integer(report.get("waitMs"))
        or type(report.get("timeoutMs")) is not int
        or report["timeoutMs"] != timeout_ms
        or type(report.get("sessionMcpResolved")) is not bool):
        return None
    try:
        _timestamp(report.get("checkedAt"))
        if not is_error:
            uuid.UUID(report["promptId"])
        elif report.get("promptId") is not None:
            return None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    required = report.get("requiredServers")
    servers = report.get("servers")
    if (not isinstance(required, list) or not all(isinstance(v, str) for v in required)
        or len(set(required)) != len(required) or set(required) != set(expected_servers)
        or not isinstance(servers, list)):
        return None
    observed: dict[str, str] = {}
    for row in servers:
        if (not isinstance(row, dict) or not isinstance(row.get("name"), str)
            or not row["name"] or row["name"] in observed
            or not isinstance(row.get("status"), str)
            or row.get("status") not in {"connected", "pending", "failed", "needs-auth", "disabled"}):
            return None
        observed[row["name"]] = row["status"]
        # The native catalog also contains disabled, unclaimed discovery rows.
        if row["name"] not in required and row["status"] != "disabled":
            return None
    if not is_error and (report["sessionMcpResolved"] is not True
        or report["waitMs"] >= timeout_ms
        or any(observed.get(name) != "connected" for name in required)):
        return None
    if code == "MCP_READY_TIMEOUT" and report["waitMs"] < timeout_ms:
        return None
    return deepcopy(report)


def _json(raw: bytes) -> Any:
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate_json_key")
            value[key] = item
        return value
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def _jsonl(raw: bytes) -> list[dict[str, Any]]:
    if not raw.endswith(b"\n"):
        raise ValueError("truncated_native_stream")
    rows = [_json(line) for line in raw.splitlines()]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("native_row_type")
    return rows


def _user_text(row: Mapping[str, Any]) -> str | None:
    parts = row.get("content")
    if not isinstance(parts, list) or not all(
        isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        for part in parts
    ):
        return None
    return "\n".join(part["text"] for part in parts)


def _canonical_reminder(servers: Sequence[str]) -> str:
    text = "MCP servers currently connecting (tools will become available shortly):\n"
    text += "".join(f"- {name}\n" for name in servers)
    text += (
        "\nDo not attempt to use tools from these servers yet. "
        "If the user's request likely requires one of these servers, "
        "mention that the server is still connecting and proceed with "
        "what you can do in the meantime."
    )
    return f"<system-reminder>\n{text.replace('</system-reminder>', '<\\/system-reminder>')}\n</system-reminder>"


def read_native_export_members(
    raw: bytes, names: Mapping[str, str], envelope: Any,
    member_report: dict[str, Any] | None = None,
) -> dict[str, bytes]:
    """Read bounded exact members without extracting or accepting payload aliases."""
    if len(raw) > envelope.max_trace_compressed_bytes:
        raise ValueError("compressed_limit")
    retained = {}
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as archive:
        seen: set[str] = set()
        total = 0
        for count, member in enumerate(archive, 1):
            path = PurePosixPath(member.name)
            if (count > envelope.max_trace_members or member.name in seen
                or path.is_absolute() or ".." in path.parts or "\\" in member.name
                or any(":" in part for part in path.parts)
                or path.as_posix() != member.name.rstrip("/")
                or member.issym() or member.islnk()):
                raise ValueError("unsafe_or_duplicate_member")
            seen.add(member.name)
            total += member.size
            if (member.size > envelope.max_trace_member_bytes
                or total > envelope.max_trace_uncompressed_bytes):
                raise ValueError("uncompressed_limit")
            for key, name in names.items():
                if member.name == name:
                    if not member.isfile():
                        raise ValueError("native_member_type")
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError("native_member_missing")
                    retained[key] = stream.read(envelope.max_trace_member_bytes + 1)
                    if member_report is not None:
                        member_report[key] = {"name": name, "sha256": _sha(retained[key])}
    if set(retained) != set(names):
        raise ValueError("native_member_missing")
    return retained


def read_native_mcp_audit(
    raw: bytes, *, session_id: str, readiness: Mapping[str, Any], prompt: str,
    expected_servers: Sequence[str], envelope: Any,
) -> dict[str, Any]:
    """Return clear/connecting only for a complete, bound native turn span."""
    report: dict[str, Any] = {
        "schema_version": "mcp-history-audit.v1", "state": "unverified",
        "session_id": session_id, "prompt_id": readiness.get("promptId"),
        "trace_sha256": _sha(raw), "members": {},
    }
    try:
        names = {"metadata": f"{session_id}/export_metadata.json",
                 "history": f"{session_id}/chat_history.jsonl",
                 "events": f"{session_id}/events.jsonl"}
        retained = read_native_export_members(raw, names, envelope, report["members"])
        metadata = _json(retained["metadata"])
        if not isinstance(metadata, dict) or metadata.get("session_id") != session_id:
            raise ValueError("export_identity")
        checked = _timestamp(readiness.get("checkedAt"))
        # Native EventWriter truncates to milliseconds; use the same precision.
        checked = checked.replace(microsecond=(checked.microsecond // 1000) * 1000)
        exported = _timestamp(metadata.get("exported_at"))
        if exported < checked:
            raise ValueError("export_before_snapshot")
        history, events = _jsonl(retained["history"]), _jsonl(retained["events"])
        starts = [i for i, row in enumerate(events) if row.get("type") == "turn_started"
                  and checked <= _timestamp(row.get("ts")) <= exported]
        if len(starts) != 1:
            raise ValueError("current_turn_ambiguous")
        start = starts[0]
        turn = events[start]
        index = turn.get("turn_number")
        if turn.get("session_id") != session_id or not _integer(index):
            raise ValueError("turn_identity")
        report["prompt_index"] = index
        following = events[start + 1:]
        ends = [i for i, row in enumerate(following) if row.get("type") == "turn_ended"]
        if len(ends) != 1 or any(row.get("type") == "turn_started" for row in following):
            raise ValueError("incomplete_current_turn")
        span = following[:ends[0] + 1]
        previous = checked
        for row in [turn, *span]:
            stamp = _timestamp(row.get("ts"))
            if not previous <= stamp <= exported:
                raise ValueError("native_clock_order")
            previous = stamp
            if row.get("session_id", session_id) != session_id:
                raise ValueError("native_session_conflict")
        identities = [row for row in span if row.get("type") == "prompt_identity_bound"]
        if (len(identities) != 1 or identities[0].get("session_id") != session_id
            or not isinstance(readiness.get("promptId"), str)
            or identities[0].get("prompt_id") != readiness["promptId"]
            or type(identities[0].get("prompt_index")) is not int
            or identities[0]["prompt_index"] != index):
            raise ValueError("native_prompt_identity_missing_or_mismatched")
        prompts = [i for i, row in enumerate(history) if row.get("type") == "user"
                   and row.get("synthetic_reason", "human") == "human"
                   and type(row.get("prompt_index")) is int and row["prompt_index"] == index
                   and _user_text(row) == prompt.strip()]
        if len(prompts) != 1:
            raise ValueError("current_prompt_missing_or_ambiguous")
        first = prompts[0]
        if first < turn.get("conversation_message_count", len(history)):
            raise ValueError("history_rebuilt_or_compacted")
        last = next((i for i in range(first + 1, len(history)) if history[i].get("type") == "user"
                     and history[i].get("synthetic_reason", "human") == "human"
                     and _integer(history[i].get("prompt_index"))), len(history))
        rows = [(i, history[i]) for i in range(first + 1, last)]
        if not any(row.get("type") == "assistant" for _, row in rows):
            raise ValueError("incomplete_native_history")
        proofs = [(start + 1 + i, row) for i, row in enumerate(span)
                  if row.get("type") == "mcp_connecting_reminder_injected"]
        pending = [(i, row, _user_text(row)) for i, row in rows
                   if row.get("type") == "user" and row.get("synthetic_reason") == "system_reminder"
                   and "MCP servers currently connecting" in (_user_text(row) or "")]
        if not proofs and not pending:
            report.update(state="clear", history_lines=[], event_lines=[])
            return report
        if len(proofs) != 1 or len(pending) != 1:
            raise ValueError("native_pair_missing_or_ambiguous")
        event_line, proof = proofs[0]
        history_line, _, text = pending[0]
        servers = proof.get("servers")
        if (proof.get("session_id") != session_id or proof.get("prompt_id") != readiness.get("promptId")
            or type(proof.get("prompt_index")) is not int or proof["prompt_index"] != index
            or not isinstance(servers, list) or not servers
            or not all(isinstance(name, str) for name in servers)
            or len(set(servers)) != len(servers) or not set(servers) <= set(expected_servers)
            or text != _canonical_reminder(servers)
            or proof.get("reminder_sha256") != _sha(text.encode("utf-8"))):
            raise ValueError("native_pair_mismatch")
        report.update(state="connecting", history_lines=[history_line + 1], event_lines=[event_line + 1])
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, tarfile.TarError, OSError) as exc:
        report["reason"] = "native_mcp_history_unverified"
        guard_failure = str(exc)
        report["diagnostic"] = {
            "exception_type": type(exc).__name__,
            "guard_failure": (guard_failure if guard_failure in _MCP_AUDIT_GUARD_FAILURES
                              else "unclassified_parse_failure"),
        }
    return report
