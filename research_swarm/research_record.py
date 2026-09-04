"""Canonical machine-first record for a sealed run.

The human report is a projection of this document. Downstream runs ingest
this JSON; they do not parse ``final/report.md``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any


RECORD_SCHEMA_VERSION = "research-record.v1"
RECORD_ARTIFACT_ID = "research-record-v1"
RECORD_RELATIVE_PATH = "final/research-record.v1.json"
INGEST_SCHEMA_VERSION = "prior-research-record.v1"
PRIOR_RECORD_RELATIVE_PATH = "runtime/prior-research-record.v1.json"
# Stays inside PROMPT_SCAFFOLD_RESERVE_BYTES so a continuation does not
# recreate the 150-207 KB offload canary.
MAX_INGEST_BYTES = 32 * 1024
_CLAIM_FIELDS = (
    "claim_id",
    "text",
    "source_id",
    "relation",
    "exact_gap",
    "owner_branch_id",
)
_SOURCE_FIELDS = (
    "source_id",
    "url",
    "access_state",
    "title",
    "kind",
    "origin",
    "discovered_via",
)
_FOLLOWUP_FIELDS = ("claim_id", "state", "exact_action")
_GAP_FIELDS = ("claim_id", "text")


class ResearchRecordError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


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
    from .source_origin import annotate_source_origins

    annotate_source_origins(sources)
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
        "warnings": [
            str(row)
            for row in result.get("warnings") or []
            if row
        ],
        "contract_fallback_error": deepcopy(result["contract_fallback_error"])
        if isinstance(result.get("contract_fallback_error"), Mapping)
        else None,
        "failed_branch_notice": failure_notice,
        "inaccessible_audit_notice": inaccessible_audit_notice,
        "error": deepcopy(result.get("error"))
        if isinstance(result.get("error"), Mapping)
        else result.get("error"),
        "stop_reason": result.get("stop_reason"),
        "reason": result.get("reason"),
    }


def _compact_rows(
    rows: object, fields: tuple[str, ...]
) -> list[dict[str, Any]]:
    compacted: list[dict[str, Any]] = []
    if not isinstance(rows, list):
        return compacted
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        item = {
            field: row.get(field)
            for field in fields
            if row.get(field) is not None
        }
        if item:
            compacted.append(item)
    return compacted


def compact_ingest(record: Mapping[str, Any]) -> dict[str, Any]:
    """Project the canonical record into a bounded payload a later run can ingest."""

    synthesis = None
    raw_synthesis = record.get("synthesis")
    if isinstance(raw_synthesis, Mapping):
        recommendation = raw_synthesis.get("recommendation")
        if isinstance(recommendation, Mapping):
            synthesis = {
                key: recommendation[key]
                for key in ("decision", "summary")
                if key in recommendation
            }
            if "confidence" in raw_synthesis:
                synthesis["confidence"] = raw_synthesis["confidence"]
            if "stop_reason" in raw_synthesis:
                synthesis["stop_reason"] = raw_synthesis["stop_reason"]
            if not synthesis:
                synthesis = None
    claims = _compact_rows(record.get("claims"), _CLAIM_FIELDS)
    sources = _compact_rows(record.get("sources"), _SOURCE_FIELDS)
    epistemic = record.get("epistemic") if isinstance(record.get("epistemic"), Mapping) else {}
    payload: dict[str, Any] = {
        "schema_version": INGEST_SCHEMA_VERSION,
        "prior_run_id": record.get("run_id"),
        "state": record.get("state"),
        "selection_mode": record.get("selection_mode"),
        "contract_emitted": bool(record.get("contract_emitted")),
        "claims": claims,
        "sources": sources,
        "epistemic": dict(epistemic),
        "limitations": [
            deepcopy(dict(row))
            for row in record.get("limitations") or []
            if isinstance(row, Mapping)
        ],
        "gaps": _compact_rows(record.get("gaps"), _GAP_FIELDS),
        "followups": _compact_rows(record.get("followups"), _FOLLOWUP_FIELDS),
        "synthesis": synthesis,
        "failed_branch_notice": str(record.get("failed_branch_notice") or ""),
        "truncated": False,
        "omitted_claim_count": 0,
    }

    def encoded_size(value: Mapping[str, Any]) -> int:
        return len(
            json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
        )

    omitted = 0
    while encoded_size(payload) > MAX_INGEST_BYTES and payload["claims"]:
        payload["claims"].pop()
        omitted += 1
        payload["truncated"] = True
        payload["omitted_claim_count"] = omitted
    while encoded_size(payload) > MAX_INGEST_BYTES and payload["sources"]:
        payload["sources"].pop()
        payload["truncated"] = True
    while encoded_size(payload) > MAX_INGEST_BYTES and payload["limitations"]:
        payload["limitations"].pop()
        payload["truncated"] = True
    return payload


def load_canonical_record(run_root: str | Path) -> dict[str, Any] | None:
    path = Path(run_root) / RECORD_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{RECORD_RELATIVE_PATH} is unreadable: {exc}",
        ) from exc
    if not isinstance(payload, dict):
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{RECORD_RELATIVE_PATH} must be a JSON object",
        )
    if payload.get("schema_version") != RECORD_SCHEMA_VERSION:
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{RECORD_RELATIVE_PATH} schema_version must be {RECORD_SCHEMA_VERSION}",
        )
    return payload


def load_prior_research_record(run_root: str | Path) -> dict[str, Any] | None:
    path = Path(run_root) / PRIOR_RECORD_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{PRIOR_RECORD_RELATIVE_PATH} is unreadable: {exc}",
        ) from exc
    if not isinstance(payload, dict):
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{PRIOR_RECORD_RELATIVE_PATH} must be a JSON object",
        )
    if payload.get("schema_version") != INGEST_SCHEMA_VERSION:
        raise ResearchRecordError(
            "PRIOR_RECORD_INVALID",
            f"{PRIOR_RECORD_RELATIVE_PATH} schema_version must be {INGEST_SCHEMA_VERSION}",
        )
    return payload


def write_prior_research_record(archive: Any, ingest: Mapping[str, Any]) -> None:
    archive.write_atomic(PRIOR_RECORD_RELATIVE_PATH, dict(ingest))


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
        fallback_notes = "".join(
            f"\n{warning}\n"
            for warning in record.get("warnings") or []
            if "Frozen contract not emitted" in str(warning)
        )
        report = (
            "# Research result\n\n"
            "The panel finished. The sealed contract was not stamped because "
            "some evidence packets cannot bind a source. The ledger below is "
            "still the result.\n\n"
            "No frozen SharedResearchContract was emitted for this terminal run.\n"
            f"{fallback_notes}"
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
