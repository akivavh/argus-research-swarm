"""Stable, provider-neutral data models for the adaptive research runtime.

This module deliberately has no dependency on a particular MCP host or provider.
All values crossing the persistence boundary are JSON serializable.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Mapping


class StrEnum(str, Enum):
    """A tiny local equivalent of :class:`enum.StrEnum` for portable JSON use."""

    def __str__(self) -> str:
        return self.value


class ResearchMode(StrEnum):
    AUTO = "AUTO"
    SINGLE = "SINGLE"
    BATCH = "BATCH"
    BATCHES = "BATCHES"
    PANEL = "PANEL"


def is_batch_mode(value: ResearchMode | str) -> bool:
    """Poster name is BATCHES; BATCH is the legacy wire name for the same topology."""

    return str(value).upper() in {"BATCH", "BATCHES"}


class Visibility(StrEnum):
    SHARED = "shared"
    PRIVATE = "private"


class Capability(StrEnum):
    DISCOVERY = "DISCOVERY"
    SOURCE_TRACE = "SOURCE_TRACE"
    PRIMARY_DOC_ANALYSIS = "PRIMARY_DOC_ANALYSIS"
    SCIENTIFIC_METHOD = "SCIENTIFIC_METHOD"
    QUANTITATIVE_ANALYSIS = "QUANTITATIVE_ANALYSIS"
    DOMAIN_ADJUDICATION = "DOMAIN_ADJUDICATION"
    ADVERSARIAL_CHECK = "ADVERSARIAL_CHECK"


class BranchStatus(StrEnum):
    PENDING = "PENDING"
    LEASED = "LEASED"
    RUNNING = "RUNNING"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    MERGED = "MERGED"
    BLOCKED = "BLOCKED"
    STOPPED = "STOPPED"


class AttemptStatus(StrEnum):
    PLANNED = "PLANNED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    AMBIGUOUS = "AMBIGUOUS"
    BLOCKED_MODEL_OR_TRACE = "BLOCKED_MODEL_OR_TRACE"
    CANCELLED = "CANCELLED"


class RunState(StrEnum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    WAITING_FOR_INPUT = "WAITING_FOR_INPUT"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"
    STALE_EXTERNAL_ARCHIVE = "STALE_EXTERNAL_ARCHIVE"


class InputRequestKind(StrEnum):
    FOLLOWUP_RESPONSE = "FOLLOWUP_RESPONSE"
    OWNER_INPUT = "OWNER_INPUT"
    PARTIAL_ROSTER = "PARTIAL_ROSTER"


PARTIAL_ROSTER_ANSWERS = frozenset({"accept_partial", "retry_member"})


class InputLifecycleState(StrEnum):
    OPEN = "OPEN"
    BOUND = "BOUND"
    CONSUMED = "CONSUMED"


TERMINAL_RUN_STATES = frozenset(
    {
        RunState.COMPLETED,
        RunState.FAILED,
        RunState.BLOCKED,
        RunState.CANCELLED,
        RunState.STALE_EXTERNAL_ARCHIVE,
    }
)


class ResearchSwarmError(RuntimeError):
    """Base class for runtime errors that are safe to surface to an adapter."""


class IntakeError(ResearchSwarmError, ValueError):
    """Owner-facing intake failure. ``code`` is the stable machine token."""

    def __init__(self, message: str, *, code: str = "INVALID_RESEARCH_REQUEST") -> None:
        self.code = code
        super().__init__(message)


class RouteValidationError(ResearchSwarmError, ValueError):
    pass


def unsupported_fields_message(label: str, unknown: Any, allowed: Any) -> str:
    """Name the rejected keys and the accepted set in one client-facing error."""

    return (
        f"{label} contains unsupported fields: {sorted(unknown)}; "
        f"accepted fields: {sorted(allowed)}"
    )


class CatalogError(ResearchSwarmError):
    pass


class RunNotFoundError(CatalogError, KeyError):
    pass


class AccessDeniedError(CatalogError, PermissionError):
    pass


class IdempotencyConflict(CatalogError):
    pass


class LeaseConflict(CatalogError):
    pass


class StaleFencingToken(CatalogError):
    pass


class ArchiveError(ResearchSwarmError):
    pass


class ArchiveSealedError(ArchiveError):
    pass


# Sealed roster.v1 members and archived snapshots may still carry these values.
# New writes omit qualification_state; readers tolerate the historical field.
HISTORICAL_QUALIFICATION_STATES = frozenset(
    {"CANDIDATE", "QUALIFIED", "PREFERRED", "RETIRED"}
)

_PROFILE_SNAPSHOT_REQUIRED_FIELDS = frozenset(
    {
        "schema_version",
        "profile_id",
        "version",
        "content_sha256",
        "domain",
        "capability",
        "mission",
        "verifiable_deliverables",
        "method_checklist",
        "source_hierarchy",
        "limits",
        "contraindications",
        "stop_rules",
        "required_tools",
        "required_inputs",
        "output_schema",
        "provenance",
        "qualification",
    }
)
_PROFILE_SNAPSHOT_HISTORICAL_FIELDS = frozenset({"qualification_state"})

_PROFILE_SNAPSHOT_LEGAL_FIELDS = frozenset(
    {
        "jurisdiction",
        "legal_as_of",
        "source_verified_at",
        "requalification_due",
        "authorized_data_classes",
        "human_review_required",
        "official_source_policy",
    }
)
_PROFILE_SNAPSHOT_FIELDS = (
    _PROFILE_SNAPSHOT_REQUIRED_FIELDS
    | _PROFILE_SNAPSHOT_LEGAL_FIELDS
    | _PROFILE_SNAPSHOT_HISTORICAL_FIELDS
    | {"regulated_domain"}
)
_LEGAL_DATA_CLASSES = frozenset(
    {
        "PUBLIC",
        "INTERNAL",
        "CONFIDENTIAL",
        "PERSONAL_DATA",
        "SPECIAL_CATEGORY_PERSONAL_DATA",
        "LEGALLY_PRIVILEGED",
    }
)
_LEGAL_DOMAIN_PATTERN = re.compile(
    r"(?:^|[^a-z0-9])(?:law|legal|recht|jurid(?:ical|ico|ica|ique)?)(?:$|[^a-z0-9])"
)
_OFFICIAL_SOURCE_POLICY = {
    "primary_sources_required": True,
    "currentness_verification_required": True,
    "pinpoint_citations_required": True,
}


def _looks_like_legal_domain(value: str) -> bool:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    ascii_value = "".join(char for char in normalized if not unicodedata.combining(char))
    return bool(_LEGAL_DOMAIN_PATTERN.search(ascii_value))


def _parse_iso_date(value: Any, *, field_name: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise RouteValidationError(f"specialist profile {field_name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise RouteValidationError(
            f"specialist profile {field_name} must be a valid calendar date"
        ) from exc


def _parse_rfc3339(value: Any, *, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise RouteValidationError(f"specialist profile {field_name} must be RFC3339")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise RouteValidationError(f"specialist profile {field_name} must be RFC3339") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise RouteValidationError(
            f"specialist profile {field_name} must include a timezone"
        )
    return parsed


def _canonical_model_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def specialist_profile_content_sha256(value: Mapping[str, Any]) -> str:
    """Hash a profile's semantic snapshot, excluding its self-describing hash."""

    unsigned = dict(value)
    unsigned.pop("content_sha256", None)
    return hashlib.sha256(_canonical_model_json(unsigned)).hexdigest()


