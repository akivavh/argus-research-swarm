"""First-class roster delivery on sealed receipts (issue #169).

Counts MERGED member branches against the sealed roster. Completed attempts
are not the delivery criterion: a lens can finish three FAILED attempts and
still be absent from the panel.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ROSTER_DELIVERY_SCHEMA = "roster-delivery.v1"
_ROSTER_ROOT_BRANCH_ID = "branch:roster-root"


def _rows(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [row for row in value if isinstance(row, Mapping)]


def _declared_members(
    result: Mapping[str, Any],
    sealed_roster: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    from .roster import public_roster_members

    rows = public_roster_members(sealed_roster)
    if rows:
        return rows
    raw = result.get("roster_members")
    if isinstance(raw, list):
        return [dict(item) for item in raw if isinstance(item, Mapping)]
    bindings = result.get("roster_bindings")
    if not isinstance(bindings, Mapping):
        return []
    members: list[dict[str, Any]] = []
    for branch_id, binding in bindings.items():
        if str(branch_id) == _ROSTER_ROOT_BRANCH_ID or not isinstance(binding, Mapping):
            continue
        members.append(dict(binding))
    return members


def _branch_id_for(
    member: Mapping[str, Any],
    bindings: Mapping[str, Any],
) -> str:
    member_id = str(member.get("member_id") or "").strip()
    profile_id = str(member.get("profile_id") or "").strip()
    # Proposal branches inherit the member's binding, and the sealed JSON sorts
    # "branch:proposal:..." before "branch:roster:...". The member's own branch wins.
    if member_id and isinstance(bindings.get(f"branch:roster:{member_id}"), Mapping):
        return f"branch:roster:{member_id}"
    profile_match: str | None = None
    profile_ambiguous = False
    for branch_id, binding in bindings.items():
        if not isinstance(binding, Mapping):
            continue
        if member_id and str(binding.get("member_id") or "") == member_id:
            return str(branch_id)
        if profile_id and str(binding.get("profile_id") or "") == profile_id:
            # Homogeneous BATCHES shares one profile_id. Do not stop on the
            # first sibling; a unique profile is only a fallback.
            if profile_match is None:
                profile_match = str(branch_id)
            else:
                profile_ambiguous = True
    if profile_match is not None and not profile_ambiguous:
        return profile_match
    if member_id:
        return f"branch:roster:{member_id}"
    return profile_match or ""


def derive_roster_delivery(
    result: Mapping[str, Any] | None,
    *,
    sealed_roster: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare sealed roster members to MERGED branches."""

    payload = result if isinstance(result, Mapping) else {}
    members = _declared_members(payload, sealed_roster)
    bindings = (
        payload.get("roster_bindings")
        if isinstance(payload.get("roster_bindings"), Mapping)
        else {}
    )
    merged_ids = {
        str(row.get("branch_id") or "")
        for row in _rows(payload.get("branches"))
        if str(row.get("status") or "") == "MERGED"
        and str(row.get("branch_id") or "") not in {"", _ROSTER_ROOT_BRANCH_ID}
    }
    failed_code = {
        str(row.get("branch_id") or ""): str(row.get("code") or "")
        for row in _rows(payload.get("failed_branches"))
        if row.get("branch_id") and row.get("code")
    }
    attempts_by_branch: dict[str, int] = {}
    last_attempt_code: dict[str, str] = {}
    for row in _rows(payload.get("attempts")):
        branch_id = str(row.get("branch_id") or "")
        if not branch_id:
            continue
        attempts_by_branch[branch_id] = attempts_by_branch.get(branch_id, 0) + 1
        outcome = row.get("outcome") if isinstance(row.get("outcome"), Mapping) else {}
        code = str(outcome.get("code") or "")
        if code:
            last_attempt_code[branch_id] = code

    tools_called: dict[str, set[str]] = {}
    for row in _rows(payload.get("attempts")):
        names = {
            str(item.get("tool_name") or item.get("tool") or "")
            for item in _rows(row.get("tool_receipts"))
        }
        tools_called.setdefault(str(row.get("branch_id") or ""), set()).update(names)
    telemetry = payload.get("telemetry") if isinstance(payload.get("telemetry"), Mapping) else {}
    required_by_branch = telemetry.get("required_tools_by_branch")
    if not isinstance(required_by_branch, Mapping):
        required_by_branch = {}

    lost_members: list[dict[str, Any]] = []
    required_tool_misses: list[dict[str, Any]] = []
    merged = 0
    for member in members:
        branch_id = _branch_id_for(member, bindings)
        role = str(member.get("member_id") or "").strip()
        focus = str(member.get("focus") or "").strip()
        if branch_id in merged_ids:
            merged += 1
            # Issue #270: a merged lens that never called a required tool is
            # delivered but not complete.
            required = required_by_branch.get(branch_id) or []
            called = tools_called.get(branch_id, set())
            missing = [str(name) for name in required if str(name) not in called]
            if missing:
                required_tool_misses.append(
                    {
                        "branch_id": branch_id,
                        "role": role or focus or str(member.get("profile_id") or "member"),
                        "code": "REQUIRED_TOOL_NOT_USED",
                        "missing_tools": missing,
                        "attempts": int(attempts_by_branch.get(branch_id, 0)),
                    }
                )
            continue
        code = (
            failed_code.get(branch_id)
            or last_attempt_code.get(branch_id)
            or "NOT_MERGED"
        )
        lost_members.append(
            {
                "profile_id": str(member.get("profile_id") or ""),
                "branch_id": branch_id,
                "role": role or focus or str(member.get("profile_id") or "member"),
                "focus": focus,
                "code": code,
                "attempts": int(attempts_by_branch.get(branch_id, 0)),
            }
        )
    return {
        "schema_version": ROSTER_DELIVERY_SCHEMA,
        "declared": len(members),
        "merged": merged,
        "complete": merged - len(required_tool_misses),
        "lost_members": lost_members,
        "required_tool_misses": required_tool_misses,
    }


def roster_partial_notice(delivery: Mapping[str, Any] | None) -> str:
    """Banner for report.md / brief.md / get_research. Empty when complete."""

    if not isinstance(delivery, Mapping):
        return ""
    return _lost_notice(delivery)


def required_tool_notice(delivery: Mapping[str, Any] | None) -> str:
    """Banner for merged lenses that never called a required tool (issue #270)."""

    if not isinstance(delivery, Mapping):
        return ""
    misses = _rows(delivery.get("required_tool_misses"))
    if not misses:
        return ""
    parts = [
        f"{row.get('role') or row.get('branch_id')} ({', '.join(row.get('missing_tools') or [])})"
        for row in misses
    ]
    return (
        f"REQUIRED_TOOL_NOT_USED: {len(misses)} merged lenses never called a required tool: "
        + ", ".join(parts)
    )


def _lost_notice(delivery: Mapping[str, Any]) -> str:
    lost = delivery.get("lost_members")
    if not isinstance(lost, list) or not lost:
        return ""
    parts: list[str] = []
    for row in lost:
        if not isinstance(row, Mapping):
            continue
        role = str(row.get("role") or row.get("focus") or row.get("profile_id") or "member")
        code = str(row.get("code") or "NOT_MERGED")
        attempts = int(row.get("attempts") or 0)
        parts.append(f"{role} ({code} after {attempts} attempts)")
    if not parts:
        return ""
    declared = int(delivery.get("declared") or 0)
    merged = int(delivery.get("merged") or 0)
    return (
        f"ROSTER PARTIALLY DELIVERED: {merged} of {declared} members merged; "
        f"missing: {', '.join(parts)}"
    )
