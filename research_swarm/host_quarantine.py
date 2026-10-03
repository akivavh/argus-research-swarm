"""Raw sources the host blocks (antivirus) stay out of the seal.

The frozen contract schema has no ``quarantined_by_host`` access state.
The receipt and the research record keep that state. A contract projection
maps the source to an inaccessible lead so compile can still emit.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

_MATERIAL_KINDS = frozenset({"material", "corroborating", "contradictory"})
_QUARANTINE_GAP = "Host quarantined the retained raw source."


def apply_host_quarantine(
    result: dict[str, Any], blocked: Sequence[Mapping[str, Any]]
) -> None:
    """Mark blocked raw sources and drop adopt for claims they alone support."""

    if not blocked:
        return
    by_path = {str(entry["path"]): dict(entry) for entry in blocked if entry.get("path")}
    if not by_path:
        return
    quarantined_ids: set[str] = set()
    for retained in result.get("retained_artifacts") or []:
        if not isinstance(retained, Mapping):
            continue
        raw_path = retained.get("raw_path")
        source_id = retained.get("source_id")
        if isinstance(raw_path, str) and isinstance(source_id, str) and raw_path in by_path:
            quarantined_ids.add(source_id)
            by_path[raw_path]["source_id"] = source_id
    if not quarantined_ids:
        return
    entry_by_source = {
        str(entry["source_id"]): entry
        for entry in by_path.values()
        if isinstance(entry.get("source_id"), str)
    }
    sources = result.get("sources")
    if isinstance(sources, list):
        for source in sources:
            if not isinstance(source, dict):
                continue
            source_id = source.get("source_id")
            if not isinstance(source_id, str) or source_id not in entry_by_source:
                continue
            entry = entry_by_source[source_id]
            source["access_state"] = "quarantined_by_host"
            source["host_quarantine"] = {
                "path": entry.get("path"),
                "access_state": "quarantined_by_host",
                "errno": entry.get("errno"),
                "reason": entry.get("reason"),
            }
    evidence = [
        packet
        for packet in result.get("evidence") or []
        if isinstance(packet, dict)
    ]
    only_claim_ids = _claims_supported_only_by(evidence, quarantined_ids)
    for packet in evidence:
        if packet.get("claim_id") not in only_claim_ids:
            continue
        if packet.get("disposition") == "adopt":
            packet["disposition"] = "followup_required"
            if not packet.get("exact_gap"):
                packet["exact_gap"] = _QUARANTINE_GAP
    _downgrade_ledger(result, only_claim_ids)


def receipt_rows(sources: Sequence[Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        if source.get("access_state") != "quarantined_by_host":
            continue
        block = source.get("host_quarantine")
        if not isinstance(block, Mapping):
            continue
        rows.append(
            {
                "path": block.get("path"),
                "access_state": "quarantined_by_host",
                "errno": block.get("errno"),
                "reason": block.get("reason"),
                "source_id": source.get("source_id"),
            }
        )
    rows.sort(key=lambda row: (str(row.get("path") or ""), str(row.get("source_id") or "")))
    return rows


def contract_source_projection(source: Mapping[str, Any]) -> dict[str, Any]:
    """Map a quarantined source onto the frozen contract enum."""

    kind = source.get("kind")
    access_state = source.get("access_state")
    exact_gap = source.get("exact_gap")
    if access_state != "quarantined_by_host":
        return {"kind": kind, "access_state": access_state, "exact_gap": exact_gap}
    block = source.get("host_quarantine")
    reason = block.get("reason") if isinstance(block, Mapping) else None
    if kind in _MATERIAL_KINDS:
        kind = "lead"
    if not isinstance(exact_gap, str) or not exact_gap.strip():
        exact_gap = str(reason or _QUARANTINE_GAP)
    return {
        "kind": kind,
        "access_state": "inaccessible",
        "exact_gap": exact_gap,
    }


def _claims_supported_only_by(
    evidence: Sequence[Mapping[str, Any]], quarantined_ids: set[str]
) -> set[str]:
    support: dict[str, set[str]] = {}
    for packet in evidence:
        claim_id = packet.get("claim_id")
        source_id = packet.get("source_id")
        if not isinstance(claim_id, str) or not isinstance(source_id, str):
            continue
        relation = packet.get("evidence_relation")
        if relation not in (None, "supports"):
            continue
        support.setdefault(claim_id, set()).add(source_id)
    return {
        claim_id
        for claim_id, source_ids in support.items()
        if source_ids and source_ids <= quarantined_ids
    }


def _downgrade_ledger(result: dict[str, Any], only_claim_ids: set[str]) -> None:
    ledger = result.get("ledger_revisions")
    if not isinstance(ledger, list) or not ledger or not only_claim_ids:
        return
    sources = [
        row
        for row in result.get("sources") or []
        if isinstance(row, Mapping) and row.get("source_id")
    ]
    sources_by_id = {str(row["source_id"]): row for row in sources}
    followups = result.get("followups")
    if not isinstance(followups, list):
        followups = []
        result["followups"] = followups
    claims_by_id = {
        str(row.get("claim_id")): row
        for row in result.get("claims") or []
        if isinstance(row, Mapping) and row.get("claim_id")
    }
    evidence = [
        row for row in result.get("evidence") or [] if isinstance(row, Mapping)
    ]
    from .contracts.eligibility import rewrite_ledger_dependencies

    scoped = [
        row
        for row in ledger
        if isinstance(row, dict) and row.get("claim_id") in only_claim_ids
    ]
    if not scoped:
        return
    rewrite_ledger_dependencies(
        scoped,
        evidence,
        sources_by_id,
        followups,
        claims_by_id,
    )
