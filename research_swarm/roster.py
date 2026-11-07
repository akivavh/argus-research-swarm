"""Canonical client-owned roster contract (roster.v2 writers; roster.v1 readers).

New runs bind topology, exact profile identities, lens origin and per-run
sharpening before any provider call. Historical archives without a roster remain
readable as LEGACY_DYNAMIC elsewhere; this module validates CLIENT_SELECTED
rosters. Sealed roster.v1 documents stay valid; writers emit roster.v2.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any, Mapping

from .models import HISTORICAL_QUALIFICATION_STATES, RouteValidationError, is_batch_mode

ROSTER_SCHEMA_V1 = "roster.v1"
ROSTER_SCHEMA_V2 = "roster.v2"
ROSTER_SCHEMA_VERSION = ROSTER_SCHEMA_V2
ROSTER_TOPOLOGIES = frozenset({"SINGLE", "BATCH", "BATCHES", "PANEL", "TEAM"})
ROSTER_CLIENT_KINDS = frozenset(
    {"CODEX", "CLAUDE", "CURSOR", "CLI", "OTHER"}
)
LENS_ORIGINS = frozenset({"authored_for_run", "registry", "catalog"})
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_REGISTRY_ORIGINS = frozenset(
    {
        "clean-room Research Swarm specialist method",
        "clean-room local profile",
        "controlled live-stage fixture",
    }
)
_MEMBER_REQUIRED_V1 = frozenset(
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
_MEMBER_REQUIRED_V2 = frozenset(
    {
        "member_id",
        "profile_id",
        "profile_version",
        "profile_content_sha256",
        "mission",
        "focus",
        "starter_queries",
        "lens_origin",
        "sharpened",
    }
)
# Client input to resolve_roster(members=...); origin/sharpened are server-derived.
ROSTER_MEMBER_CLIENT_FIELDS = frozenset(
    {
        "member_id",
        "profile_id",
        "profile_version",
        "profile_content_sha256",
        "mission",
        "focus",
        "starter_queries",
    }
)
_MEMBER_OPTIONAL_V2 = frozenset({"usage_at_selection"})
_MEMBER_REQUIRED = _MEMBER_REQUIRED_V2
_USAGE_AT_SELECTION_REQUIRED = frozenset({"participations", "claims_kept_by_synthesis"})
_USAGE_AT_SELECTION_OPTIONAL = frozenset({"notice", "last_used_at"})
_ROSTER_REQUIRED_V1 = frozenset(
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
_ROSTER_OPTIONAL_V1 = frozenset(
    {
        "panel_ref",
        "panel_non_substitutability_reason",
        "candidate_acknowledgement_reason",
    }
)
_ROSTER_REQUIRED_V2 = frozenset(
    {
        "schema_version",
        "roster_id",
        "selection_mode",
        "topology",
        "selecting_client",
        "members",
        "selection_reason",
        "roster_sha256",
    }
)
_ROSTER_OPTIONAL_V2 = frozenset(
    {
        "panel_ref",
        "panel_non_substitutability_reason",
    }
)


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


def public_roster_members(roster: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Project sealed roster members for the receipt and get_research."""

    if not isinstance(roster, Mapping):
        return []
    members = roster.get("members")
    if not isinstance(members, list):
        return []
    rows: list[dict[str, Any]] = []
    for item in members:
        if not isinstance(item, Mapping):
            continue
        row: dict[str, Any] = {
            "member_id": item.get("member_id"),
            "profile_id": item.get("profile_id"),
            "profile_version": item.get("profile_version"),
            "profile_content_sha256": item.get("profile_content_sha256"),
            "mission": item.get("mission"),
            "focus": item.get("focus"),
            "starter_queries": item.get("starter_queries"),
        }
        for key in ("lens_origin", "sharpened", "qualification_state", "usage_at_selection"):
            if key in item:
                row[key] = item[key]
        rows.append(row)
    return rows


def roster_content_sha256(value: Mapping[str, Any]) -> str:
    """Hash a roster excluding its self-describing digest."""

    unsigned = dict(value)
    unsigned.pop("roster_sha256", None)
    return hashlib.sha256(_canonical_bytes(unsigned)).hexdigest()


def derive_lens_origin(
    provenance: Mapping[str, Any] | None,
    *,
    catalog_source: str | None = None,
) -> str:
    """Map a profile's provenance (and catalog lookup source) to lens_origin."""

    if catalog_source == "agency_agents_catalog":
        return "catalog"
    provenance = provenance or {}
    if any(
        provenance.get(name) not in (None, "")
        for name in ("upstream_commit", "upstream_path", "upstream_sha256")
    ):
        return "catalog"
    origin = str(provenance.get("origin") or "").strip()
    if origin in _REGISTRY_ORIGINS:
        return "registry"
    return "authored_for_run"


def factory_focus_text(
    profile: Mapping[str, Any],
    panel_member: Mapping[str, Any] | None = None,
) -> str:
    """Factory focus: panel default_focus when resolving a panel, else profile mission."""

    if panel_member is not None:
        return str(panel_member.get("default_focus") or "").strip()
    return str(profile.get("mission") or "").strip()


