"""Canonical client-owned roster contract (roster.v1).

New runs bind topology and exact profile identities before any provider call.
Historical archives without a roster remain readable as LEGACY_DYNAMIC elsewhere;
this module only validates CLIENT_SELECTED rosters.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any, Mapping

from .models import PROFILE_QUALIFICATION_STATES, RouteValidationError, is_batch_mode

ROSTER_SCHEMA_VERSION = "roster.v1"
ROSTER_TOPOLOGIES = frozenset({"SINGLE", "BATCH", "BATCHES", "PANEL"})
ROSTER_CLIENT_KINDS = frozenset(
    {"CODEX", "CLAUDE", "CURSOR", "CLI", "OTHER"}
)
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_MEMBER_REQUIRED = frozenset(
    {
        "member_id",
        "profile_id",
        "profile_version",
        "profile_content_sha256",
        "qualification_state",
        "mission",
        "focus",
        "starter_queries",
    }
)
_ROSTER_REQUIRED = frozenset(
    {
        "schema_version",
        "roster_id",
        "selection_mode",
        "topology",
        "selecting_client",
        "members",
        "selection_reason",
        "candidate_experimental_acknowledgement",
        "roster_sha256",
    }
)
_ROSTER_OPTIONAL = frozenset(
    {
        "panel_ref",
        "panel_non_substitutability_reason",
        "candidate_acknowledgement_reason",
    }
)
_ROSTER_FIELDS = _ROSTER_REQUIRED | _ROSTER_OPTIONAL


def infer_roster_topology(
    members: list[Mapping[str, Any]],
    requested: str | None = None,
) -> str:
    """Choose SINGLE / BATCHES / PANEL from membership when the client omits topology.

    Poster name BATCHES wins for homogeneous siblings. BATCH remains valid input.
    """

    if requested is not None and str(requested).strip():
        topology = str(requested).strip().upper()
        if topology not in ROSTER_TOPOLOGIES:
            raise RouteValidationError(
                "roster topology is invalid; expected "
                + ", ".join(sorted(ROSTER_TOPOLOGIES))
            )
        return topology
    if len(members) == 1:
        return "SINGLE"
    profile_ids = {
        str(item.get("profile_id") or "")
        for item in members
        if isinstance(item, Mapping)
    }
    if len(profile_ids) == 1 and next(iter(profile_ids)):
        return "BATCHES"
    return "PANEL"


MODE_RESOLUTION_REASON = "roster topology governs CLIENT_SELECTED runs"
MODE_RESOLUTION_RELATIVE = "runtime/mode-resolution.v1.json"


def canonical_topology_name(value: str) -> str:
    text = str(value).upper()
    return "BATCHES" if text == "BATCH" else text


def explicit_mode_contradicts_topology(request_mode: str, roster_topology: str) -> bool:
    requested = str(request_mode or "AUTO").upper()
    if requested == "AUTO":
        return False
    return canonical_topology_name(requested) != canonical_topology_name(roster_topology)


def mode_resolution_for_roster(
    request_mode: str, roster_topology: str
) -> dict[str, str] | None:
    """AUTO with a roster means unspecified: topology governs. Do not rewrite mode."""

    requested = str(request_mode or "AUTO").upper()
    if requested != "AUTO":
        return None
    return {
        "requested": "AUTO",
        "effective": canonical_topology_name(roster_topology),
        "reason": MODE_RESOLUTION_REASON,
    }


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def roster_content_sha256(value: Mapping[str, Any]) -> str:
    """Hash a roster excluding its self-describing digest."""

    unsigned = dict(value)
    unsigned.pop("roster_sha256", None)
    return hashlib.sha256(_canonical_bytes(unsigned)).hexdigest()


def _require_nonempty_str(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RouteValidationError(f"{label} must be a non-empty string")
    return value


def _require_sha256(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise RouteValidationError(f"{label} must be a lowercase sha256 hex digest")
    return value


def validate_roster(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a CLIENT_SELECTED roster.v1 document."""

    if not isinstance(value, Mapping):
        raise RouteValidationError("roster must be an object")
    missing = _ROSTER_REQUIRED - set(value)
    unknown = set(value) - _ROSTER_FIELDS
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {sorted(missing)}")
        if unknown:
            details.append(f"unsupported {sorted(unknown)}")
        raise RouteValidationError("invalid roster: " + "; ".join(details))
    try:
        normalized = json.loads(_canonical_bytes(value))
    except (TypeError, ValueError) as exc:
        raise RouteValidationError(f"roster is not JSON-safe: {exc}") from exc

    if normalized["schema_version"] != ROSTER_SCHEMA_VERSION:
        raise RouteValidationError("roster schema_version must be roster.v1")
    if normalized["selection_mode"] != "CLIENT_SELECTED":
        raise RouteValidationError(
            "new rosters must use selection_mode=CLIENT_SELECTED; "
            "LEGACY_DYNAMIC is archive-only"
        )
    topology = normalized["topology"]
    if topology not in ROSTER_TOPOLOGIES:
        raise RouteValidationError(
            "roster topology is invalid; expected "
            + ", ".join(sorted(ROSTER_TOPOLOGIES))
        )
    _require_nonempty_str(normalized["roster_id"], label="roster_id")
    _require_nonempty_str(normalized["selection_reason"], label="selection_reason")

    client = normalized["selecting_client"]
    if not isinstance(client, dict):
        raise RouteValidationError("selecting_client must be an object")
    client_fields = set(client)
    if not {"client_kind", "client_name"} <= client_fields or not client_fields <= {
        "client_kind",
        "client_name",
        "client_session_id",
    }:
        raise RouteValidationError(
            "selecting_client has an invalid shape; "
            "required keys: client_kind, client_name; optional: client_session_id"
        )
    if client["client_kind"] not in ROSTER_CLIENT_KINDS:
        raise RouteValidationError(
            "selecting_client.client_kind is invalid; expected "
            + ", ".join(sorted(ROSTER_CLIENT_KINDS))
        )
    _require_nonempty_str(client["client_name"], label="selecting_client.client_name")
    if "client_session_id" in client and client["client_session_id"] is not None:
        _require_nonempty_str(
            client["client_session_id"], label="selecting_client.client_session_id"
        )

    panel_ref = normalized.get("panel_ref")
    if panel_ref is not None:
        if not isinstance(panel_ref, dict) or set(panel_ref) != {
            "panel_id",
            "version",
            "content_sha256",
        }:
            raise RouteValidationError("panel_ref has an invalid shape")
        _require_nonempty_str(panel_ref["panel_id"], label="panel_ref.panel_id")
        _require_nonempty_str(panel_ref["version"], label="panel_ref.version")
        _require_sha256(panel_ref["content_sha256"], label="panel_ref.content_sha256")

    members = normalized["members"]
    if not isinstance(members, list) or not members:
        raise RouteValidationError("roster.members must be a non-empty array")
    if topology == "SINGLE" and len(members) != 1:
        raise RouteValidationError("SINGLE roster requires exactly one member")
    if topology == "PANEL" and len(members) < 2:
        raise RouteValidationError("PANEL roster requires at least two members")
    if is_batch_mode(topology) and len(members) < 2:
        raise RouteValidationError(f"{topology} roster requires at least two members")

    seen_members: set[str] = set()
    profile_ids: set[str] = set()
    has_candidate = False
    for index, member in enumerate(members):
        label = f"members[{index}]"
        if not isinstance(member, dict) or set(member) != _MEMBER_REQUIRED:
            raise RouteValidationError(
                f"{label} has an invalid shape; required keys: "
                + ", ".join(sorted(_MEMBER_REQUIRED))
            )
        member_id = _require_nonempty_str(member["member_id"], label=f"{label}.member_id")
        if member_id in seen_members:
            raise RouteValidationError(f"duplicate roster member_id: {member_id}")
        seen_members.add(member_id)
        profile_id = _require_nonempty_str(member["profile_id"], label=f"{label}.profile_id")
        profile_ids.add(profile_id)
        _require_nonempty_str(member["profile_version"], label=f"{label}.profile_version")
        _require_sha256(
            member["profile_content_sha256"], label=f"{label}.profile_content_sha256"
        )
        state = member["qualification_state"]
        if state not in PROFILE_QUALIFICATION_STATES:
            raise RouteValidationError(
                f"{label}.qualification_state is invalid; expected "
                + ", ".join(sorted(PROFILE_QUALIFICATION_STATES))
            )
        if state == "RETIRED":
            raise RouteValidationError(f"{label} references a RETIRED profile")
        if state == "CANDIDATE":
            has_candidate = True
        _require_nonempty_str(member["mission"], label=f"{label}.mission")
        _require_nonempty_str(member["focus"], label=f"{label}.focus")
        queries = member["starter_queries"]
        if not isinstance(queries, list) or any(
            not isinstance(item, str) or not item.strip() for item in queries
        ):
            raise RouteValidationError(f"{label}.starter_queries must be strings")

    if is_batch_mode(topology) and len(profile_ids) != 1:
        raise RouteValidationError(
            f"{topology} roster requires a single shared profile_id across members"
        )
    if topology == "PANEL" and len(profile_ids) < 2:
        raise RouteValidationError(
            "PANEL roster requires heterogeneous profile_ids (at least two distinct)"
        )

    non_sub = normalized.get("panel_non_substitutability_reason")
    if topology == "PANEL":
        if not isinstance(non_sub, str) or not non_sub.strip():
            raise RouteValidationError(
                "PANEL roster requires panel_non_substitutability_reason"
            )
    elif non_sub is not None:
        raise RouteValidationError(
            "panel_non_substitutability_reason is only valid for PANEL topology"
        )

    ack = normalized["candidate_experimental_acknowledgement"]
    if not isinstance(ack, bool):
        raise RouteValidationError(
            "candidate_experimental_acknowledgement must be a boolean"
        )
    ack_reason = normalized.get("candidate_acknowledgement_reason")
    if has_candidate:
        if ack is not True:
            raise RouteValidationError(
                "rosters that include CANDIDATE profiles require "
                "candidate_experimental_acknowledgement=true"
            )
        if not isinstance(ack_reason, str) or not ack_reason.strip():
            raise RouteValidationError(
                "candidate_acknowledgement_reason is required when candidates are present"
            )
    elif ack is True:
        raise RouteValidationError(
            "candidate_experimental_acknowledgement=true requires at least one CANDIDATE member"
        )
    elif ack_reason not in (None, ""):
        raise RouteValidationError(
            "candidate_acknowledgement_reason is only valid with candidate acknowledgement"
        )

    digest = roster_content_sha256(normalized)
    if normalized["roster_sha256"] != digest:
        raise RouteValidationError("roster_sha256 does not match canonical roster content")
    return normalized


