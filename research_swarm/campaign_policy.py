"""Sealed campaign policy and named reservation errors.

Storage lives on Catalog SQLite. This module owns validation and digest.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .archive import canonical_json, sha256_bytes
from .models import CatalogError, IntakeError, unsupported_fields_message


CAMPAIGN_CELL_SLOT_USED = "CAMPAIGN_CELL_SLOT_USED"
CAMPAIGN_RUN_CAP_EXHAUSTED = "CAMPAIGN_RUN_CAP_EXHAUSTED"
CAMPAIGN_SESSION_CAP_EXHAUSTED = "CAMPAIGN_SESSION_CAP_EXHAUSTED"
CAMPAIGN_WALL_EXCEEDED = "CAMPAIGN_WALL_EXCEEDED"
CAMPAIGN_POLICY_MISMATCH = "CAMPAIGN_POLICY_MISMATCH"
CAMPAIGN_TOKEN_CEILING_EXCEEDED = "CAMPAIGN_TOKEN_CEILING_EXCEEDED"
CAMPAIGN_MEMBER_CAP_EXCEEDED = "CAMPAIGN_MEMBER_CAP_EXCEEDED"
CAMPAIGN_CELL_WIDTH_REQUIRED = "CAMPAIGN_CELL_WIDTH_REQUIRED"


class CampaignReservationError(CatalogError):
    """Fail-closed campaign reservation or policy error."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def campaign_policy_digest(policy: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(dict(policy)))


def normalize_campaign(value: Any) -> dict[str, Any] | None:
    """Validate an optional campaign binding on the research request."""

    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise IntakeError("campaign must be an object")
    allowed = {"id", "cell_slot", "policy_digest", "policy"}
    unknown = set(value) - allowed
    if unknown:
        raise IntakeError(unsupported_fields_message("campaign", unknown, allowed))
    campaign_id = value.get("id")
    cell_slot = value.get("cell_slot")
    if not isinstance(campaign_id, str) or not campaign_id.strip():
        raise IntakeError("campaign.id must be a non-empty string")
    if not isinstance(cell_slot, str) or not cell_slot.strip():
        raise IntakeError("campaign.cell_slot must be a non-empty string")
    policy = value.get("policy")
    digest = value.get("policy_digest")
    if policy is None and not isinstance(digest, str):
        raise IntakeError("campaign.policy or campaign.policy_digest is required")
    normalized_policy = None
    if policy is not None:
        normalized_policy = _normalize_policy(policy)
        computed = campaign_policy_digest(normalized_policy)
        if isinstance(digest, str) and digest and digest != computed:
            raise IntakeError(
                "campaign.policy_digest does not match campaign.policy",
                code=CAMPAIGN_POLICY_MISMATCH,
            )
        digest = computed
    elif not isinstance(digest, str) or len(digest) != 64:
        raise IntakeError("campaign.policy_digest must be a SHA-256 hex digest")
    block: dict[str, Any] = {
        "id": campaign_id.strip(),
        "cell_slot": cell_slot.strip(),
        "policy_digest": digest,
    }
    if normalized_policy is not None:
        block["policy"] = normalized_policy
    return block


def _normalize_policy(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise IntakeError("campaign.policy must be an object")
    allowed = {
        "max_runs",
        "max_members_per_run",
        "max_physical_sessions",
        "max_wall_s",
        "max_total_tokens",
    }
    unknown = set(value) - allowed
    if unknown:
        raise IntakeError(
            unsupported_fields_message("campaign.policy", unknown, allowed)
        )
    required = {
        "max_runs",
        "max_members_per_run",
        "max_physical_sessions",
        "max_wall_s",
    }
    missing = required - set(value)
    if missing:
        raise IntakeError(
            f"campaign.policy missing fields: {sorted(missing)}"
        )
    policy: dict[str, Any] = {}
    for key in (
        "max_runs",
        "max_members_per_run",
        "max_physical_sessions",
        "max_wall_s",
        "max_total_tokens",
    ):
        if key not in value:
            continue
        raw = value[key]
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise IntakeError(f"campaign.policy.{key} must be a non-negative integer")
        policy[key] = raw
    return policy