def drop_historical_qualification_state(value: Mapping[str, Any]) -> dict[str, Any]:
    """Strip qualification_state from a write-path snapshot and rehash if needed."""

    try:
        out = json.loads(_canonical_model_json(dict(value)))
    except (TypeError, ValueError):
        out = dict(value)
    if "qualification_state" not in out:
        return out
    out.pop("qualification_state")
    if out.get("content_sha256"):
        out["content_sha256"] = specialist_profile_content_sha256(out)
    return out


def validate_specialist_profile_snapshot(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize the exact reusable method snapshot archived by a run."""

    if not isinstance(value, Mapping):
        raise RouteValidationError("specialist profile snapshot must be an object")
    missing = _PROFILE_SNAPSHOT_REQUIRED_FIELDS - set(value)
    unknown = set(value) - _PROFILE_SNAPSHOT_FIELDS
    if missing or unknown:
        details = []
        if missing:
            details.append(f"missing {sorted(missing)}")
        if unknown:
            details.append(f"unsupported {sorted(unknown)}")
        raise RouteValidationError("invalid specialist profile snapshot: " + "; ".join(details))
    try:
        normalized = json.loads(_canonical_model_json(value))
    except (TypeError, ValueError) as exc:
        raise RouteValidationError(f"specialist profile snapshot is not JSON-safe: {exc}") from exc
    if normalized["schema_version"] != "specialist-profile-snapshot.v1":
        raise RouteValidationError("invalid specialist profile schema_version")
    for name in ("profile_id", "version", "domain", "mission"):
        if not isinstance(normalized[name], str) or not normalized[name].strip():
            raise RouteValidationError(f"specialist profile {name} must be a non-empty string")
    legal_fields_present = _PROFILE_SNAPSHOT_LEGAL_FIELDS & set(normalized)
    regulated_domain = normalized.get("regulated_domain")
    if regulated_domain not in {None, "LEGAL"}:
        raise RouteValidationError("specialist profile regulated_domain is invalid")
    legal_domain = (
        regulated_domain == "LEGAL"
        or _looks_like_legal_domain(normalized["domain"])
        or bool(legal_fields_present)
    )
    if legal_domain:
        missing_legal = (_PROFILE_SNAPSHOT_LEGAL_FIELDS | {"regulated_domain"}) - set(normalized)
        if missing_legal:
            raise RouteValidationError(
                "legal specialist profiles require " + ", ".join(sorted(missing_legal))
            )
    elif legal_fields_present and legal_fields_present != _PROFILE_SNAPSHOT_LEGAL_FIELDS:
        raise RouteValidationError(
            "partial legal specialist metadata is not allowed: missing "
            + ", ".join(sorted(_PROFILE_SNAPSHOT_LEGAL_FIELDS - set(normalized)))
        )
    if legal_fields_present:
        jurisdiction = normalized["jurisdiction"]
        if not isinstance(jurisdiction, str) or not jurisdiction.strip():
            raise RouteValidationError("specialist profile jurisdiction must be a non-empty string")
        legal_as_of = _parse_iso_date(normalized["legal_as_of"], field_name="legal_as_of")
        source_verified_at = _parse_rfc3339(
            normalized["source_verified_at"], field_name="source_verified_at"
        )
        requalification_due = _parse_iso_date(
            normalized["requalification_due"], field_name="requalification_due"
        )
        if source_verified_at.date() < legal_as_of:
            raise RouteValidationError(
                "specialist profile source_verified_at cannot precede legal_as_of"
            )
        if requalification_due < source_verified_at.date():
            raise RouteValidationError(
                "specialist profile requalification_due cannot precede source_verified_at"
            )
        data_classes = normalized["authorized_data_classes"]
        if (
            not isinstance(data_classes, list)
            or not data_classes
            or any(item not in _LEGAL_DATA_CLASSES for item in data_classes)
            or len(data_classes) != len(set(data_classes))
        ):
            raise RouteValidationError(
                "specialist profile authorized_data_classes must be a unique non-empty "
                "list of recognized data classes"
            )
        if normalized["human_review_required"] is not True:
            raise RouteValidationError(
                "legal specialist profiles require human_review_required=true"
            )
        official_policy = normalized["official_source_policy"]
        expected_policy_fields = set(_OFFICIAL_SOURCE_POLICY) | {
            "unverified_currentness_disposition"
        }
        if not isinstance(official_policy, dict) or set(official_policy) != expected_policy_fields:
            raise RouteValidationError(
                "specialist profile official_source_policy has an invalid shape"
            )
        if any(official_policy[name] is not expected for name, expected in _OFFICIAL_SOURCE_POLICY.items()):
            raise RouteValidationError(
                "legal specialist profiles require primary, current, pinpoint official sources"
            )
        if official_policy["unverified_currentness_disposition"] not in {
            "FOLLOWUP_REQUIRED",
            "UNKNOWN",
        }:
            raise RouteValidationError(
                "official_source_policy.unverified_currentness_disposition is invalid"
            )
    try:
        Capability(str(normalized["capability"]))
    except ValueError as exc:
        raise RouteValidationError("specialist profile capability is not routable") from exc
    historical_state = normalized.get("qualification_state")
    if historical_state is not None and historical_state not in HISTORICAL_QUALIFICATION_STATES:
        raise RouteValidationError("invalid specialist profile qualification_state")
    for name in (
        "verifiable_deliverables",
        "method_checklist",
        "source_hierarchy",
        "limits",
        "contraindications",
        "stop_rules",
        "required_tools",
        "required_inputs",
    ):
        items = normalized[name]
        if not isinstance(items, list) or any(
            not isinstance(item, str) or not item.strip() for item in items
        ):
            raise RouteValidationError(f"specialist profile {name} must contain strings")
    if not isinstance(normalized["output_schema"], dict):
        raise RouteValidationError("specialist profile output_schema must be an object")
    provenance = normalized["provenance"]
    provenance_required_fields = {
        "origin",
        "license",
        "upstream_commit",
        "upstream_path",
        "upstream_sha256",
    }
    provenance_bundle_fields = {
        "upstream_tag",
        "source_bundle_tree_sha256",
        "adaptation_diff_sha256",
    }
    if (
        not isinstance(provenance, dict)
        or not provenance_required_fields <= set(provenance)
        or not set(provenance) <= provenance_required_fields | provenance_bundle_fields
    ):
        raise RouteValidationError("specialist profile provenance has an invalid shape")
    for name in ("origin", "license"):
        if not isinstance(provenance[name], str) or not provenance[name].strip():
            raise RouteValidationError(f"specialist profile provenance.{name} is required")
    for name in ("upstream_commit", "upstream_path"):
        if provenance[name] is not None and not isinstance(provenance[name], str):
            raise RouteValidationError(f"specialist profile provenance.{name} must be string/null")
    upstream_hash = provenance["upstream_sha256"]
    if upstream_hash is not None and (
        not isinstance(upstream_hash, str)
        or len(upstream_hash) != 64
        or any(char not in "0123456789abcdef" for char in upstream_hash)
    ):
        raise RouteValidationError("specialist profile provenance.upstream_sha256 is invalid")
    present_bundle_fields = provenance_bundle_fields & set(provenance)
    if present_bundle_fields and present_bundle_fields != provenance_bundle_fields:
        raise RouteValidationError(
            "specialist profile provenance bundle fields must be supplied together"
        )
    if present_bundle_fields:
        if not isinstance(provenance["upstream_tag"], str) or not provenance[
            "upstream_tag"
        ].strip():
            raise RouteValidationError("specialist profile provenance.upstream_tag is required")
        for name in ("source_bundle_tree_sha256", "adaptation_diff_sha256"):
            digest = provenance[name]
            if not isinstance(digest, str) or len(digest) != 64 or any(
                char not in "0123456789abcdef" for char in digest
            ):
                raise RouteValidationError(f"specialist profile provenance.{name} is invalid")
        if provenance["upstream_sha256"] != provenance["source_bundle_tree_sha256"]:
            raise RouteValidationError(
                "bundle provenance.upstream_sha256 must equal source_bundle_tree_sha256"
            )
    qualification = normalized["qualification"]
    qualification_fields = {
        "workload_ids",
        "run_ids",
        "metrics",
        "known_failures",
        "decision_reason",
        "qualification_binding",
        "head_to_head_refs",
    }
    if not isinstance(qualification, dict) or set(qualification) != qualification_fields:
        raise RouteValidationError("specialist profile qualification has an invalid shape")
    for name in ("workload_ids", "run_ids", "known_failures", "head_to_head_refs"):
        items = qualification[name]
        if not isinstance(items, list) or any(
            not isinstance(item, str) or not item.strip() for item in items
        ):
            raise RouteValidationError(f"specialist profile qualification.{name} is invalid")
    if not isinstance(qualification["metrics"], dict):
        raise RouteValidationError("specialist profile qualification.metrics must be an object")
    if not isinstance(qualification["decision_reason"], str) or not qualification[
        "decision_reason"
    ].strip():
        raise RouteValidationError("specialist profile qualification.decision_reason is required")
    binding = qualification["qualification_binding"]
    state = normalized.get("qualification_state")
    if state in {"QUALIFIED", "PREFERRED"} and binding is None:
        raise RouteValidationError(f"{state} specialist profiles require qualification_binding")
    if state == "CANDIDATE" and binding is not None:
        raise RouteValidationError("CANDIDATE specialist profiles cannot claim qualification_binding")
    if state == "PREFERRED" and not qualification["head_to_head_refs"]:
        raise RouteValidationError("PREFERRED specialist profiles require head_to_head_refs")
    if binding is not None:
        binding_fields = {
            "kernel_sha256",
            "requested_model",
            "resolved_model",
            "observed_backend_model",
            "tool_contract_version",
            "tool_contract_sha256",
            "output_schema_sha256",
            "benchmark_pack",
            "scope",
        }
        if not isinstance(binding, dict) or set(binding) != binding_fields:
            raise RouteValidationError("qualification_binding has an invalid shape")
        for name in (
            "kernel_sha256",
            "tool_contract_sha256",
            "output_schema_sha256",
        ):
            digest = binding[name]
            if not isinstance(digest, str) or len(digest) != 64 or any(
                char not in "0123456789abcdef" for char in digest
            ):
                raise RouteValidationError(f"qualification_binding.{name} is invalid")
        if binding["requested_model"] != "grok-4.6" or binding["resolved_model"] != "grok-4.6":
            raise RouteValidationError("qualification_binding requires exact grok-4.6 alias")
        if binding["observed_backend_model"] != "grok-4.6-build":
            raise RouteValidationError(
                "qualification_binding requires observed backend grok-4.6-build"
            )
        if not isinstance(binding["tool_contract_version"], str) or not binding[
            "tool_contract_version"
        ].strip():
            raise RouteValidationError("qualification_binding.tool_contract_version is required")
        benchmark_pack = binding["benchmark_pack"]
        if not isinstance(benchmark_pack, dict) or set(benchmark_pack) != {
            "pack_id",
            "version",
            "content_sha256",
        }:
            raise RouteValidationError("qualification_binding.benchmark_pack has an invalid shape")
        if not all(
            isinstance(benchmark_pack[name], str) and benchmark_pack[name].strip()
            for name in ("pack_id", "version", "content_sha256")
        ):
            raise RouteValidationError("qualification_binding.benchmark_pack values are required")
        pack_hash = benchmark_pack["content_sha256"]
        if len(pack_hash) != 64 or any(char not in "0123456789abcdef" for char in pack_hash):
            raise RouteValidationError(
                "qualification_binding.benchmark_pack.content_sha256 is invalid"
            )
        if not isinstance(binding["scope"], dict) or not binding["scope"]:
            raise RouteValidationError("qualification_binding.scope must be a non-empty object")
    expected_hash = specialist_profile_content_sha256(normalized)
    if normalized["content_sha256"] != expected_hash:
        raise RouteValidationError("specialist profile content_sha256 mismatch")
    return normalized


def validate_profile_ref(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the immutable specialist provenance carried by an attempt."""

    required = {
        "profile_id",
        "version",
        "content_sha256",
        "selection_reason",
    }
    optional = {"human_review_required", "qualification_state"}
    if (
        not isinstance(value, Mapping)
        or not required <= set(value)
        or not set(value) <= required | optional
    ):
        raise RouteValidationError(
            "profile_ref requires the core identity fields and only supported guardrails: "
            + ", ".join(sorted(required | optional))
        )
    normalized = dict(value)
    if not all(
        isinstance(normalized[field], str) and normalized[field].strip() for field in required
    ):
        raise RouteValidationError("profile_ref values must be non-empty strings")
    content_hash = normalized["content_sha256"]
    if len(content_hash) != 64 or any(char not in "0123456789abcdef" for char in content_hash):
        raise RouteValidationError("profile_ref.content_sha256 must be lowercase SHA-256")
    if "qualification_state" in normalized:
        if normalized["qualification_state"] not in HISTORICAL_QUALIFICATION_STATES:
            raise RouteValidationError("invalid profile qualification_state")
        if not isinstance(normalized["qualification_state"], str) or not normalized[
            "qualification_state"
        ].strip():
            raise RouteValidationError("profile_ref values must be non-empty strings")
    if "human_review_required" in normalized and normalized["human_review_required"] is True:
        pass
    elif "human_review_required" in normalized:
        raise RouteValidationError("profile_ref.human_review_required must be true when present")
    return normalized


@dataclass(frozen=True, slots=True)
class ResearchRequest:
    question: str
    deliverable: str
    constraints: tuple[str, ...] = ()
    social_scope: tuple[str, ...] = ()
    time_window: Mapping[str, str] | None = None
    seed_urls: tuple[str, ...] = ()
    # Paths are control-plane declarations only. The host freezes their bytes
    # into the run archive; provider prompts must never receive these strings.
    local_sources: tuple[str, ...] = ()
    # BATCHES only: declared causal groups. The worker ceiling is a constraint
    # on each lot, not the rule that cuts them.
    lots: tuple[Mapping[str, Any], ...] = ()
    # Declared retrieval intent: "web" keeps the native search surface, "none"
    # is an offline run. Outside BATCHES it is the only way to reach an offline
    # dispatch; attached files alone no longer imply one.
    retrieval: str = "web"
    # Who the research is for, each line tagged with who asserted it. A client
    # may infer the owner's profile; it may not sign the owner's name to it.
    owner_context: tuple[Mapping[str, str], ...] = ()
    # Per-run native tool allow/deny (WebSearch, WebFetch, XSearch). Omitted
    # means the current WEB/ASSIGNED/NONE contract is unchanged.
    tool_policy: Mapping[str, Any] | None = None
    # Per-run attached-material warning threshold (0-1). Omitted at intake
    # becomes 0.25 and is always sealed on request.v1.json.
    context_budget: Mapping[str, Any] = field(
        default_factory=lambda: {"warn_threshold": 0.25}
    )
    # Sealed lens-proposal budget. Omitted or 0/0/0 leaves CLIENT_SELECTED
    # topology client-owned: worker branch_proposals are ignored. `None` on an
    # axis is the explicit "no cap" declaration; `0` is a cap of zero.
    branch_budget: Mapping[str, int | None] | None = None
    # Optional post-merge adversarial verification wave. Omitted or mode off
    # leaves current behaviour. Does not change the frozen contract schema.
    verification: Mapping[str, Any] | None = None
    # Continuation projection budget in tokens. Omitted uses the host default.
    prior_projection_tokens: int | None = None
    # Sealed per-run token ceiling. Omitted at intake becomes the documented
    # 50M default and is always present on the sealed v1.1 request.
    usage_budget: Mapping[str, Any] | None = None
    # Optional campaign binding: unique cell slot plus a sealed policy digest.
    campaign: Mapping[str, Any] | None = None
    # Pinned team-preset identity when the request was expanded from a catalog
    # preset. Omitted on hand-built requests; present on v1.2 seals.
    preset: Mapping[str, str] | None = None
    # Pinned roster-template identity when the request was expanded from a
    # saved template. Omitted on hand-built requests; present on v1.2 seals.
    template: Mapping[str, str] | None = None
    mode: ResearchMode = ResearchMode.AUTO
    visibility: Visibility = Visibility.SHARED
    schema_version: str = "research-request.v1.1"
    search_plan: Mapping[str, Any] | None = None
    native_workflow: Mapping[str, int] | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ResearchRequest":
        # Delayed import keeps the model layer independent and avoids a cycle.
        from .intake import validate_research_request

        return validate_research_request(value)

    def to_dict(self) -> dict[str, Any]:
        value = {
            "schema_version": self.schema_version,
            "question": self.question,
            "deliverable": self.deliverable,
            "constraints": list(self.constraints),
            "social_scope": list(self.social_scope),
            "time_window": dict(self.time_window) if self.time_window else None,
            "seed_urls": list(self.seed_urls),
            "retrieval": self.retrieval,
            "owner_context": [dict(row) for row in self.owner_context],
            "mode": self.mode.value,
            "visibility": self.visibility.value,
        }
        if self.local_sources:
            value["local_sources"] = list(self.local_sources)
        if self.native_workflow is not None:
            value["native_workflow"] = dict(self.native_workflow)
        if self.lots:
            value["lots"] = [dict(row) for row in self.lots]
        if self.tool_policy:
            value["tool_policy"] = dict(self.tool_policy)
            members = self.tool_policy.get("members")
            if isinstance(members, Mapping):
                value["tool_policy"]["members"] = {
                    str(member_id): dict(layer)
                    for member_id, layer in members.items()
                    if isinstance(layer, Mapping)
                }
        if self.search_plan is not None:
            from .search_plan import normalize_search_plan
            value["search_plan"] = normalize_search_plan(self.search_plan)
        budget = dict(self.context_budget) if self.context_budget else {}
        threshold = budget.get("warn_threshold", 0.25)
        value["context_budget"] = {"warn_threshold": threshold}
        if self.branch_budget:
            value["branch_budget"] = dict(self.branch_budget)
        if self.verification:
            value["verification"] = dict(self.verification)
        if self.prior_projection_tokens is not None:
            value["prior_projection_tokens"] = self.prior_projection_tokens
        if self.usage_budget:
            value["usage_budget"] = dict(self.usage_budget)
        if self.campaign:
            value["campaign"] = dict(self.campaign)
            policy = self.campaign.get("policy")
            if isinstance(policy, Mapping):
                value["campaign"]["policy"] = dict(policy)
        if self.preset:
            value["preset"] = dict(self.preset)
        if self.template:
            value["template"] = dict(self.template)
        return value


@dataclass(frozen=True, slots=True)
class EvidenceBranch:
    branch_id: str
    parent_branch_id: str | None
    capability: Capability | str
    objective: str
    status: BranchStatus | str = BranchStatus.PENDING
    source_ids: tuple[str, ...] = ()
    rationale: str | None = None
    why_non_substitutable: str | None = None
    root_claim_id: str | None = None
    spawned_from_source_id: str | None = None
    origin_event_id: str | None = None
    stop_reason: str | None = None
    next_possible_step: str | None = None
    idempotency_key: str | None = None
    created_at: str | None = None
    updated_at: str | None = None
    proposed_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = "evidence-branch.v1"
        data["capability"] = str(self.capability)
        data["status"] = str(self.status)
        data["source_ids"] = list(self.source_ids)
        if not data.get("proposed_by"):
            data.pop("proposed_by", None)
        return data

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "EvidenceBranch":
        return validate_evidence_branch(value)


FOLLOWUP_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {
        "answer": {"type": "string", "minLength": 1, "maxLength": 4000},
    },
}