def build_roster(
    *,
    roster_id: str,
    topology: str,
    selecting_client: Mapping[str, Any],
    members: list[Mapping[str, Any]],
    selection_reason: str,
    panel_ref: Mapping[str, Any] | None = None,
    panel_non_substitutability_reason: str | None = None,
    candidate_experimental_acknowledgement: bool = False,
    candidate_acknowledgement_reason: str | None = None,
) -> dict[str, Any]:
    """Assemble a roster and seal its content hash."""

    payload: dict[str, Any] = {
        "schema_version": ROSTER_SCHEMA_VERSION,
        "roster_id": roster_id,
        "selection_mode": "CLIENT_SELECTED",
        "topology": topology,
        "selecting_client": deepcopy(dict(selecting_client)),
        "members": [deepcopy(dict(item)) for item in members],
        "selection_reason": selection_reason,
        "candidate_experimental_acknowledgement": candidate_experimental_acknowledgement,
        "roster_sha256": "",
    }
    if panel_ref is not None:
        payload["panel_ref"] = deepcopy(dict(panel_ref))
    if panel_non_substitutability_reason is not None:
        payload["panel_non_substitutability_reason"] = panel_non_substitutability_reason
    if candidate_acknowledgement_reason is not None:
        payload["candidate_acknowledgement_reason"] = candidate_acknowledgement_reason
    payload["roster_sha256"] = roster_content_sha256(payload)
    return validate_roster(payload)
