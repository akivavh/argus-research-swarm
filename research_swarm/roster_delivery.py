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

    lost_members: list[dict[str, Any]] = []
    merged = 0
    for member in members:
        branch_id = _branch_id_for(member, bindings)
        if branch_id in merged_ids:
            merged += 1
            continue
        role = str(member.get("member_id") or "").strip()
        focus = str(member.get("focus") or "").strip()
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
        "lost_members": lost_members,
    }


def roster_partial_notice(delivery: Mapping[str, Any] | None) -> str:
    """Banner for report.md / brief.md / get_research. Empty when complete."""

    if not isinstance(delivery, Mapping):
        return ""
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