@dataclass(frozen=True, slots=True)
class PendingInputRequest:
    """A controller-created, durable request for one bounded owner response."""

    request_id: str
    kind: InputRequestKind | str
    state: InputLifecycleState | str
    branch_id: str
    attempt_id: str
    followup_id: str
    prompt: str
    response_schema: Mapping[str, Any] = field(
        default_factory=lambda: dict(FOLLOWUP_RESPONSE_SCHEMA)
    )
    created_at: str | None = None
    bound_input_id: str | None = None
    bound_at: str | None = None
    consumed_at: str | None = None
    consumed_by_attempt_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = "pending-input-request.v1"
        data["kind"] = str(self.kind)
        data["state"] = str(self.state)
        data["response_schema"] = dict(self.response_schema)
        return data

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "PendingInputRequest":
        return validate_pending_input_request(value)


@dataclass(frozen=True, slots=True)
class ResearchInputBinding:
    """One immutable owner response and its monotonic consumption receipt."""

    input_id: str
    request_id: str
    kind: InputRequestKind | str
    response: Mapping[str, Any]
    state: InputLifecycleState | str = InputLifecycleState.BOUND
    supplied_at: str | None = None
    consumed_at: str | None = None
    consumed_by_attempt_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = "research-input-binding.v1"
        data["kind"] = str(self.kind)
        data["state"] = str(self.state)
        data["response"] = dict(self.response)
        return data

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ResearchInputBinding":
        return validate_research_input_binding(value)


