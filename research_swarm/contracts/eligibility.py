"""Frozen-validator eligibility applied before compile.

Predicates copy ``research_swarm/shared_research_contract.py`` adopt/reject checks.
The frozen validator itself is not modified.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from ..prefixed_ids import safe_id
from .shared_v1 import ledger_event_hash

ADOPT_SUPPORT_KINDS = frozenset({"material", "corroborating"})
REJECT_SUPPORT_KINDS = frozenset({"material", "corroborating", "contradictory"})
ADOPT_NON_MATERIAL_REASON = "adopt_non_material_downgraded"
ADOPT_INCOMPLETE_REASON = "adopt_incomplete_evidence_downgraded"


@dataclass(frozen=True)
class EligibilityDecision:
    eligible: bool
    reason: str | None = None


def _source_kind(source: Mapping[str, Any] | None) -> str | None:
    if not isinstance(source, Mapping):
        return None
    kind = source.get("kind")
    return kind if isinstance(kind, str) else None


def _completeness_reason(packet: Mapping[str, Any]) -> str | None:
    if (
        packet.get("authority") == "none"
        or packet.get("temporal_state") == "historical_unknown"
        or packet.get("citation") is None
        or packet.get("retrieved") is not True
        or packet.get("source_says") is not True
        or packet.get("evidence_supports") is not True
    ):
        return "incomplete"
    return None


def packet_supports_adopt(
    packet: Mapping[str, Any], source: Mapping[str, Any] | None
) -> EligibilityDecision:
    kind = _source_kind(source)
    if kind not in ADOPT_SUPPORT_KINDS:
        return EligibilityDecision(False, "adopt_non_material")
    if not isinstance(source, Mapping) or source.get("access_state") != "retrieved":
        return EligibilityDecision(False, "inaccessible_source_used")
    if _completeness_reason(packet) is not None:
        return EligibilityDecision(False, "adopt_incomplete_evidence")
    return EligibilityDecision(True)


def packet_supports_reject(
    packet: Mapping[str, Any], source: Mapping[str, Any] | None
) -> EligibilityDecision:
    kind = _source_kind(source)
    if kind not in REJECT_SUPPORT_KINDS:
        return EligibilityDecision(False, "reject_non_material")
    if not isinstance(source, Mapping) or source.get("access_state") != "retrieved":
        return EligibilityDecision(False, "inaccessible_source_used")
    if _completeness_reason(packet) is not None:
        return EligibilityDecision(False, "reject_incomplete_evidence")
    return EligibilityDecision(True)


def apply_packet_eligibility(
    packet: dict[str, Any], source: Mapping[str, Any] | None
) -> EligibilityDecision | None:
    """Rewrite an ineligible adopt/reject packet to followup_required."""

    disposition = packet.get("disposition")
    if disposition == "adopt":
        decision = packet_supports_adopt(packet, source)
        if not decision.eligible:
            packet["disposition"] = "followup_required"
            if not packet.get("exact_gap"):
                packet["exact_gap"] = decision.reason
            return decision
        return decision
    if disposition == "reject":
        decision = packet_supports_reject(packet, source)
        if not decision.eligible:
            packet["disposition"] = "followup_required"
            if not packet.get("exact_gap"):
                packet["exact_gap"] = decision.reason
            return decision
        return decision
    return None


def _downgrade_reason(code: str | None) -> str:
    if code == "adopt_non_material":
        return ADOPT_NON_MATERIAL_REASON
    return ADOPT_INCOMPLETE_REASON


def _ensure_followup(
    claim_id: str,
    followups: list[dict[str, Any]],
    covered: set[str],
    claim: Mapping[str, Any],
    claim_packets: Collection[Mapping[str, Any]],
    reason: str,
) -> None:
    if claim_id in covered:
        return
    source_ids: list[str] = []
    evidence_ids: list[str] = []
    for packet in claim_packets:
        evidence_id = packet.get("evidence_id")
        if isinstance(evidence_id, str) and evidence_id:
            evidence_ids.append(evidence_id)
        source_id = packet.get("source_id")
        if isinstance(source_id, str) and source_id not in source_ids:
            source_ids.append(source_id)
    gap = (
        "The adopted disposition rests on evidence the frozen contract does not accept."
        if reason == ADOPT_NON_MATERIAL_REASON
        else "The adopted disposition rests on incomplete or historically unknown evidence."
    )
    followups.append(
        {
            "followup_id": safe_id("followup", f"eligibility:{claim_id}"),
            "claim_id": claim_id,
            "gap": gap,
            "exact_action": (
                "Retrieve and cite a material or corroborating source for "
                "this claim, or keep followup_required."
            ),
            "decision_change": (
                "A material or corroborating citation can restore the "
                "adopt disposition for this claim."
            ),
            "owner_branch_id": claim.get("owner_branch_id"),
            "state": "requested",
            "evidence_ids": evidence_ids,
            "source_ids": source_ids,
        }
    )
    covered.add(claim_id)


def rewrite_ledger_dependencies(
    ledger: list[dict[str, Any]],
    evidence: Collection[Mapping[str, Any]],
    sources_by_id: Mapping[str, Mapping[str, Any]],
    followups: list[dict[str, Any]],
    claims_by_id: Mapping[str, Mapping[str, Any]],
    *,
    remaining_evidence_ids: set[Any] | None = None,
) -> list[dict[str, Any]]:
    """Strip ineligible/omitted evidence_ids and downgrade unsupported adopt/reject."""

    packets_by_id = {
        str(packet["evidence_id"]): packet
        for packet in evidence
        if isinstance(packet, Mapping) and packet.get("evidence_id")
    }
    packets_by_claim: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for packet in evidence:
        if isinstance(packet, Mapping) and isinstance(packet.get("claim_id"), str):
            packets_by_claim[str(packet["claim_id"])].append(packet)
    events_by_claim: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in ledger:
        if isinstance(event, dict) and isinstance(event.get("claim_id"), str):
            events_by_claim[str(event["claim_id"])].append(event)
    remaining = (
        remaining_evidence_ids
        if remaining_evidence_ids is not None
        else set(packets_by_id)
    )
    covered = {
        str(item.get("claim_id"))
        for item in followups
        if isinstance(item, Mapping) and item.get("claim_id")
    }

    downgraded: list[dict[str, Any]] = []
    for claim_id, events in events_by_claim.items():
        first_rewritten: int | None = None
        latest_reason: str | None = None
        for position, event in enumerate(events):
            original_ids = list(event.get("evidence_ids") or [])
            present = [
                evidence_id
                for evidence_id in original_ids
                if evidence_id in remaining and str(evidence_id) in packets_by_id
            ]
            disposition = event.get("disposition")
            new_disposition = disposition
            new_ids = present
            event_reason: str | None = None
            if disposition == "adopt":
                kept: list[Any] = []
                supporting: list[Any] = []
                for evidence_id in present:
                    packet = packets_by_id[str(evidence_id)]
                    if packet.get("evidence_relation") == "supports":
                        source = sources_by_id.get(str(packet.get("source_id")))
                        decision = packet_supports_adopt(packet, source)
                        if decision.eligible:
                            supporting.append(evidence_id)
                            kept.append(evidence_id)
                        else:
                            event_reason = decision.reason
                    else:
                        kept.append(evidence_id)
                if supporting:
                    new_ids = kept
                else:
                    new_disposition = "followup_required"
                    new_ids = present
                    latest_reason = _downgrade_reason(event_reason)
            elif disposition == "reject":
                kept = []
                contradicting: list[Any] = []
                for evidence_id in present:
                    packet = packets_by_id[str(evidence_id)]
                    if packet.get("evidence_relation") == "contradicts":
                        source = sources_by_id.get(str(packet.get("source_id")))
                        decision = packet_supports_reject(packet, source)
                        if decision.eligible:
                            contradicting.append(evidence_id)
                            kept.append(evidence_id)
                        else:
                            event_reason = decision.reason
                    else:
                        kept.append(evidence_id)
                if contradicting:
                    new_ids = kept
                else:
                    new_disposition = "followup_required"
                    new_ids = present
            changed = new_disposition != disposition or list(new_ids) != original_ids
            if not changed:
                continue
            event["disposition"] = new_disposition
            event["evidence_ids"] = list(new_ids)
            if new_disposition == "followup_required" and disposition == "adopt":
                event["reason"] = (
                    "Adopt support binds evidence the frozen contract does not "
                    "accept; the representable subset marks the claim "
                    "followup_required."
                )
            if first_rewritten is None:
                first_rewritten = position
        if first_rewritten is None:
            continue
        for position in range(first_rewritten, len(events)):
            if position:
                events[position]["previous_event_hash"] = events[position - 1][
                    "event_hash"
                ]
            events[position]["event_hash"] = ledger_event_hash(events[position])
        latest = events[-1]
        any_followup = any(
            event.get("disposition") == "followup_required" for event in events
        )
        if latest.get("disposition") == "followup_required" and latest_reason is not None:
            downgraded.append({"claim_id": claim_id, "reason": latest_reason})
        if any_followup:
            _ensure_followup(
                claim_id,
                followups,
                covered,
                claims_by_id.get(claim_id) or {},
                packets_by_claim.get(claim_id) or [],
                latest_reason or ADOPT_NON_MATERIAL_REASON,
            )
    downgraded.sort(key=lambda row: str(row.get("claim_id") or ""))
    return downgraded