def seal_roster_member(
    *,
    member_id: str,
    profile: Mapping[str, Any],
    focus: str,
    mission: str,
    starter_queries: list[str],
    catalog_source: str | None = None,
    panel_member: Mapping[str, Any] | None = None,
    usage_at_selection: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a roster.v2 member; lens_origin and sharpened are derived, not client-set."""

    factory = factory_focus_text(profile, panel_member)
    row = {
        "member_id": member_id,
        "profile_id": profile["profile_id"],
        "profile_version": profile["version"],
        "profile_content_sha256": profile["content_sha256"],
        "mission": mission,
        "focus": focus,
        "starter_queries": list(starter_queries),
        "lens_origin": derive_lens_origin(
            profile.get("provenance") if isinstance(profile.get("provenance"), Mapping) else None,
            catalog_source=catalog_source,
        ),
        "sharpened": str(focus).strip() != factory,
    }
    if usage_at_selection is not None:
        row["usage_at_selection"] = dict(usage_at_selection)
    return row


def _require_nonempty_str(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RouteValidationError(f"{label} must be a non-empty string")
    return value


def _require_sha256(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise RouteValidationError(f"{label} must be a lowercase sha256 hex digest")
    return value


def _validate_shared_envelope(normalized: dict[str, Any]) -> None:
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
    if topology in {"PANEL", "TEAM"} and len(members) < 2:
        raise RouteValidationError(f"{topology} roster requires at least two members")
    if is_batch_mode(topology) and len(members) < 2:
        raise RouteValidationError(f"{topology} roster requires at least two members")


def _validate_member_identity(
    member: dict[str, Any],
    *,
    label: str,
    seen_members: set[str],
    profile_ids: set[str],
) -> str:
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
    _require_nonempty_str(member["mission"], label=f"{label}.mission")
    _require_nonempty_str(member["focus"], label=f"{label}.focus")
    queries = member["starter_queries"]
    if not isinstance(queries, list) or any(
        not isinstance(item, str) or not item.strip() for item in queries
    ):
        raise RouteValidationError(f"{label}.starter_queries must be strings")
    return profile_id


def _validate_usage_at_selection(value: Any, *, label: str) -> None:
    if not isinstance(value, dict):
        raise RouteValidationError(f"{label}.usage_at_selection must be an object")
    keys = set(value)
    allowed = _USAGE_AT_SELECTION_REQUIRED | _USAGE_AT_SELECTION_OPTIONAL
    if not _USAGE_AT_SELECTION_REQUIRED <= keys or not keys <= allowed:
        raise RouteValidationError(
            f"{label}.usage_at_selection has an invalid shape; required keys: "
            + ", ".join(sorted(_USAGE_AT_SELECTION_REQUIRED))
        )
    for field in ("participations", "claims_kept_by_synthesis"):
        number = value[field]
        if type(number) is not int or number < 0:
            raise RouteValidationError(f"{label}.usage_at_selection.{field} must be a count")
    if "notice" in value:
        notice = value["notice"]
        if not isinstance(notice, str) or not notice.strip():
            raise RouteValidationError(f"{label}.usage_at_selection.notice must be a string")
    if "last_used_at" in value:
        stamp = value["last_used_at"]
        if stamp is not None and (not isinstance(stamp, str) or not stamp.strip()):
            raise RouteValidationError(
                f"{label}.usage_at_selection.last_used_at must be a timestamp or null"
            )


def _validate_topology_constraints(
    topology: str, profile_ids: set[str], normalized: dict[str, Any]
) -> None:
    if is_batch_mode(topology) and len(profile_ids) != 1:
        raise RouteValidationError(
            f"{topology} roster requires a single shared profile_id across members"
        )
    if topology in {"PANEL", "TEAM"} and len(profile_ids) < 2:
        raise RouteValidationError(
            f"{topology} roster requires heterogeneous profile_ids (at least two distinct)"
        )

    non_sub = normalized.get("panel_non_substitutability_reason")
    if topology in {"PANEL", "TEAM"}:
        if not isinstance(non_sub, str) or not non_sub.strip():
            raise RouteValidationError(
                f"{topology} roster requires panel_non_substitutability_reason"
            )
    elif non_sub is not None:
        raise RouteValidationError(
            "panel_non_substitutability_reason is only valid for PANEL or TEAM topology"
        )


def _validate_roster_v1(normalized: dict[str, Any]) -> dict[str, Any]:
    missing = _ROSTER_REQUIRED_V1 - set(normalized)
    unknown = set(normalized) - (_ROSTER_REQUIRED_V1 | _ROSTER_OPTIONAL_V1)
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {sorted(missing)}")
        if unknown:
            details.append(f"unsupported {sorted(unknown)}")
        raise RouteValidationError("invalid roster: " + "; ".join(details))
    _validate_shared_envelope(normalized)
    topology = normalized["topology"]
    seen_members: set[str] = set()
    profile_ids: set[str] = set()
    has_candidate = False
    for index, member in enumerate(normalized["members"]):
        label = f"members[{index}]"
        if not isinstance(member, dict) or set(member) != _MEMBER_REQUIRED_V1:
            raise RouteValidationError(
                f"{label} has an invalid shape; required keys: "
                + ", ".join(sorted(_MEMBER_REQUIRED_V1))
            )
        _validate_member_identity(
            member, label=label, seen_members=seen_members, profile_ids=profile_ids
        )
        state = member["qualification_state"]
        if state not in HISTORICAL_QUALIFICATION_STATES:
            raise RouteValidationError(
                f"{label}.qualification_state is invalid; expected "
                + ", ".join(sorted(HISTORICAL_QUALIFICATION_STATES))
            )
        if state == "RETIRED":
            raise RouteValidationError(f"{label} references a RETIRED profile")
        if state == "CANDIDATE":
            has_candidate = True
    _validate_topology_constraints(topology, profile_ids, normalized)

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


def _validate_roster_v2(normalized: dict[str, Any]) -> dict[str, Any]:
    missing = _ROSTER_REQUIRED_V2 - set(normalized)
    unknown = set(normalized) - (_ROSTER_REQUIRED_V2 | _ROSTER_OPTIONAL_V2)
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {sorted(missing)}")
        if unknown:
            details.append(f"unsupported {sorted(unknown)}")
        raise RouteValidationError("invalid roster: " + "; ".join(details))
    _validate_shared_envelope(normalized)
    topology = normalized["topology"]
    seen_members: set[str] = set()
    profile_ids: set[str] = set()
    for index, member in enumerate(normalized["members"]):
        label = f"members[{index}]"
        if not isinstance(member, dict):
            raise RouteValidationError(
                f"{label} has an invalid shape; required keys: "
                + ", ".join(sorted(_MEMBER_REQUIRED_V2))
            )
        keys = set(member)
        allowed = _MEMBER_REQUIRED_V2 | _MEMBER_OPTIONAL_V2
        if not _MEMBER_REQUIRED_V2 <= keys or not keys <= allowed:
            raise RouteValidationError(
                f"{label} has an invalid shape; required keys: "
                + ", ".join(sorted(_MEMBER_REQUIRED_V2))
            )
        _validate_member_identity(
            member, label=label, seen_members=seen_members, profile_ids=profile_ids
        )
        origin = member["lens_origin"]
        if origin not in LENS_ORIGINS:
            raise RouteValidationError(
                f"{label}.lens_origin is invalid; expected "
                + ", ".join(sorted(LENS_ORIGINS))
            )
        if not isinstance(member["sharpened"], bool):
            raise RouteValidationError(f"{label}.sharpened must be a boolean")
        if "usage_at_selection" in member:
            _validate_usage_at_selection(
                member["usage_at_selection"], label=label
            )
    _validate_topology_constraints(topology, profile_ids, normalized)

    digest = roster_content_sha256(normalized)
    if normalized["roster_sha256"] != digest:
        raise RouteValidationError("roster_sha256 does not match canonical roster content")
    return normalized


def validate_roster(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize a CLIENT_SELECTED roster.v1 or roster.v2 document."""

    if not isinstance(value, Mapping):
        raise RouteValidationError("roster must be an object")
    try:
        normalized = json.loads(_canonical_bytes(value))
    except (TypeError, ValueError) as exc:
        raise RouteValidationError(f"roster is not JSON-safe: {exc}") from exc

    schema = normalized.get("schema_version")
    if schema == ROSTER_SCHEMA_V1:
        return _validate_roster_v1(normalized)
    if schema == ROSTER_SCHEMA_V2:
        return _validate_roster_v2(normalized)
    raise RouteValidationError(
        "roster schema_version must be roster.v1 or roster.v2"
    )


def build_roster(
    *,
    roster_id: str,
    topology: str,
    selecting_client: Mapping[str, Any],
    members: list[Mapping[str, Any]],
    selection_reason: str,
    panel_ref: Mapping[str, Any] | None = None,
    panel_non_substitutability_reason: str | None = None,
) -> dict[str, Any]:
    """Assemble a roster.v2 document and seal its content hash."""

    payload: dict[str, Any] = {
        "schema_version": ROSTER_SCHEMA_V2,
        "roster_id": roster_id,
        "selection_mode": "CLIENT_SELECTED",
        "topology": topology,
        "selecting_client": deepcopy(dict(selecting_client)),
        "members": [deepcopy(dict(item)) for item in members],
        "selection_reason": selection_reason,
        "roster_sha256": "",
    }
    if panel_ref is not None:
        payload["panel_ref"] = deepcopy(dict(panel_ref))
    if panel_non_substitutability_reason is not None:
        payload["panel_non_substitutability_reason"] = panel_non_substitutability_reason
    payload["roster_sha256"] = roster_content_sha256(payload)
    return validate_roster(payload)