@dataclass(frozen=True, slots=True)
class BranchAttempt:
    attempt_id: str
    branch_id: str
    session_id: str
    requested_model: str = "grok-4.6"
    resolved_model: str | None = None
    status: AttemptStatus | str = AttemptStatus.PLANNED
    receipt: Mapping[str, Any] | None = None
    trace: Mapping[str, Any] | None = None
    worker_id: str | None = None
    role: str = "principal"
    topology_mode: ResearchMode | str = ResearchMode.SINGLE
    started_at: str | None = None
    finished_at: str | None = None
    tool_receipts: tuple[Mapping[str, Any], ...] = ()
    outcome: Mapping[str, Any] | None = None
    retry_of_attempt_id: str | None = None
    idempotency_key: str | None = None
    profile_ref: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = "branch-attempt.v1"
        data["status"] = str(self.status)
        data["topology_mode"] = str(self.topology_mode)
        data["tool_receipts"] = [dict(value) for value in self.tool_receipts]
        return data

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "BranchAttempt":
        return validate_branch_attempt(value)


@dataclass(frozen=True, slots=True)
class RouteDecision:
    mode: ResearchMode
    branch_ids: tuple[str, ...]
    capabilities: tuple[str, ...]
    reason: str
    promoted: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value,
            "branch_ids": list(self.branch_ids),
            "capabilities": list(self.capabilities),
            "reason": self.reason,
            "promoted": self.promoted,
        }


