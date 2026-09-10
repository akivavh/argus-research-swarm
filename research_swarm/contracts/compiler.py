"""Compile a completed dynamic run into frozen SharedResearchContract v1.2.0.

Budget blocks report observed usage and, for `authorized`, the sealed campaign
policy's max_physical_sessions when present, else `null` (undeclared).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Mapping
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..controller import (
    ControllerResult,
    apply_only_x_claim_followup,
    bind_discovered_via,
    resolve_registered_source_id,
)
from ..prefixed_ids import safe_id
from ..source_origin import annotate_source_origins
from .shared_v1 import (
    CONTRACT_VERSION,
    SharedResearchContract,
    ledger_event_hash,
    run_lane_v2_adapter,
)


class CompilationError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _attempt_budget(used: int, authorized: int | None) -> dict[str, Any]:
    return {
        "unit": "provider_attempts",
        "proposed": used,
        "authorized": authorized,
        "used": used,
    }


def _run_authorized_attempts(result: ControllerResult) -> int | None:
    campaign = result.request.get("campaign") if isinstance(result.request, Mapping) else None
    if not isinstance(campaign, Mapping):
        return None
    policy = campaign.get("policy")
    if not isinstance(policy, Mapping):
        return None
    raw = policy.get("max_physical_sessions")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        return None
    return raw


def _authorized_warning(authorized: int | None) -> str | None:
    if authorized is None:
        return (
            "budget.authorized is null: no provider-attempt authorization ceiling "
            "is declared for this run, so used-vs-authorized proves nothing here."
        )
    return None


def _is_worker_gap_followup(item: Mapping[str, Any]) -> bool:
    if item.get("kind") == "branch-proposal":
        return False
    if item.get("kind") == "worker-gap":
        return True
    if item.get("claim_id"):
        return False
    followup_id = str(item.get("followup_id") or "")
    return followup_id.startswith("followup:worker-gap:") or item.get("claim_id") is None


def _attempt_id_of(attempt: Any) -> str | None:
    if isinstance(attempt, Mapping):
        value = attempt.get("attempt_id")
        return value if isinstance(value, str) else None
    value = getattr(attempt, "attempt_id", None)
    return value if isinstance(value, str) else None


def _branch_id_of(attempt: Any) -> str | None:
    if isinstance(attempt, Mapping):
        value = attempt.get("branch_id")
        return value if isinstance(value, str) else None
    value = getattr(attempt, "branch_id", None)
    return value if isinstance(value, str) else None


def _worker_gap_attempt_id(
    item: Mapping[str, Any],
    attempts: Collection[Any],
) -> str | None:
    stamped = item.get("attempt_id")
    if isinstance(stamped, str) and stamped:
        return stamped
    followup_id = str(item.get("followup_id") or "")
    prefix = "followup:worker-gap:"
    rest = followup_id[len(prefix) :] if followup_id.startswith(prefix) else ""
    matched = [
        attempt_id
        for attempt in attempts
        if (attempt_id := _attempt_id_of(attempt))
        and rest
        and (rest == attempt_id or rest.startswith(f"{attempt_id}:"))
    ]
    if matched:
        return max(matched, key=len)
    owner = item.get("owner_branch_id")
    branch_attempts = [
        attempt_id
        for attempt in attempts
        if (attempt_id := _attempt_id_of(attempt))
        and _branch_id_of(attempt) == owner
    ]
    return branch_attempts[-1] if branch_attempts else None


def resolve_contract_source_id(
    source_id: str | None,
    registered_ids: Collection[str],
    source_aliases: Mapping[str, str],
    sources: Collection[Mapping[str, Any]] | None = None,
) -> str | None:
    """Resolve an evidence/follow-up source_id onto a registered node.

    Same-run ``source_aliases`` first (identical to parent rewrite). If the
    named id was replaced by a version node, ``version_of_source_id`` recovers
    that node. Unresolved ids are returned unchanged so the validator can
    fail closed on ``broken_source_reference``.
    """

    if not source_id:
        return source_id
    resolved = resolve_registered_source_id(
        registered_ids, source_aliases, source_id
    )
    if resolved is not None:
        return resolved
    if sources:
        for source in sources:
            if source.get("version_of_source_id") != source_id:
                continue
            candidate = source.get("source_id")
            if isinstance(candidate, str) and candidate in registered_ids:
                return candidate
    return source_id


def _source_id_resolves(
    source_id: object,
    registered_ids: Collection[str],
    source_aliases: Mapping[str, str],
    sources: Collection[Mapping[str, Any]] | None = None,
) -> str | None:
    """Return the registered node for ``source_id``, or None if it cannot bind."""

    if not isinstance(source_id, str) or not source_id:
        return None
    resolved = resolve_contract_source_id(
        source_id, registered_ids, source_aliases, sources
    )
    if isinstance(resolved, str) and resolved in registered_ids:
        return resolved
    return None


_MATERIAL_SOURCE_KINDS = frozenset({"material", "corroborating", "contradictory"})
_REFERENCE_SOURCE_KIND = "lead"
# The frozen contract accepts only these two kinds as support for ``adopt``.
_ADOPT_SUPPORT_SOURCE_KINDS = frozenset({"material", "corroborating"})
_ADOPT_NON_MATERIAL_REASON = "adopt_non_material_downgraded"


def _artifact_sha(source: Mapping[str, Any] | None) -> str | None:
    if not isinstance(source, Mapping):
        return None
    artifact = source.get("artifact_ref")
    if not isinstance(artifact, Mapping):
        return None
    digest = artifact.get("sha256")
    return digest if isinstance(digest, str) and digest else None


def _is_unretained_material(source: Mapping[str, Any]) -> bool:
    return (
        source.get("kind") in _MATERIAL_SOURCE_KINDS and _artifact_sha(source) is None
    )


def _retype_or_drop_unretained_material(
    sources: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    """Re-type inherited material nodes without artifacts; omit the rest.

    A continuation copies parent sources as ``declaration_kind: prior_source``
    with the parent's ``kind`` and no child artifact. Frozen compile then
    raises ``material_source_invalid`` before packet prune. Inherited nodes
    stay on the subset as ``lead`` (reference) with the same id. This-run
    material without a retained artifact is dropped with
    ``material_source_unretained``.
    """

    kept: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    unretained_ids: set[str] = set()
    dropped_ids: set[str] = set()
    for item in sources:
        source_id = item.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            kept.append(item)
            continue
        if not _is_unretained_material(item):
            kept.append(item)
            continue
        unretained_ids.add(source_id)
        if item.get("declaration_kind") == "prior_source":
            rewritten = dict(item)
            rewritten["kind"] = _REFERENCE_SOURCE_KIND
            kept.append(rewritten)
            continue
        dropped_ids.add(source_id)
        omitted.append(
            {"source_id": source_id, "reason": "material_source_unretained"}
        )
    if dropped_ids:
        for item in kept:
            parent = item.get("parent_source_id")
            if parent in dropped_ids:
                item["parent_source_id"] = None
            version_of = item.get("version_of_source_id")
            if version_of in dropped_ids:
                item["version_of_source_id"] = None
    omitted.sort(key=lambda row: str(row.get("source_id") or ""))
    return kept, omitted, unretained_ids


def _cited_artifact_sha(packet: Mapping[str, Any]) -> str | None:
    citation = packet.get("citation")
    if not isinstance(citation, Mapping):
        return None
    digest = citation.get("artifact_sha256")
    return digest if isinstance(digest, str) and digest else None


def _source_family_ids(
    start: str,
    sources: Collection[Mapping[str, Any]],
    aliases: Mapping[str, str],
    registered_ids: Collection[str],
) -> list[str]:
    """Registered nodes reachable via aliases or ``version_of_source_id``."""

    neighbors: dict[str, set[str]] = defaultdict(set)

    def link(left: str, right: str) -> None:
        if left and right and left != right:
            neighbors[left].add(right)
            neighbors[right].add(left)

    for source_id, target in aliases.items():
        if isinstance(source_id, str) and isinstance(target, str):
            link(source_id, target)
    for source in sources:
        source_id = source.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            continue
        parent = source.get("version_of_source_id")
        if isinstance(parent, str) and parent:
            link(source_id, parent)
    seen: set[str] = set()
    stack = [start]
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(neighbors.get(current, ()))
    family = sorted(item for item in seen if item in registered_ids)
    if start in family:
        family.remove(start)
        family.insert(0, start)
    return family


def _bind_packet_source(
    packet: Mapping[str, Any],
    registered_ids: Collection[str],
    source_aliases: Mapping[str, str],
    sources: Collection[Mapping[str, Any]],
    sources_by_id: Mapping[str, Mapping[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    """Bind a packet onto a registered source with a matching artifact.

    Returns ``(bound_source_id, rebound_from, omit_reason)``. Uses the same
    alias / ``version_of`` resolution as ``_source_id_resolves``; a cited sha
    that belongs to a drift version re-binds onto that node.
    """

    raw_id = packet.get("source_id")
    if not isinstance(raw_id, str) or not raw_id:
        return None, None, "unbound"
    start = _source_id_resolves(
        raw_id, registered_ids, source_aliases, sources
    )
    if start is None:
        return None, None, "unknown_source"
    citation = packet.get("citation")
    cited = _cited_artifact_sha(packet)
    if not isinstance(citation, Mapping):
        return start, None, None
    if cited is None:
        return None, None, "citation_artifact_mismatch"
    family = _source_family_ids(start, sources, source_aliases, registered_ids)
    matching = [
        source_id
        for source_id in family
        if _artifact_sha(sources_by_id.get(source_id)) == cited
    ]
    if not matching:
        matching = sorted(
            source_id
            for source_id in registered_ids
            if _artifact_sha(sources_by_id.get(source_id)) == cited
        )
    if not matching:
        return None, None, "citation_artifact_mismatch"
    chosen = matching[0]
    rebound_from = start if chosen != start else None
    return chosen, rebound_from, None


def _omission_record(
    omitted_claims: Collection[str],
    omitted_packets: Collection[Mapping[str, Any]],
    rebound_packets: Collection[Mapping[str, Any]] | None = None,
    omitted_sources: Collection[Mapping[str, Any]] | None = None,
    downgraded_claims: Collection[Mapping[str, Any]] | None = None,
) -> dict[str, list[Any]]:
    packets = []
    for row in omitted_packets:
        item: dict[str, Any] = {
            "evidence_id": row.get("evidence_id"),
            "claim_id": row.get("claim_id"),
            "source_id": row.get("source_id"),
        }
        if row.get("reason"):
            item["reason"] = row.get("reason")
        if row.get("followup_id"):
            item["followup_id"] = row.get("followup_id")
        packets.append(item)
    packets.sort(
        key=lambda row: (
            str(row.get("reason") or ""),
            str(row.get("evidence_id") or ""),
            str(row.get("followup_id") or ""),
            str(row.get("claim_id") or ""),
        )
    )
    rebound = [
        {
            "evidence_id": row.get("evidence_id"),
            "claim_id": row.get("claim_id"),
            "source_id": row.get("source_id"),
            "rebound_source_id": row.get("rebound_source_id"),
        }
        for row in rebound_packets or []
    ]
    rebound.sort(
        key=lambda row: (
            str(row.get("evidence_id") or ""),
            str(row.get("claim_id") or ""),
        )
    )
    sources = [
        {
            "source_id": row.get("source_id"),
            "reason": row.get("reason") or "material_source_unretained",
        }
        for row in omitted_sources or []
        if row.get("source_id")
    ]
    sources.sort(key=lambda row: str(row.get("source_id") or ""))
    downgraded = [
        {
            "claim_id": row.get("claim_id"),
            "reason": row.get("reason") or _ADOPT_NON_MATERIAL_REASON,
        }
        for row in downgraded_claims or []
        if row.get("claim_id")
    ]
    downgraded.sort(key=lambda row: str(row.get("claim_id") or ""))
    return {
        "omitted_claims": sorted(omitted_claims),
        "omitted_packets": packets,
        "omitted_sources": sources,
        "rebound_packets": rebound,
        "downgraded_claims": downgraded,
    }


def _rewrite_packet_source_ids(
    packet: dict[str, Any],
    registered_ids: Collection[str],
    source_aliases: Mapping[str, str],
    sources: Collection[Mapping[str, Any]],
) -> None:
    source_id = packet.get("source_id")
    if isinstance(source_id, str):
        packet["source_id"] = resolve_contract_source_id(
            source_id, registered_ids, source_aliases, sources
        )
    citation = packet.get("citation")
    if isinstance(citation, dict) and isinstance(packet.get("source_id"), str):
        citation["source_id"] = packet["source_id"]
    counter = packet.get("counterevidence_source_ids")
    if isinstance(counter, list):
        packet["counterevidence_source_ids"] = [
            resolve_contract_source_id(
                value, registered_ids, source_aliases, sources
            )
            if isinstance(value, str)
            else value
            for value in counter
        ]


def _downgrade_adopt_on_non_material(
    ledger: list[dict[str, Any]],
    evidence: Collection[Mapping[str, Any]],
    followups: list[dict[str, Any]],
    claims_by_id: Mapping[str, Mapping[str, Any]],
    sources_by_id: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Mark ``adopt`` unrepresentable when its support is not material.

    The frozen contract accepts only ``material`` / ``corroborating`` support
    for ``adopt``; a lead, signal, echo or contradictory node under an adopted
    claim raises ``adopt_non_material`` at compile time, and the schema checks
    every ledger event, not only the latest one. The claim and its packets stay
    on the subset: each violating event is re-marked ``followup_required`` in
    place (a new revision carrying the same packets would raise
    ``revision_without_new_evidence``), the claim's hash chain is re-linked
    from the first rewritten event on, and the claim receives the explicit
    follow-up the frozen contract demands for that disposition.
    """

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
    covered = {
        str(item.get("claim_id"))
        for item in followups
        if isinstance(item, Mapping) and item.get("claim_id")
    }

    def adopt_is_representable(event: Mapping[str, Any]) -> bool:
        supporting = [
            packet
            for evidence_id in event.get("evidence_ids") or []
            if (packet := packets_by_id.get(str(evidence_id))) is not None
            and packet.get("evidence_relation") == "supports"
        ]
        if not supporting:
            return True
        return all(
            (sources_by_id.get(str(packet.get("source_id"))) or {}).get("kind")
            in _ADOPT_SUPPORT_SOURCE_KINDS
            for packet in supporting
        )

    downgraded: list[dict[str, Any]] = []
    for claim_id, events in events_by_claim.items():
        first_rewritten: int | None = None
        for position, event in enumerate(events):
            if event.get("disposition") != "adopt":
                continue
            if adopt_is_representable(event):
                continue
            event["disposition"] = "followup_required"
            event["reason"] = (
                "Adopt support binds a source the frozen contract does not "
                "accept as material; the representable subset marks the claim "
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
        downgraded.append(
            {"claim_id": claim_id, "reason": _ADOPT_NON_MATERIAL_REASON}
        )
        if claim_id in covered:
            continue
        claim = claims_by_id.get(claim_id) or {}
        claim_packets = packets_by_claim.get(claim_id) or []
        source_ids: list[str] = []
        for packet in claim_packets:
            source_id = packet.get("source_id")
            if isinstance(source_id, str) and source_id not in source_ids:
                source_ids.append(source_id)
        followups.append(
            {
                "followup_id": safe_id("followup", f"adopt-non-material:{claim_id}"),
                "claim_id": claim_id,
                "gap": (
                    "The adopted disposition rests on evidence bound to a "
                    "non-material source kind."
                ),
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
                "evidence_ids": [
                    str(packet["evidence_id"])
                    for packet in claim_packets
                    if packet.get("evidence_id")
                ],
                "source_ids": source_ids,
            }
        )
        covered.add(claim_id)
    downgraded.sort(key=lambda row: str(row.get("claim_id") or ""))
    return downgraded


def client_selected_representable_result(
    controller_result: ControllerResult,
) -> tuple[ControllerResult | None, dict[str, list[Any]]]:
    """Build a compile copy that drops packets the frozen contract cannot stamp.

    Inventing a source_id is lying. The original ledger stays intact; this copy
    enforces one invariant before compile: every remaining packet binds a
    registered source whose retained artifact matches ``citation.artifact_sha256``
    when a citation is present, and whose ``scope`` / ``authority`` equal that
    source; every remaining follow-up references a remaining claim or is a
    worker-gap; every remaining source-graph node that is material has a
    retained artifact in this run. Packets that violate it are omitted with
    ``reason`` ``unbound``, ``unknown_source``, ``citation_artifact_mismatch``,
    or ``material_source_unretained``. A packet whose cited sha belongs to an
    alias or drift version is re-bound onto that node. Stale ``scope`` /
    ``authority`` are copied from the bound source so the subset cannot raise
    ``evidence_scope_mismatch``. A material node without a retained artifact
    is re-typed to ``lead`` when it is an inherited ``prior_source`` (lineage
    to the parent run stays), or omitted with ``material_source_unretained``
    together with packets that cite it. Follow-ups of omitted claims are
    listed as ``orphan_followup``. COMPLETED attempts with no source packet
    are excluded from the copy the same way — one empty attempt must not abort
    the stamp for siblings that did retrieve. FAILED attempts stay on the
    original ledger and are omitted here. parent_claim_id that pointed at an
    omitted claim is cleared, not invented. If nothing remainable is
    contract-ready, return None and keep the ADR-0036 fallback.
    """

    payload = deepcopy(controller_result.to_dict())
    evidence = [
        dict(item)
        for item in payload.get("evidence") or []
        if isinstance(item, Mapping)
    ]
    original_claim_ids = [
        str(claim.get("claim_id"))
        for claim in payload.get("claims") or []
        if isinstance(claim, Mapping) and claim.get("claim_id")
    ]
    rewrite_aliases = payload.get("source_aliases")
    if not isinstance(rewrite_aliases, Mapping):
        rewrite_aliases = {}
    rewrite_sources = [
        dict(item)
        for item in payload.get("sources") or []
        if isinstance(item, Mapping)
    ]
    rewrite_sources, omitted_source_rows, unretained_ids = (
        _retype_or_drop_unretained_material(rewrite_sources)
    )
    registered_source_ids = {
        str(item.get("source_id"))
        for item in rewrite_sources
        if item.get("source_id")
    }
    sources_by_id = {
        str(item["source_id"]): item
        for item in rewrite_sources
        if item.get("source_id")
    }
    bind_reason: dict[str, str] = {}
    bind_choice: dict[str, tuple[str, str | None]] = {}

    def packet_bound(packet: Mapping[str, Any]) -> bool:
        evidence_id = packet.get("evidence_id")
        if not isinstance(evidence_id, str):
            return False
        if evidence_id in bind_choice:
            return True
        if evidence_id in bind_reason:
            return False
        raw_id = packet.get("source_id")
        aliased = rewrite_aliases.get(raw_id) if isinstance(raw_id, str) else None
        resolved = (
            _source_id_resolves(
                raw_id, registered_source_ids, rewrite_aliases, rewrite_sources
            )
            if isinstance(raw_id, str)
            else None
        )
        if (
            resolved in unretained_ids
            or (isinstance(raw_id, str) and raw_id in unretained_ids)
            or (isinstance(aliased, str) and aliased in unretained_ids)
        ):
            bind_reason[evidence_id] = "material_source_unretained"
            return False
        bound_id, rebound_from, reason = _bind_packet_source(
            packet,
            registered_source_ids,
            rewrite_aliases,
            rewrite_sources,
            sources_by_id,
        )
        if bound_id is None:
            bind_reason[evidence_id] = reason or "unbound"
            return False
        bind_choice[evidence_id] = (bound_id, rebound_from)
        return True

    packets_by_claim: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for packet in evidence:
        claim_id = packet.get("claim_id")
        if isinstance(claim_id, str):
            packets_by_claim[claim_id].append(packet)
    drop_claims: set[str] = set()
    for claim_id, packets in packets_by_claim.items():
        if not any(packet_bound(packet) for packet in packets):
            drop_claims.add(claim_id)
    latest_by_claim: dict[str, dict[str, Any]] = {}
    for event in payload.get("ledger_revisions") or []:
        if not isinstance(event, Mapping):
            continue
        claim_id = event.get("claim_id")
        if isinstance(claim_id, str):
            latest_by_claim[claim_id] = dict(event)
    followup_ids = {
        str(item.get("claim_id"))
        for item in payload.get("followups") or []
        if isinstance(item, Mapping) and item.get("claim_id")
    }
    for claim_id, event in latest_by_claim.items():
        if event.get("disposition") == "followup_required" and claim_id not in followup_ids:
            drop_claims.add(claim_id)
    remaining_claims = [
        dict(claim)
        for claim in payload.get("claims") or []
        if isinstance(claim, Mapping) and claim.get("claim_id") not in drop_claims
    ]
    remaining_ids = {str(claim.get("claim_id")) for claim in remaining_claims}
    remaining_evidence = [
        packet
        for packet in evidence
        if packet.get("claim_id") in remaining_ids and packet_bound(packet)
    ]
    evidence_claim_ids = {str(packet.get("claim_id")) for packet in remaining_evidence}
    remaining_claims = [
        claim for claim in remaining_claims if claim.get("claim_id") in evidence_claim_ids
    ]
    remaining_ids = {str(claim.get("claim_id")) for claim in remaining_claims}
    remaining_ledger = [
        dict(event)
        for event in payload.get("ledger_revisions") or []
        if isinstance(event, Mapping) and event.get("claim_id") in remaining_ids
    ]
    claims_with_ledger = {str(event.get("claim_id")) for event in remaining_ledger}
    remaining_claims = [
        claim for claim in remaining_claims if claim.get("claim_id") in claims_with_ledger
    ]
    remaining_ids = {str(claim.get("claim_id")) for claim in remaining_claims}
    remaining_evidence = [
        packet for packet in remaining_evidence if packet.get("claim_id") in remaining_ids
    ]
    remaining_followups = [
        dict(item)
        for item in payload.get("followups") or []
        if isinstance(item, Mapping)
        and (
            item.get("claim_id") in remaining_ids
            or (not item.get("claim_id") and _is_worker_gap_followup(item))
        )
    ]
    bound_evidence: list[dict[str, Any]] = []
    rebound_packets: list[dict[str, Any]] = []
    for packet in remaining_evidence:
        evidence_id = packet.get("evidence_id")
        choice = bind_choice.get(evidence_id) if isinstance(evidence_id, str) else None
        if choice is None:
            continue
        bound_id, rebound_from = choice
        if rebound_from is not None:
            rebound_packets.append(
                {
                    "evidence_id": packet.get("evidence_id"),
                    "claim_id": packet.get("claim_id"),
                    "source_id": packet.get("source_id"),
                    "rebound_source_id": bound_id,
                }
            )
        packet["source_id"] = bound_id
        _rewrite_packet_source_ids(
            packet, registered_source_ids, rewrite_aliases, rewrite_sources
        )
        if packet.get("source_id") not in registered_source_ids:
            if isinstance(evidence_id, str):
                bind_reason[evidence_id] = "unknown_source"
            continue
        cited = _cited_artifact_sha(packet)
        source = sources_by_id.get(str(packet.get("source_id")))
        if cited is not None and _artifact_sha(source) != cited:
            if isinstance(evidence_id, str):
                bind_reason[evidence_id] = "citation_artifact_mismatch"
            continue
        if isinstance(source, Mapping):
            packet["scope"] = source.get("scope")
            packet["authority"] = source.get("authority")
        counter = packet.get("counterevidence_source_ids")
        if isinstance(counter, list):
            packet["counterevidence_source_ids"] = [
                value
                for value in counter
                if isinstance(value, str) and value in registered_source_ids
            ]
        bound_evidence.append(packet)
    remaining_evidence = bound_evidence
    evidence_claim_ids = {str(packet.get("claim_id")) for packet in remaining_evidence}
    remaining_claims = [
        claim for claim in remaining_claims if claim.get("claim_id") in evidence_claim_ids
    ]
    remaining_ids = {str(claim.get("claim_id")) for claim in remaining_claims}
    remaining_evidence = [
        packet for packet in remaining_evidence if packet.get("claim_id") in remaining_ids
    ]
    remaining_ledger = [
        event
        for event in remaining_ledger
        if event.get("claim_id") in remaining_ids
    ]
    remaining_followups = [
        item
        for item in remaining_followups
        if item.get("claim_id") in remaining_ids
        or (not item.get("claim_id") and _is_worker_gap_followup(item))
    ]
    downgraded_claim_rows = _downgrade_adopt_on_non_material(
        remaining_ledger,
        remaining_evidence,
        remaining_followups,
        {str(claim.get("claim_id")): claim for claim in remaining_claims},
        sources_by_id,
    )
    remaining_evidence_ids = {
        packet.get("evidence_id") for packet in remaining_evidence
    }
    remaining_followup_ids = {
        item.get("followup_id") for item in remaining_followups
    }
    omitted_packet_rows: list[dict[str, Any]] = []
    for packet in evidence:
        if packet.get("evidence_id") in remaining_evidence_ids:
            continue
        evidence_id = packet.get("evidence_id")
        omitted_packet_rows.append(
            {
                "evidence_id": evidence_id,
                "claim_id": packet.get("claim_id"),
                "source_id": packet.get("source_id"),
                "reason": bind_reason.get(
                    evidence_id if isinstance(evidence_id, str) else "",
                    "unbound" if packet.get("source_id") is None else "unknown_source",
                ),
            }
        )
    for item in payload.get("followups") or []:
        if not isinstance(item, Mapping):
            continue
        followup_id = item.get("followup_id")
        if followup_id in remaining_followup_ids:
            continue
        if not item.get("claim_id") and _is_worker_gap_followup(item):
            continue
        omitted_packet_rows.append(
            {
                "evidence_id": None,
                "claim_id": item.get("claim_id"),
                "source_id": None,
                "followup_id": followup_id,
                "reason": "orphan_followup",
            }
        )
    omitted = _omission_record(
        [
            claim_id
            for claim_id in original_claim_ids
            if claim_id not in remaining_ids
        ],
        omitted_packet_rows,
        [
            row
            for row in rebound_packets
            if row.get("evidence_id") in remaining_evidence_ids
        ],
        omitted_source_rows,
        downgraded_claim_rows,
    )
    for item in remaining_followups:
        item["source_ids"] = [
            resolved
            for value in item.get("source_ids") or []
            if isinstance(value, str)
            and (
                resolved := _source_id_resolves(
                    value, registered_source_ids, rewrite_aliases, rewrite_sources
                )
            )
        ]
    for claim in remaining_claims:
        parent = claim.get("parent_claim_id")
        if isinstance(parent, str) and parent not in remaining_ids:
            claim["parent_claim_id"] = None
    payload["claims"] = remaining_claims
    payload["evidence"] = remaining_evidence
    payload["ledger_revisions"] = remaining_ledger
    payload["followups"] = remaining_followups
    payload["sources"] = rewrite_sources
    warnings = payload.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
    for row in downgraded_claim_rows:
        warnings.append(
            f"{_ADOPT_NON_MATERIAL_REASON}: claim {row['claim_id']} was adopted "
            "on non-material support; the representable subset marks it "
            "followup_required."
        )
    payload["warnings"] = warnings
    outputs = payload.get("attempt_outputs")
    if not isinstance(outputs, dict):
        outputs = {}
    drop_attempt_ids: set[str] = set()
    source_ids = {
        str(item.get("source_id"))
        for item in payload.get("sources") or []
        if isinstance(item, Mapping) and item.get("source_id")
    }
    aliases = payload.get("source_aliases")
    if not isinstance(aliases, Mapping):
        aliases = {}
    for attempt in payload.get("attempts") or []:
        if not isinstance(attempt, dict):
            continue
        attempt_id = attempt.get("attempt_id")
        if not isinstance(attempt_id, str):
            continue
        output = outputs.get(attempt_id) or {}
        if attempt.get("status") != "COMPLETED":
            drop_attempt_ids.add(attempt_id)
            continue
        emitted = output.get("sources") if isinstance(output, Mapping) else None
        if not emitted:
            drop_attempt_ids.add(attempt_id)
            continue
        bound = False
        for item in emitted:
            if not isinstance(item, Mapping):
                continue
            emitted_id = item.get("source_id")
            if not isinstance(emitted_id, str):
                continue
            aliased = aliases.get(emitted_id)
            if emitted_id in source_ids or (
                isinstance(aliased, str) and aliased in source_ids
            ):
                bound = True
                break
        if not bound:
            drop_attempt_ids.add(attempt_id)
    payload["attempts"] = [
        attempt
        for attempt in payload.get("attempts") or []
        if not isinstance(attempt, dict)
        or attempt.get("attempt_id") not in drop_attempt_ids
    ]
    for attempt_id in drop_attempt_ids:
        outputs.pop(attempt_id, None)
        staged = payload.get("staged_results")
        if isinstance(staged, dict):
            staged.pop(attempt_id, None)
    payload["attempt_outputs"] = outputs
    payload["profile_selections"] = [
        dict(row)
        for row in payload.get("profile_selections") or []
        if isinstance(row, Mapping) and row.get("attempt_id") not in drop_attempt_ids
    ]
    try:
        subset = ControllerResult.from_sealed_payload(payload)
    except (TypeError, ValueError, KeyError):
        return None, omitted
    if not subset.contract_ready:
        return None, omitted
    return subset, omitted


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _frozen_mode(mode: str) -> str:
    return {
        "SINGLE": "SINGLE",
        "BATCH": "HOMOGENEOUS_BATCHES",
        "BATCHES": "HOMOGENEOUS_BATCHES",
        "PANEL": "ADAPTIVE_PROFESSIONAL_PANEL",
    }[mode]


def _composition_kind(mode: str, *, principal: bool, professional: bool = False) -> str:
    if principal:
        return "principal"
    if mode in {"BATCH", "BATCHES"}:
        return "batch"
    if mode == "PANEL" and professional:
        return "professional"
    if mode == "PANEL":
        # The frozen contract predates qualified profile provenance. ``scout``
        # is its only honest non-professional PANEL lane kind.
        return "scout"
    # SINGLE can pursue several logical branches sequentially in the same
    # physical Grok session.  Those branches are scouts, not professional
    # identities merely because the frozen contract needs a composition row.
    return "scout"


def _lane_adapter_audits(result: ControllerResult) -> list[dict[str, Any]]:
    """Normalize every completed worker attempt across the pinned adapter."""

    audits: list[dict[str, Any]] = []
    attempt_index = {attempt.attempt_id: attempt for attempt in result.attempts}
    source_index = {source["source_id"]: source for source in result.sources}
    claim_index = {claim["claim_id"]: claim for claim in result.claims}
    evidence_index = {
        (item["claim_id"], item.get("source_id")): item for item in result.evidence
    }
    for attempt_id, output in result.attempt_outputs.items():
        attempt = attempt_index.get(attempt_id)
        if attempt is None or attempt.status != "COMPLETED":
            continue
        if not output.get("sources"):
            raise CompilationError(
                "LANE_ADAPTER_ATTEMPT_EMPTY",
                f"completed attempt {attempt_id} has no source packet representable by the frozen adapter",
            )
        packets = []
        for emitted in output["sources"]:
            emitted_source_id = emitted["source_id"]
            canonical_source_id = result.source_aliases.get(
                emitted_source_id, emitted_source_id
            )
            source = source_index.get(canonical_source_id)
            if source is None:
                continue
            related_claim = next(
                (
                    claim
                    for claim in output.get("claims", [])
                    if claim.get("source_id") == emitted_source_id
                ),
                None,
            )
            claim = claim_index.get(related_claim["claim_id"]) if related_claim else None
            evidence = (
                evidence_index.get((claim["claim_id"], canonical_source_id))
                if claim
                else None
            )
            packets.append(_lane_packet(source, claim, evidence))
        if not packets:
            raise CompilationError(
                "LANE_ADAPTER_ATTEMPT_UNBOUND",
                f"completed attempt {attempt_id} sources cannot be bound to the controller graph",
            )
        payload = {
            "run_id": result.run_id,
            "board_id": f"dynamic:{result.run_id}",
            "task_id": f"adapter-task:{attempt_id}",
            "parent_task_id": f"task:{result.run_id}",
            "agent_id": attempt.worker_id or "dynamic-controller",
            "surface": "source-first-dynamic",
            "quota_requested": len(packets),
            "source_packets": packets,
            "patterns": [],
            "warnings": [],
            "recommended_next_queries": [],
            "coverage_assessment": {
                "met_quota": True,
                "coverage_notes": "All sources emitted by this completed attempt crossed the pinned adapter.",
                "best_sources": [packet["source_id"] for packet in packets],
            },
        }
        audit = run_lane_v2_adapter(payload)["audit"]
        audits.append(audit)
    if not audits:
        raise CompilationError(
            "LANE_ADAPTER_AUDIT_MISSING",
            "no completed attempt with sources can cross the frozen lane adapter",
        )
    return audits


def _lane_packet(
    source: Mapping[str, Any],
    claim: Mapping[str, Any] | None,
    evidence: Mapping[str, Any] | None,
) -> dict[str, Any]:
    source_type = "other"
    url = source.get("url") or ""
    if "x.com/" in url or "twitter.com/" in url:
        source_type = "x"
    elif "reddit.com/" in url:
        source_type = "reddit"
    elif "youtube.com/" in url:
        source_type = "youtube"
    elif source["kind"] == "material":
        source_type = "docs"
    return {
                "source_id": source["source_id"],
                "title": source.get("title") or source["source_id"],
                "url": source.get("url"),
                "source_type": source_type,
                "author_or_org": source.get("publisher", ""),
                "date_or_version": source.get("observed_at", "unknown"),
                "claim": claim["text"] if claim else (source.get("title") or source["source_id"]),
                "evidence_quote_or_observation": (
                    ((evidence or {}).get("citation") or {}).get("quote")
                    or (evidence or {}).get("exact_gap")
                    or "Dynamic source observation."
                ),
                "why_it_matters": "This observation is part of the dynamic source lineage.",
                "implementation_idea": "Adjudicate only after host retention and citation validation.",
                "license_or_safety_notes": "Clean-room dynamic runtime output.",
                "confidence": "high" if (evidence or {}).get("citation") else "low",
                "verification_status": "verified" if (evidence or {}).get("citation") else "needs_manual_check",
                "primary_confirmation_url": None,
                "primary_confirmation_source_type": None,
                "primary_confirmation_observation": None,
                "primary_confirmation_quote_proposal": None,
                "primary_confirmation_locator": None,
                "claim_scope": (
                    "about_the_post" if source["scope"] == "about_the_post" else "about_the_world"
                ),
                "claim_scope_reason": "Scope is preserved from the host-validated source graph.",
                "actionability_status": (
                    "actionable_with_primary_confirmation"
                    if (evidence or {}).get("citation")
                    else "signal_only_needs_primary_confirmation"
                ),
    }


def _contract_parent_source_id(
    source: Mapping[str, Any],
    source_ids: Collection[str],
    source_aliases: Mapping[str, str],
) -> str | None:
    """Keep a dangling parent only when no same-run registered alias exists."""

    parent = source.get("parent_source_id")
    if not parent:
        return None
    resolved = resolve_registered_source_id(source_ids, source_aliases, parent)
    return resolved if resolved is not None else parent


def compile_shared_contract(
    result: ControllerResult | Mapping[str, Any],
    *,
    artifact_root: Path,
    verify_artifacts: bool = True,
) -> SharedResearchContract:
    """Compile and validate; blocked, empty or lossy runs fail closed."""

    if not isinstance(result, ControllerResult):
        result = ControllerResult.from_sealed_payload(result)
    run_authorized = _run_authorized_attempts(result)
    annotate_source_origins(result.sources)
    bind_discovered_via(result.sources, result.source_aliases, result.journal_events)
    apply_only_x_claim_followup(result)
    if not result.contract_ready:
        raise CompilationError(
            "RUN_NOT_CONTRACT_READY",
            "only completed runs with branches, sources, claims and evidence can be compiled",
        )
    if any(item.get("source_id") is None for item in result.evidence):
        raise CompilationError(
            "UNBOUND_CLAIM_NOT_REPRESENTABLE",
            "the frozen contract requires every evidence packet to bind a source",
        )

    branch_ids = {branch.branch_id for branch in result.branches}
    source_ids = {source["source_id"] for source in result.sources}
    claim_ids = {claim["claim_id"] for claim in result.claims}
    evidence_ids = {item["evidence_id"] for item in result.evidence}
    if len(branch_ids) != len(result.branches):
        raise CompilationError("DUPLICATE_BRANCH_ID", "branch IDs must be unique")
    if len(source_ids) != len(result.sources):
        raise CompilationError("DUPLICATE_SOURCE_ID", "source IDs must be unique")
    if len(claim_ids) != len(result.claims):
        raise CompilationError("DUPLICATE_CLAIM_ID", "claim IDs must be unique")
    if len(evidence_ids) != len(result.evidence):
        raise CompilationError("DUPLICATE_EVIDENCE_ID", "evidence IDs must be unique")

    attempt_count = len(result.attempts)
    root_task_id = f"task:{result.run_id}"
    lane_by_branch = {branch.branch_id: branch.branch_id for branch in result.branches}
    frozen_mode = _frozen_mode(result.route_mode)
    composition: list[dict[str, Any]] = []
    lanes: list[dict[str, Any]] = []
    claims_by_branch: dict[str, list[str]] = defaultdict(list)
    sources_by_branch: dict[str, list[str]] = defaultdict(list)
    for claim in result.claims:
        claims_by_branch[claim["owner_branch_id"]].append(claim["claim_id"])
    for source in result.sources:
        sources_by_branch[source["branch_id"]].append(source["source_id"])

    for position, branch in enumerate(result.branches):
        lane_id = lane_by_branch[branch.branch_id]
        # Runtime branches retain their full recursive lineage in the journal.
        # The frozen contract forbids scout→scout ownership, so its composition
        # projection keeps logical scouts as siblings of the principal instead
        # of falsely promoting them to professional lanes.
        parent_lane_id = (
            None
            if position == 0
            else lane_by_branch[result.branches[0].branch_id]
        )
        branch_attempts = [
            attempt for attempt in result.attempts if attempt.branch_id == branch.branch_id
        ]
        professional = any(attempt.role == "professional" for attempt in branch_attempts)
        kind = _composition_kind(
            result.route_mode,
            principal=position == 0,
            professional=professional,
        )
        composition.append(
            {
                "lane_id": lane_id,
                "kind": kind,
                "capability": branch.capability,
                "mission": branch.objective,
                "parent_lane_id": parent_lane_id,
            }
        )
        used = sum(attempt.branch_id == branch.branch_id for attempt in result.attempts)
        owned_sources = sources_by_branch[branch.branch_id] or [
            source_id for source_id in branch.source_ids if source_id in source_ids
        ]
        owned_claims = claims_by_branch[branch.branch_id] or [
            claim["claim_id"] for claim in result.claims
        ]
        best_sources = [
            source_id
            for source_id in owned_sources
            if next(item for item in result.sources if item["source_id"] == source_id)["kind"]
            in {"material", "corroborating", "contradictory"}
        ]
        lanes.append(
            {
                "lane_id": lane_id,
                "task_id": f"lane-task:{position + 1}:{result.run_id}",
                "parent_task_id": root_task_id,
                "owner_lane_id": lane_id,
                "exchange_kind": "scout" if kind == "scout" else "lane",
                "parent_lane_id": parent_lane_id,
                "capability": branch.capability,
                "mission": branch.objective,
                "budget": _attempt_budget(used, run_authorized),
                "request": {
                    "claim_ids": owned_claims,
                    "source_leads": [
                        source_id for source_id in branch.source_ids if source_id in source_ids
                    ],
                },
                "response": {
                    "source_ids": owned_sources,
                    "warnings": (
                        [
                            "Generic PANEL lane: no compatible QUALIFIED/PREFERRED specialist profile was selected."
                        ]
                        if result.route_mode == "PANEL"
                        and position != 0
                        and not professional
                        else []
                    ),
                    "recommended_next_queries": [
                        item["exact_action"]
                        for item in result.followups
                        if item["owner_branch_id"] == branch.branch_id
                    ],
                    "coverage": {
                        "met": branch.status in {"MERGED", "STOPPED"},
                        "notes": branch.rationale or "Host-promoted dynamic branch.",
                        "best_source_ids": best_sources,
                    },
                    "expansion_request": (
                        {
                            "reason": branch.why_non_substitutable,
                            "proposed_mission": branch.objective,
                        }
                        if branch.why_non_substitutable
                        else None
                    ),
                },
            }
        )

    contract_claims = [
        {
            "claim_id": claim["claim_id"],
            "parent_claim_id": claim["parent_claim_id"],
            "text": claim["text"],
            "claim_type": claim["claim_type"],
            "is_atomic": True,
            "temporal_scope": claim["temporal_scope"],
            "owner_lane_id": lane_by_branch[claim["owner_branch_id"]],
        }
        for claim in result.claims
    ]
    contract_sources = [
        {
            "source_id": source["source_id"],
            "parent_source_id": _contract_parent_source_id(
                source, source_ids, result.source_aliases
            ),
            "kind": source["kind"],
            "url": source["url"],
            "locator": None,
            "access_state": source["access_state"],
            "artifact_ref": deepcopy(source["artifact_ref"]),
            "publisher": source["publisher"],
            "authority": source["authority"],
            "scope": source["scope"],
            "observed_at": source["observed_at"],
            "exact_gap": source["exact_gap"],
        }
        for source in result.sources
    ]
    contract_evidence = []
    for evidence in result.evidence:
        packet = {
            key: deepcopy(evidence[key])
            for key in (
                "evidence_id",
                "claim_id",
                "source_id",
                "evidence_relation",
                "authority",
                "scope",
                "temporal_state",
                "retrieved",
                "source_says",
                "evidence_supports",
                "citation",
                "counterevidence_source_ids",
                "exact_gap",
                "source_contract",
            )
        }
        _rewrite_packet_source_ids(
            packet, source_ids, result.source_aliases, result.sources
        )
        contract_evidence.append(packet)
    followups = []
    for item in result.followups:
        if item.get("kind") == "branch-proposal":
            continue
        worker_gap = _is_worker_gap_followup(item)
        resolved_sources = [
            resolved
            for value in item.get("source_ids") or []
            if isinstance(value, str)
            and (
                resolved := resolve_contract_source_id(
                    value, source_ids, result.source_aliases, result.sources
                )
            )
            in source_ids
        ]
        row = {
            "followup_id": item["followup_id"],
            "claim_id": item["claim_id"],
            "gap": item["gap"],
            "exact_action": item["exact_action"],
            "decision_change": item["decision_change"],
            "owner_lane_id": lane_by_branch[item["owner_branch_id"]],
            "budget": _attempt_budget(0, run_authorized)
            | {"proposed": 1},
            "state": item["state"],
            "evidence_ids": [value for value in item["evidence_ids"] if value in evidence_ids],
            "source_ids": resolved_sources,
        }
        if worker_gap:
            row["kind"] = "worker-gap"
            attempt_id = _worker_gap_attempt_id(item, result.attempts)
            if attempt_id:
                row["attempt_id"] = attempt_id
        followups.append(row)

    evidence_by_claim: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in result.evidence:
        evidence_by_claim[item["claim_id"]].append(item)
    if not result.ledger_revisions:
        raise CompilationError(
            "RUNTIME_LEDGER_MISSING",
            "compiler cannot fabricate ledger history after execution",
        )
    ledger: list[dict[str, Any]] = deepcopy(result.ledger_revisions)
    synthesis_claims: list[dict[str, Any]] = []
    latest_by_claim: dict[str, dict[str, Any]] = {}
    class_counts: dict[str, int] = defaultdict(int)
    class_notes: list[str] = []
    for event in ledger:
        latest_by_claim[event["claim_id"]] = event
    for claim in result.claims:
        packets = evidence_by_claim[claim["claim_id"]]
        if not packets:
            raise CompilationError("CLAIM_WITHOUT_EVIDENCE", claim["claim_id"])
        event = latest_by_claim.get(claim["claim_id"])
        if event is None:
            raise CompilationError("CLAIM_LEDGER_MISSING", claim["claim_id"])
        synthesis_claims.append(
            {
                "claim_id": claim["claim_id"],
                "disposition": event["disposition"],
                "evidence_ids": event["evidence_ids"],
                "statement": claim["text"],
            }
        )
        klass = claim.get("verification_class")
        if klass in {"only_x", "x_verified_web", "only_web"}:
            class_counts[str(klass)] += 1
            class_notes.append(f"{claim['claim_id']}: {klass}")

    input_artifacts = []
    observed_artifacts: set[tuple[str, str]] = set()
    for source in contract_sources:
        artifact = source["artifact_ref"]
        if artifact is None:
            continue
        identity = (artifact["path"], artifact["sha256"])
        if identity not in observed_artifacts:
            input_artifacts.append(deepcopy(artifact))
            observed_artifacts.add(identity)
    for selection in result.profile_selections:
        for field_name in ("snapshot_artifact", "selection_artifact"):
            artifact = selection.get(field_name)
            if not isinstance(artifact, Mapping):
                raise CompilationError(
                    "PROFILE_AUDIT_ARTIFACT_MISSING",
                    f"{selection.get('attempt_id', 'unknown')} has no {field_name}",
                )
            path = artifact.get("relative_path", artifact.get("path"))
            digest = artifact.get("sha256")
            if not isinstance(path, str) or not isinstance(digest, str):
                raise CompilationError(
                    "PROFILE_AUDIT_ARTIFACT_INVALID",
                    f"{selection.get('attempt_id', 'unknown')} {field_name} is not stable",
                )
            identity = (path, digest)
            if identity not in observed_artifacts:
                input_artifacts.append({"path": path, "sha256": digest})
                observed_artifacts.add(identity)

    chosen = frozen_mode
    alternatives = []
    for mode in ("SINGLE", "HOMOGENEOUS_BATCHES", "ADAPTIVE_PROFESSIONAL_PANEL"):
        if mode != chosen:
            alternatives.append(
                {
                    "mode": mode,
                    "reason": f"Host routing selected {chosen}; {mode} did not satisfy the active topology invariants.",
                }
            )
    visibility = result.request["visibility"]
    override_applied = result.request["mode"] != "AUTO"
    human_override = {
        "applied": override_applied,
        "reason": "Owner pinned the requested topology." if override_applied else None,
        "pinned_mode": chosen if override_applied else None,
    }
    open_followups = [item["followup_id"] for item in followups if item["state"] == "requested"]
    decisive = sum(item["disposition"] in {"adopt", "reject"} for item in synthesis_claims)
    confidence = decisive / len(synthesis_claims)
    document = {
        "schema_version": CONTRACT_VERSION,
        "contract_id": f"contract:{result.run_id}",
        "run_id": result.run_id,
        "root_task_id": root_task_id,
        "contract_revision": 1,
        "intake": {
            "task_id": root_task_id,
            "question": result.request["question"],
            "decision_required": result.request["deliverable"],
            "constraints": list(result.request.get("constraints", [])),
            "unknowns": [item["gap"] for item in followups],
            "proposals": [
                {
                    "proposal_id": f"proposal:synthesis:{result.run_id}",
                    "description": "Produce an evidence-ledger-derived answer without host-invented claims.",
                }
            ],
            "context_refs": [
                value
                for value in (
                    result.request.get("social_scope"),
                    result.request.get("time_window"),
                )
                if isinstance(value, str) and value
            ],
            "allowed_source_ids": sorted(source_ids),
            "source_contract": f"dynamic-worker-output.v1 compiled to {CONTRACT_VERSION}",
            "human_override": deepcopy(human_override),
        },
        "router_decision": {
            "mode": chosen,
            "composition": composition,
            "why_selected": result.route_reason,
            "discarded_alternatives": alternatives,
            "budget": _attempt_budget(attempt_count, run_authorized),
            "human_override": deepcopy(human_override),
            "review_gate": {
                "status": "required" if open_followups else "not_required",
                "reason": (
                    "Actionable evidence gaps remain open." if open_followups else None
                ),
            },
        },
        "lane_exchanges": lanes,
        "claims": contract_claims,
        "source_graph": contract_sources,
        "evidence_packets": contract_evidence,
        "followups": followups,
        "ledger_events": ledger,
        "synthesis": {
            "ledger_event_ids": [
                latest_by_claim[claim["claim_id"]]["event_id"] for claim in result.claims
            ],
            "claims": synthesis_claims,
            "recommendation": {
                "decision": "EVIDENCE_LEDGER_RESULT",
                "summary": _synthesis_summary(synthesis_claims, class_counts),
                "conditions": [item["exact_action"] for item in followups if item["state"] == "requested"],
            },
            "limitations": [
                "Social/community nodes are discovery lineage and cannot alone decide world claims.",
                *(
                    [
                        (
                            "Verification class: "
                            f"{class_counts['only_x']} only_x, "
                            f"{class_counts['x_verified_web']} x_verified_web, "
                            f"{class_counts['only_web']} only_web."
                        )
                    ]
                    if class_counts
                    else []
                ),
                *class_notes,
                *(result.warnings or []),
            ],
            "open_followup_ids": open_followups,
            "confidence": confidence,
            "implementation_actions": [],
            "verification_plan": [item["exact_action"] for item in followups],
            "stop_reason": result.stop_reason or "The dynamic controller completed.",
        },
        "audit": {
            "producer": "research-swarm-dynamic-controller-v1",
            "created_at": result.completed_at or _utc_now(),
            "canonicalization": "RFC8785-like-json-sort-keys-utf8-v1",
            "input_artifacts": input_artifacts,
            "adapters": _lane_adapter_audits(result),
            "warnings": [
                f"visibility={visibility} is mutable catalog policy outside this sealed contract.",
                "The dynamic compiler reuses the pinned P8 lane adapter audit and frozen validator; it does not modify either boundary.",
                *([warning] if (warning := _authorized_warning(run_authorized)) else []),
                *(
                    [
                        "The frozen top-level PANEL label is legacy; generic scout lanes without profile_ref are not represented as qualified professionals."
                    ]
                    if result.route_mode == "PANEL"
                    and any(
                        position != 0
                        and not any(
                            attempt.branch_id == branch.branch_id
                            and attempt.role == "professional"
                            for attempt in result.attempts
                        )
                        for position, branch in enumerate(result.branches)
                    )
                    else []
                ),
            ],
            "budget": _attempt_budget(attempt_count, run_authorized),
            "review_events": [],
        },
    }
    return SharedResearchContract.validate(
        document,
        artifact_root=artifact_root,
        verify_artifacts=verify_artifacts,
    )


def _ledger_reason(disposition: str, packets: list[dict[str, Any]]) -> str:
    if disposition == "adopt":
        return "At least one retained, exactly cited material source supports the atomic claim."
    if disposition == "reject":
        return "At least one retained, exactly cited material source contradicts the atomic claim."
    if disposition == "followup_required":
        return "A concrete action could resolve the remaining evidence gap."
    if any(item["disposition"] == "adopt" for item in packets) and any(
        item["disposition"] == "reject" for item in packets
    ):
        return "Retained material conflicts and no justified adjudication resolves the contradiction."
    return "Available material is insufficient for adopt or reject."


def _synthesis_summary(
    claims: list[dict[str, Any]],
    class_counts: Mapping[str, int] | None = None,
) -> str:
    counts: dict[str, int] = defaultdict(int)
    for claim in claims:
        counts[claim["disposition"]] += 1
    summary = (
        f"Evidence ledger: {counts['adopt']} adopted, {counts['reject']} rejected, "
        f"{counts['followup_required']} follow-up required, {counts['unknown']} unknown."
    )
    if class_counts:
        summary += (
            " Verification class: "
            f"{int(class_counts.get('only_x') or 0)} only_x, "
            f"{int(class_counts.get('x_verified_web') or 0)} x_verified_web, "
            f"{int(class_counts.get('only_web') or 0)} only_web."
        )
    return summary


__all__ = [
    "CompilationError",
    "client_selected_representable_result",
    "compile_shared_contract",
]
