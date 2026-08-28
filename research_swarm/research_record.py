"""Canonical machine-first record for a sealed run.

The human report is a projection of this document. Downstream runs ingest
this JSON; they do not parse ``final/report.md``.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any


RECORD_SCHEMA_VERSION = "research-record.v1"
RECORD_ARTIFACT_ID = "research-record-v1"
RECORD_RELATIVE_PATH = "final/research-record.v1.json"


def build_research_record(
    result: Mapping[str, Any],
    *,
    state: str,
    contract_document: Mapping[str, Any] | None,
    failure_notice: str,
    inaccessible_audit_notice: str,
) -> dict[str, Any]:
    claims = [
        deepcopy(dict(row))
        for row in result.get("claims") or []
        if isinstance(row, Mapping)
    ]
    sources = [
        deepcopy(dict(row))
        for row in result.get("sources") or []
        if isinstance(row, Mapping)
    ]
    limitations: list[dict[str, Any]] = []
    for claim in claims:
        gap = claim.get("exact_gap")
        if isinstance(gap, str) and gap.strip():
            limitations.append(
                {
                    "kind": "claim_gap",
                    "claim_id": claim.get("claim_id"),
                    "text": gap.strip(),
                }
            )
    for row in result.get("absence_ledger") or []:
        if not isinstance(row, Mapping):
            continue
        text = str(row.get("claim_text") or "").strip()
        if text:
            limitations.append(
                {
                    "kind": "absence",
                    "claim_id": row.get("claim_id"),
                    "text": text,
                }
            )
    followups = [
        deepcopy(dict(row))
        for row in result.get("followups") or []
        if isinstance(row, Mapping)
    ]
    gaps = [
        deepcopy(dict(row))
        for row in result.get("gaps") or []
        if isinstance(row, Mapping)
    ]
    synthesis = None
    if isinstance(contract_document, Mapping):
        candidate = contract_document.get("synthesis")
        if isinstance(candidate, Mapping):
            synthesis = deepcopy(dict(candidate))
    dispositions: dict[str, str] = {}
    for event in result.get("ledger_revisions") or []:
        if not isinstance(event, Mapping):
            continue
        claim_id = event.get("claim_id")
        disposition = event.get("disposition")
        if isinstance(claim_id, str) and isinstance(disposition, str):
            dispositions[claim_id] = disposition
    return {
        "schema_version": RECORD_SCHEMA_VERSION,
        "run_id": result.get("run_id"),
        "state": state,
        "selection_mode": result.get("selection_mode"),
        "request": deepcopy(result.get("request"))
        if isinstance(result.get("request"), Mapping)
        else {},
        "claims": claims,
        "sources": sources,
        "evidence": [
            deepcopy(dict(row))
            for row in result.get("evidence") or []
            if isinstance(row, Mapping)
        ],
        "ledger_revisions": [
            deepcopy(dict(row))
            for row in result.get("ledger_revisions") or []
            if isinstance(row, Mapping)
        ],
        "epistemic": dispositions,
        "absence_ledger": [
            deepcopy(dict(row))
            for row in result.get("absence_ledger") or []
            if isinstance(row, Mapping)
        ],
        "search_breadth_challenges": [
            deepcopy(dict(row))
            for row in result.get("search_breadth_challenges") or []
            if isinstance(row, Mapping)
        ],
        "gaps": gaps,
        "limitations": limitations,
        "followups": followups,
        "synthesis": synthesis,
        "contract_emitted": contract_document is not None,
        "failed_branch_notice": failure_notice,
        "inaccessible_audit_notice": inaccessible_audit_notice,
        "error": deepcopy(result.get("error"))
        if isinstance(result.get("error"), Mapping)
        else result.get("error"),
        "stop_reason": result.get("stop_reason"),
        "reason": result.get("reason"),
    }


def render_report(record: Mapping[str, Any]) -> str:
    """Project the canonical record into the human markdown view."""

    from .service import ResearchService, _ledger_sources_section

    state = str(record.get("state") or "")
    synthesis = record.get("synthesis")
    if isinstance(synthesis, Mapping) and synthesis.get("recommendation"):
        recommendation = synthesis["recommendation"]
        report = (
            f"# Research result\n\n{recommendation['summary']}\n\n"
            f"Decision: `{recommendation['decision']}`\n\n"
            f"Confidence: {synthesis['confidence']:.3f}\n\n"
            f"Stop reason: {synthesis['stop_reason']}\n"
            f"{ResearchService._owner_context_section(record)}"
            f"{ResearchService._ledger_findings_section(record)}"
            f"{_ledger_sources_section(record)}"
            f"{ResearchService._absence_section(record)}"
            f"{ResearchService._followup_notes_section(record)}"
        )
    elif (
        state == "COMPLETED"
        and record.get("selection_mode") == "CLIENT_SELECTED"
        and not record.get("contract_emitted")
    ):
        report = (
            "# Research result\n\n"
            "The panel finished. The sealed contract was not stamped because "
            "some evidence packets cannot bind a source. The ledger below is "
            "still the result.\n\n"
            "No frozen SharedResearchContract was emitted for this terminal run.\n"
            f"{ResearchService._owner_context_section(record)}"
            f"{ResearchService._ledger_findings_section(record)}"
            f"{_ledger_sources_section(record)}"
            f"{ResearchService._absence_section(record)}"
            f"{ResearchService._followup_notes_section(record)}"
        )
    else:
        error = record.get("error")
        detail = (
            str(error.get("message", ""))
            if isinstance(error, Mapping)
            else str(
                record.get("stop_reason")
                or record.get("reason")
                or "No evidence-backed synthesis was representable."
            )
        )
        report = (
            f"# Research result\n\nState: `{state}`\n\n{detail}\n\n"
            "No frozen SharedResearchContract was emitted for this terminal run.\n"
            f"{ResearchService._owner_context_section(record)}"
            f"{_ledger_sources_section(record)}"
            f"{ResearchService._absence_section(record)}"
            f"{ResearchService._followup_notes_section(record)}"
        )

    failure_notice = str(record.get("failed_branch_notice") or "")
    if failure_notice:
        if report.startswith("# Research result\n\n"):
            report = (
                "# Research result\n\n"
                f"{failure_notice}\n\n"
                + report[len("# Research result\n\n") :]
            )
        else:
            report = f"{failure_notice}\n\n{report}"

    inaccessible_audit_notice = str(record.get("inaccessible_audit_notice") or "")
    if inaccessible_audit_notice:
        if report.startswith("# Research result\n\n"):
            report = (
                "# Research result\n\n"
                f"{inaccessible_audit_notice}\n\n"
                + report[len("# Research result\n\n") :]
            )
        else:
            report = f"{inaccessible_audit_notice}\n\n{report}"
    return report