@dataclass(frozen=True, slots=True)
class RunRecord:
    run_id: str
    owner_id: str
    client_id: str
    visibility: Visibility
    state: RunState
    request: Mapping[str, Any]
    continuation_of: str | None
    archive_uri: str
    result: Mapping[str, Any] | None
    created_at: str
    updated_at: str
    fencing_token: int = 0
    lease_owner: str | None = None
    lease_expires_at: str | None = None
    cancel_requested: bool = False
    external_path: str | None = None
    external_tree_hash: str | None = None
    seal_sha256: str | None = None
    seal_engine: Mapping[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["visibility"] = self.visibility.value
        data["state"] = self.state.value
        return data


@dataclass(frozen=True, slots=True)
class MutationReservation:
    owner_id: str
    operation: str
    key: str
    payload_hash: str
    is_replay: bool
    status: str
    token: str | None = None
    result: Any = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Lease:
    run_id: str
    supervisor_id: str
    token: str
    fencing_token: int
    expires_at: str


@dataclass(frozen=True, slots=True)
class VerificationResult:
    run_id: str
    valid: bool
    sealed: bool
    errors: tuple[str, ...] = field(default_factory=tuple)
    checked_files: int = 0
    seal_sha256: str | None = None
    # None until a catalog row is consulted: a bare archive verification proves
    # self-consistency only. MATCHED / MISMATCH / UNRECORDED_LEGACY otherwise.
    seal_digest_state: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _input_identifier(value: Any, field_name: str) -> str:
    candidate = str(value)
    if (
        not candidate
        or len(candidate) > 128
        or not candidate[0].isalnum()
        or any(not (character.isalnum() or character in "._:-") for character in candidate)
    ):
        raise RouteValidationError(f"{field_name} is not a valid durable identifier")
    return candidate


def _followup_response(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"answer"}:
        raise RouteValidationError("FOLLOWUP_RESPONSE requires exactly response.answer")
    answer = value.get("answer")
    if not isinstance(answer, str) or not answer.strip() or len(answer) > 4000:
        raise RouteValidationError("response.answer must contain 1 to 4000 characters")
    return {"answer": answer.strip()}


def validate_pending_input_request(
    value: PendingInputRequest | Mapping[str, Any],
) -> PendingInputRequest:
    if isinstance(value, PendingInputRequest):
        request = value
    elif isinstance(value, Mapping):
        allowed = {
            "schema_version",
            "request_id",
            "kind",
            "state",
            "branch_id",
            "attempt_id",
            "followup_id",
            "prompt",
            "response_schema",
            "created_at",
            "bound_input_id",
            "bound_at",
            "consumed_at",
            "consumed_by_attempt_id",
        }
        unknown = set(value) - allowed
        if unknown:
            raise RouteValidationError(
                unsupported_fields_message("pending input request", unknown, allowed)
            )
        try:
            request = PendingInputRequest(
                request_id=_input_identifier(value["request_id"], "request_id"),
                kind=InputRequestKind(str(value["kind"])),
                state=InputLifecycleState(str(value.get("state", "OPEN"))),
                branch_id=_input_identifier(value["branch_id"], "branch_id"),
                attempt_id=_input_identifier(value["attempt_id"], "attempt_id"),
                followup_id=_input_identifier(value["followup_id"], "followup_id"),
                prompt=str(value["prompt"]),
                response_schema=dict(value.get("response_schema", FOLLOWUP_RESPONSE_SCHEMA)),
                created_at=value.get("created_at"),
                bound_input_id=value.get("bound_input_id"),
                bound_at=value.get("bound_at"),
                consumed_at=value.get("consumed_at"),
                consumed_by_attempt_id=value.get("consumed_by_attempt_id"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RouteValidationError(f"invalid pending input request: {exc}") from exc
    try:
        kind = InputRequestKind(str(request.kind))
        state = InputLifecycleState(str(request.state))
    except ValueError as exc:
        raise RouteValidationError(f"invalid pending input request enum: {exc}") from exc
    for field_name in ("request_id", "branch_id", "attempt_id", "followup_id"):
        _input_identifier(getattr(request, field_name), field_name)
    if not request.prompt.strip() or len(request.prompt) > 4000:
        raise RouteValidationError("pending input prompt must contain 1 to 4000 characters")
    if kind not in {
        InputRequestKind.FOLLOWUP_RESPONSE,
        InputRequestKind.OWNER_INPUT,
        InputRequestKind.PARTIAL_ROSTER,
    }:
        raise RouteValidationError("unsupported pending input request kind")
    if dict(request.response_schema) != FOLLOWUP_RESPONSE_SCHEMA:
        raise RouteValidationError("pending input requests must use the frozen V1 response schema")
    if state is InputLifecycleState.OPEN:
        if any(
            value is not None
            for value in (
                request.bound_input_id,
                request.bound_at,
                request.consumed_at,
                request.consumed_by_attempt_id,
            )
        ):
            raise RouteValidationError("OPEN input requests cannot already be bound or consumed")
    elif state is InputLifecycleState.BOUND:
        if not request.bound_input_id or not request.bound_at:
            raise RouteValidationError("BOUND input requests require a binding receipt")
        if request.consumed_at is not None or request.consumed_by_attempt_id is not None:
            raise RouteValidationError("BOUND input requests cannot already be consumed")
    else:
        if not all(
            (
                request.bound_input_id,
                request.bound_at,
                request.consumed_at,
                request.consumed_by_attempt_id,
            )
        ):
            raise RouteValidationError("CONSUMED input requests require a complete receipt")
    if request.bound_input_id is not None:
        _input_identifier(request.bound_input_id, "bound_input_id")
    if request.consumed_by_attempt_id is not None:
        _input_identifier(request.consumed_by_attempt_id, "consumed_by_attempt_id")
    return replace(request, kind=kind, state=state, created_at=request.created_at or _timestamp())


def validate_research_input_binding(
    value: ResearchInputBinding | Mapping[str, Any],
) -> ResearchInputBinding:
    if isinstance(value, ResearchInputBinding):
        binding = value
    elif isinstance(value, Mapping):
        allowed = {
            "schema_version",
            "input_id",
            "request_id",
            "kind",
            "response",
            "state",
            "supplied_at",
            "consumed_at",
            "consumed_by_attempt_id",
        }
        unknown = set(value) - allowed
        if unknown:
            raise RouteValidationError(
                unsupported_fields_message("research input binding", unknown, allowed)
            )
        try:
            binding = ResearchInputBinding(
                input_id=_input_identifier(value["input_id"], "input_id"),
                request_id=_input_identifier(value["request_id"], "request_id"),
                kind=InputRequestKind(str(value["kind"])),
                response=dict(value["response"]),
                state=InputLifecycleState(str(value.get("state", "BOUND"))),
                supplied_at=value.get("supplied_at"),
                consumed_at=value.get("consumed_at"),
                consumed_by_attempt_id=value.get("consumed_by_attempt_id"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RouteValidationError(f"invalid research input binding: {exc}") from exc
    try:
        kind = InputRequestKind(str(binding.kind))
        state = InputLifecycleState(str(binding.state))
    except ValueError as exc:
        raise RouteValidationError(f"invalid research input binding enum: {exc}") from exc
    _input_identifier(binding.input_id, "input_id")
    _input_identifier(binding.request_id, "request_id")
    if kind not in {
        InputRequestKind.FOLLOWUP_RESPONSE,
        InputRequestKind.OWNER_INPUT,
        InputRequestKind.PARTIAL_ROSTER,
    }:
        raise RouteValidationError("unsupported research input binding kind")
    response = _followup_response(binding.response)
    if kind is InputRequestKind.PARTIAL_ROSTER and response["answer"] not in PARTIAL_ROSTER_ANSWERS:
        raise RouteValidationError(
            "PARTIAL_ROSTER answer must be accept_partial or retry_member"
        )
    if state is InputLifecycleState.OPEN:
        raise RouteValidationError("research input bindings cannot be OPEN")
    if state is InputLifecycleState.BOUND:
        if binding.consumed_at is not None or binding.consumed_by_attempt_id is not None:
            raise RouteValidationError("BOUND input bindings cannot have consumption fields")
    elif not binding.consumed_at or not binding.consumed_by_attempt_id:
        raise RouteValidationError("CONSUMED input bindings require a complete receipt")
    if binding.consumed_by_attempt_id is not None:
        _input_identifier(binding.consumed_by_attempt_id, "consumed_by_attempt_id")
    return replace(
        binding,
        kind=kind,
        state=state,
        response=response,
        supplied_at=binding.supplied_at or _timestamp(),
    )


def validate_evidence_branch(value: EvidenceBranch | Mapping[str, Any]) -> EvidenceBranch:
    """Normalize a controller branch into the durable schema boundary."""

    if isinstance(value, EvidenceBranch):
        branch = value
    elif isinstance(value, Mapping):
        allowed = {
            "schema_version",
            "branch_id",
            "parent_branch_id",
            "capability",
            "objective",
            "status",
            "source_ids",
            "rationale",
            "why_non_substitutable",
            "root_claim_id",
            "spawned_from_source_id",
            "origin_event_id",
            "stop_reason",
            "next_possible_step",
            "idempotency_key",
            "created_at",
            "updated_at",
            "proposed_by",
        }
        unknown = set(value) - allowed
        if unknown:
            raise RouteValidationError(
                unsupported_fields_message("branch", unknown, allowed)
            )
        try:
            branch = EvidenceBranch(
                branch_id=str(value["branch_id"]),
                parent_branch_id=value.get("parent_branch_id"),
                capability=Capability(str(value["capability"])),
                objective=str(value["objective"]),
                status=BranchStatus(str(value.get("status", "PENDING"))),
                source_ids=tuple(value.get("source_ids", ())),
                rationale=value.get("rationale"),
                why_non_substitutable=value.get("why_non_substitutable"),
                root_claim_id=value.get("root_claim_id"),
                spawned_from_source_id=value.get("spawned_from_source_id"),
                origin_event_id=value.get("origin_event_id"),
                stop_reason=value.get("stop_reason"),
                next_possible_step=value.get("next_possible_step"),
                idempotency_key=value.get("idempotency_key"),
                created_at=value.get("created_at"),
                updated_at=value.get("updated_at"),
                proposed_by=value.get("proposed_by"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RouteValidationError(f"invalid evidence branch: {exc}") from exc
    try:
        Capability(str(branch.capability))
        status = BranchStatus(str(branch.status))
    except ValueError as exc:
        raise RouteValidationError(f"invalid evidence branch enum: {exc}") from exc
    if not branch.branch_id.strip() or not branch.objective.strip():
        raise RouteValidationError("branch_id and objective must be non-empty")
    if not branch.idempotency_key or not branch.idempotency_key.strip():
        raise RouteValidationError("branch idempotency_key is required")
    if status in {
        BranchStatus.WAITING_FOR_INPUT,
        BranchStatus.MERGED,
        BranchStatus.BLOCKED,
        BranchStatus.STOPPED,
    } and not (
        branch.stop_reason or ""
    ).strip():
        raise RouteValidationError("waiting or terminal branches require stop_reason")
    now = _timestamp()
    return replace(branch, created_at=branch.created_at or now, updated_at=branch.updated_at or now)


def validate_branch_attempt(value: BranchAttempt | Mapping[str, Any]) -> BranchAttempt:
    """Normalize an attempt and enforce provider/topology fail-closed invariants."""

    if isinstance(value, BranchAttempt):
        attempt = value
    elif isinstance(value, Mapping):
        allowed = {
            "schema_version",
            "attempt_id",
            "branch_id",
            "session_id",
            "requested_model",
            "resolved_model",
            "status",
            "receipt",
            "trace",
            "worker_id",
            "role",
            "topology_mode",
            "started_at",
            "finished_at",
            "tool_receipts",
            "outcome",
            "retry_of_attempt_id",
            "idempotency_key",
            "profile_ref",
        }
        unknown = set(value) - allowed
        if unknown:
            raise RouteValidationError(
                unsupported_fields_message("attempt", unknown, allowed)
            )
        try:
            attempt = BranchAttempt(
                attempt_id=str(value["attempt_id"]),
                branch_id=str(value["branch_id"]),
                session_id=str(value["session_id"]),
                requested_model=str(value.get("requested_model", "grok-4.6")),
                resolved_model=value.get("resolved_model"),
                status=AttemptStatus(str(value.get("status", "PLANNED"))),
                receipt=value.get("receipt"),
                trace=value.get("trace"),
                worker_id=value.get("worker_id"),
                role=str(value.get("role", "principal")),
                topology_mode=ResearchMode(str(value.get("topology_mode", "SINGLE"))),
                started_at=value.get("started_at"),
                finished_at=value.get("finished_at"),
                tool_receipts=tuple(value.get("tool_receipts", ())),
                outcome=value.get("outcome"),
                retry_of_attempt_id=value.get("retry_of_attempt_id"),
                idempotency_key=value.get("idempotency_key"),
                profile_ref=value.get("profile_ref"),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise RouteValidationError(f"invalid branch attempt: {exc}") from exc
    try:
        status = AttemptStatus(str(attempt.status))
        ResearchMode(str(attempt.topology_mode))
    except ValueError as exc:
        raise RouteValidationError(f"invalid branch attempt enum: {exc}") from exc
    if not attempt.attempt_id.strip() or not attempt.branch_id.strip() or not attempt.session_id.strip():
        raise RouteValidationError("attempt_id, branch_id, and session_id must be non-empty")
    if attempt.requested_model != "grok-4.6":
        raise RouteValidationError("requested_model must be exactly grok-4.6")
    if not attempt.idempotency_key or not attempt.idempotency_key.strip():
        raise RouteValidationError("attempt idempotency_key is required")
    if attempt.role == "professional" and attempt.profile_ref is None:
        raise RouteValidationError("professional attempts require profile_ref")
    if attempt.profile_ref is not None:
        attempt = replace(attempt, profile_ref=validate_profile_ref(attempt.profile_ref))
    if attempt.resolved_model not in {None, "grok-4.6"} and status is not AttemptStatus.BLOCKED_MODEL_OR_TRACE:
        raise RouteValidationError("model mismatch must end as BLOCKED_MODEL_OR_TRACE")
    if status is AttemptStatus.COMPLETED:
        if attempt.resolved_model != "grok-4.6":
            raise RouteValidationError("completed attempts require resolved_model grok-4.6")
        backend = attempt.receipt.get("observed_backend_model") if attempt.receipt else None
        if backend != "grok-4.6-build":
            raise RouteValidationError(
                "completed attempts require receipt.observed_backend_model grok-4.6-build"
            )
    if status in {
        AttemptStatus.COMPLETED,
        AttemptStatus.FAILED,
        AttemptStatus.AMBIGUOUS,
        AttemptStatus.BLOCKED_MODEL_OR_TRACE,
        AttemptStatus.CANCELLED,
    }:
        if not attempt.finished_at or attempt.outcome is None:
            raise RouteValidationError("terminal attempts require finished_at and outcome")
    return attempt
