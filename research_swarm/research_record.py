"""Canonical machine-first record for a sealed run.

The human report is a projection of this document. Downstream runs ingest
this JSON; they do not parse ``final/report.md``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


RECORD_SCHEMA_VERSION = "research-record.v1"
RECORD_ARTIFACT_ID = "research-record-v1"
RECORD_RELATIVE_PATH = "final/research-record.v1.json"
INGEST_SCHEMA_VERSION = "prior-research-record.v1"
PRIOR_RECORD_RELATIVE_PATH = "runtime/prior-research-record.v1.json"
# Same estimator as local_sources.BYTES_PER_TOKEN. 24k tokens is 60 KiB,
# inside PROMPT_SCAFFOLD_RESERVE_BYTES (64 KiB). 12k fills a 141-claim
# parent's known ids + open followups and projects no claim text.
_PROJECTION_BYTES_PER_TOKEN = 2.5
DEFAULT_PRIOR_PROJECTION_TOKENS = 24_000
PRIOR_CLAIM_TEXT_MAX_CHARS = 240
_FOLLOWUP_FIELDS = ("followup_id", "claim_id", "state", "exact_action")


class ResearchRecordError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


DETERMINISTIC_OUTPUT_NOTICE = (
    "Preset output is a deterministic English evidence ledger and brief. "
    "Custom language and report structure requested through request.deliverable "
    "are unsupported; COMPLETED does not certify deliverable satisfaction. "
    "Read the evidence and limitations before deciding whether the research goal was met."
)
DETERMINISTIC_OUTPUT_CONTRACT = {
    "kind": "deterministic_evidence_ledger",
    "language": "en",
    "custom_report_structure": False,
    "deliverable_satisfaction": "not_assessed",
    "limitation": DETERMINISTIC_OUTPUT_NOTICE,
}


def _source_time_provenance(
    sources: list[dict[str, Any]], *, host_recorded_at: str | None
) -> tuple[dict[str, Any], list[str]]:
    """Annotate declared observation times without rewriting them.

    The host projection clock is an upper bound, not a retrieval timestamp.
    Tolerance is zero seconds: a future timestamp is annotated, never used to
    reject retained bytes. Date-only and timezone-free values cannot establish
    a precise instant and are not assigned an invented UTC time. Publication
    dates (``published_at``) are independent of this observation check.
    """

    host_time = (
        datetime.now(timezone.utc)
        if host_recorded_at is None
        else datetime.fromisoformat(host_recorded_at)
    )
    if host_time.tzinfo is None or host_time.utcoffset() is None:
        raise ResearchRecordError("INVALID_HOST_TIMESTAMP", "host_recorded_at needs a timezone")
    host_time = host_time.astimezone(timezone.utc)
    clock = {
        "host_recorded_at": host_time.isoformat(timespec="microseconds").replace("+00:00", "Z"),
        "future_tolerance_seconds": 0,
    }
    warnings: list[str] = []
    for source in sources:
        kind = source.get("declaration_kind")
        # Seed/provider-trace nodes can later be updated by a worker. Neither
        # their declaration kind nor verified bytes certify the declared time.
        if (
            kind == "local_source"
            and source.get("payload_kind") == "host_local_source_snapshot"
            and source.get("local_source_captured_at") == source.get("observed_at")
        ):
            basis = "host_capture"
        elif kind == "prior_source":
            basis = "prior_record_assertion"
        else:
            basis = "worker_assertion" if kind is None else "reported_observation"
        observed = str(source.get("observed_at") or "").strip()
        precision, status = "unknown", "missing" if not observed else "invalid"
        if observed:
            try:
                date.fromisoformat(observed)
            except ValueError:
                try:
                    instant = datetime.fromisoformat(observed)
                except ValueError:
                    pass
                else:
                    precision = "timestamp"
                    if instant.tzinfo is None or instant.utcoffset() is None:
                        status = "timezone_missing"
                    else:
                        status = "future" if instant > host_time else "not_future"
            else:
                precision, status = "date", "date_only"
        source["observed_at_provenance"] = {
            "basis": basis, "precision": precision, "status": status
        }
        if status == "future":
            warnings.append(
                f"SOURCE_OBSERVED_AT_FUTURE {source.get('source_id')}: reported observation "
                f"{observed} is after host record time {clock['host_recorded_at']} "
                "(tolerance 0 seconds). The timestamp is unverified; retained source bytes are unchanged."
            )
    return clock, warnings


def build_research_record(
    result: Mapping[str, Any],
    *,
    state: str,
    contract_document: Mapping[str, Any] | None,
    failure_notice: str,
    inaccessible_audit_notice: str,
    roster_partial_notice: str = "",
    derived_from_seal: Mapping[str, Any] | None = None,
    host_recorded_at: str | None = None,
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
    source_time_provenance, time_warnings = _source_time_provenance(
        sources, host_recorded_at=host_recorded_at
    )
    limitations: list[dict[str, Any]] = [
        {"kind": "source_observation_time", "text": warning}
        for warning in time_warnings
    ]
    request = result.get("request")
    if isinstance(request, Mapping) and isinstance(request.get("preset"), Mapping):
        limitations.append({"kind": "deliverable_contract", "text": DETERMINISTIC_OUTPUT_NOTICE})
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
    evidence = [
        deepcopy(dict(row))
        for row in result.get("evidence") or []
        if isinstance(row, Mapping)
    ]
    from .proposition_identity import apply_proposition_identity, propositions_block

    identified = {
        "claims": claims,
        "evidence": evidence,
        "ledger_revisions": result.get("ledger_revisions") or [],
        "epistemic": dispositions,
    }
    apply_proposition_identity(identified)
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
        "source_time_provenance": source_time_provenance,
        "output_contract": dict(DETERMINISTIC_OUTPUT_CONTRACT),
        "evidence": evidence,
        "ledger_revisions": [
            deepcopy(dict(row))
            for row in result.get("ledger_revisions") or []
            if isinstance(row, Mapping)
        ],
        "epistemic": dispositions,
        "propositions": propositions_block(identified),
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
        ] + time_warnings,
        "contract_fallback_error": deepcopy(result["contract_fallback_error"])
        if isinstance(result.get("contract_fallback_error"), Mapping)
        else None,
        "failed_branch_notice": failure_notice,
        "inaccessible_audit_notice": inaccessible_audit_notice,
        "roster_partial_notice": roster_partial_notice,
        "error": deepcopy(result.get("error"))
        if isinstance(result.get("error"), Mapping)
        else result.get("error"),
        "stop_reason": result.get("stop_reason"),
        "reason": result.get("reason"),
        **(
            {"derived_from_seal": deepcopy(dict(derived_from_seal))}
            if isinstance(derived_from_seal, Mapping)
            else {}
        ),
    }


def projection_token_count(payload: Mapping[str, Any]) -> int:
    """Host estimate of tokens a prior-record projection occupies in the prompt."""

    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return math.ceil(len(encoded) / _PROJECTION_BYTES_PER_TOKEN)


def effective_prior_projection_tokens(value: int | None) -> int:
    if value is None:
        return DEFAULT_PRIOR_PROJECTION_TOKENS
    return value


def _bound_claim_text(value: object) -> str:
    text = str(value or "")
    if len(text) <= PRIOR_CLAIM_TEXT_MAX_CHARS:
        return text
    return text[:PRIOR_CLAIM_TEXT_MAX_CHARS]


def _evidence_by_claim(record: Mapping[str, Any]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in record.get("evidence") or []:
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "").strip()
        if not claim_id:
            continue
        grouped.setdefault(claim_id, []).append(row)
    return grouped


def _verification_class(evidence_rows: list[Mapping[str, Any]]) -> str:
    if any(row.get("citation") for row in evidence_rows):
        return "quote_verified"
    if any(row.get("retrieved") is True for row in evidence_rows):
        return "retrieved"
    return "unverified"


def _claim_disposition(
    claim_id: str,
    evidence_rows: list[Mapping[str, Any]],
    epistemic: Mapping[str, Any],
) -> str:
    raw = epistemic.get(claim_id)
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    for row in reversed(evidence_rows):
        value = row.get("disposition")
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "unknown"


def _claim_source_ids(
    claim: Mapping[str, Any], evidence_rows: list[Mapping[str, Any]]
) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for raw in (claim.get("source_id"), *(row.get("source_id") for row in evidence_rows)):
        source_id = str(raw or "").strip()
        if not source_id or source_id in seen:
            continue
        seen.add(source_id)
        found.append(source_id)
    return found


def _claim_rank_key(row: Mapping[str, Any], index: int) -> tuple[int, int, str, int]:
    retained = 0 if (
        row.get("verification_class") == "quote_verified"
        or row.get("disposition") == "adopt"
    ) else 1
    followup = 0 if row.get("disposition") == "followup_required" else 1
    lens = str(row.get("owner_branch_id") or "")
    return (retained, followup, lens, index)


def _project_claim_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    epistemic = (
        record.get("epistemic") if isinstance(record.get("epistemic"), Mapping) else {}
    )
    grouped = _evidence_by_claim(record)
    projected: list[dict[str, Any]] = []
    for index, row in enumerate(record.get("claims") or []):
        if not isinstance(row, Mapping):
            continue
        claim_id = str(row.get("claim_id") or "").strip()
        if not claim_id:
            continue
        evidence_rows = grouped.get(claim_id, [])
        projected.append(
            {
                "claim_id": claim_id,
                "text": _bound_claim_text(row.get("text")),
                "disposition": _claim_disposition(claim_id, evidence_rows, epistemic),
                "verification_class": _verification_class(evidence_rows),
                "source_ids": _claim_source_ids(row, evidence_rows),
                "owner_branch_id": row.get("owner_branch_id"),
                "_index": index,
            }
        )
    projected.sort(key=lambda row: _claim_rank_key(row, int(row["_index"])))
    for row in projected:
        row.pop("_index", None)
        if row.get("owner_branch_id") is None:
            row.pop("owner_branch_id", None)
    return projected


def _project_source_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for row in record.get("sources") or []:
        if not isinstance(row, Mapping):
            continue
        source_id = str(row.get("source_id") or "").strip()
        if not source_id:
            continue
        item: dict[str, Any] = {"source_id": source_id}
        url = row.get("url")
        if isinstance(url, str) and url.strip():
            item["url"] = url
        kind = row.get("kind")
        if isinstance(kind, str) and kind.strip():
            item["kind"] = kind
        sources.append(item)
    return sources


def _open_followups(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    followups: list[dict[str, Any]] = []
    for row in record.get("followups") or []:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("state") or "requested") != "requested":
            continue
        item = {
            field: row.get(field)
            for field in _FOLLOWUP_FIELDS
            if row.get(field) is not None
        }
        if item:
            followups.append(item)
    return followups


def compact_ingest(
    record: Mapping[str, Any],
    *,
    projection_tokens: int | None = None,
) -> dict[str, Any]:
    """Project the sealed parent record into a budgeted continuation payload."""

    budget = effective_prior_projection_tokens(projection_tokens)
    ranked_claims = _project_claim_rows(record)
    compact_sources = _project_source_rows(record)
    known_claim_ids = [
        str(row.get("claim_id") or "").strip()
        for row in (record.get("claims") or [])
        if isinstance(row, Mapping) and str(row.get("claim_id") or "").strip()
    ]
    payload: dict[str, Any] = {
        "schema_version": INGEST_SCHEMA_VERSION,
        "prior_run_id": record.get("run_id"),
        "state": record.get("state"),
        "selection_mode": record.get("selection_mode"),
        "contract_emitted": bool(record.get("contract_emitted")),
        "known_claim_ids": known_claim_ids,
        "claims": [],
        "sources": [],
        "followups": _open_followups(record),
        "prior_projection_tokens": budget,
        "prior_projection_omitted": {"claims": 0, "sources": 0},
        "projection_tokens": 0,
    }

    payload["sources"] = list(compact_sources)
    omitted_sources = 0
    while payload["sources"] and projection_token_count(payload) > budget:
        payload["sources"].pop()
        omitted_sources += 1

    payload["claims"] = []
    omitted_claims = 0
    for row in ranked_claims:
        emitted = {
            key: row[key]
            for key in (
                "claim_id",
                "text",
                "disposition",
                "verification_class",
                "source_ids",
            )
        }
        payload["claims"].append(emitted)
        if projection_token_count(payload) > budget:
            payload["claims"].pop()
            omitted_claims = len(ranked_claims) - len(payload["claims"])
            break

    payload["prior_projection_omitted"] = {
        "claims": omitted_claims,
        "sources": omitted_sources,
    }
    payload["projection_tokens"] = projection_token_count(payload)
    return payload


def parse_canonical_record(raw: bytes | str) -> dict[str, Any]:
    """Shape-check already-fetched research-record bytes."""

    try:
        payload = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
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


def load_canonical_record(run_root: str | Path) -> dict[str, Any] | None:
    path = Path(run_root) / RECORD_RELATIVE_PATH
    if not path.is_file():
        return None
    return parse_canonical_record(path.read_bytes())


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


_PRIMARY_PAGE_KINDS = frozenset({"material", "corroborating", "contradictory"})


def primary_page_claim_count(record: Mapping[str, Any]) -> int:
    """Claims whose evidence was retrieved from a retained primary page.

    Adoption counts a second-lens cross-check. This counts a different fact:
    the claim is bound to a page that was opened and kept (material,
    corroborating, or contradictory), not to a lead or an unopened snippet.
    """

    sources: dict[str, Mapping[str, Any]] = {}
    for row in record.get("sources") or []:
        if not isinstance(row, Mapping):
            continue
        source_id = str(row.get("source_id") or "").strip()
        if source_id:
            sources[source_id] = row
    counted: set[str] = set()
    for packet in record.get("evidence") or []:
        if not isinstance(packet, Mapping) or packet.get("retrieved") is not True:
            continue
        claim_id = str(packet.get("claim_id") or "").strip()
        source_id = str(packet.get("source_id") or "").strip()
        if not claim_id or not source_id or claim_id in counted:
            continue
        source = sources.get(source_id)
        if not isinstance(source, Mapping):
            continue
        if source.get("access_state") != "retrieved":
            continue
        if source.get("kind") not in _PRIMARY_PAGE_KINDS:
            continue
        counted.add(claim_id)
    return len(counted)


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
            f"Confidence: {synthesis['confidence']:.3f} · "
            f"Primary-page claims: {primary_page_claim_count(record)}\n\n"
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
    roster_notice = str(record.get("roster_partial_notice") or "")
    inaccessible_audit_notice = str(record.get("inaccessible_audit_notice") or "")
    report = _prepend_heading_notice(report, "# Research result", failure_notice)
    report = _prepend_heading_notice(report, "# Research result", roster_notice)
    report = _prepend_heading_notice(report, "# Research result", inaccessible_audit_notice)
    for limitation in record.get("limitations") or []:
        if isinstance(limitation, Mapping) and limitation.get("kind") == "deliverable_contract":
            report = _prepend_heading_notice(report, "# Research result", str(limitation["text"]))
    time_notice = "\n\n".join(
        str(warning) for warning in record.get("warnings") or []
        if str(warning).startswith("SOURCE_OBSERVED_AT_FUTURE ")
    )
    report = _prepend_heading_notice(report, "# Research result", time_notice)
    return report


def _prepend_heading_notice(document: str, heading: str, notice: str) -> str:
    if not notice:
        return document
    prefix = f"{heading}\n\n"
    if document.startswith(prefix):
        return prefix + notice + "\n\n" + document[len(prefix) :]
    return f"{notice}\n\n{document}"


_BRIEF_STATUS_ORDER = (
    "adopt",
    "quarantined_by_host",
    "reject",
    "followup_required",
    "unknown",
    "single_origin",
    "single-origin",
)


def _brief_status_label(status: str, *, es: bool) -> str:
    labels = {
        "adopt": ("adoptadas", "adopted"),
        "quarantined_by_host": ("en cuarentena del host", "host-quarantined"),
        "reject": ("rechazadas", "rejected"),
        "followup_required": ("seguimiento requerido", "follow-up required"),
        "unknown": ("desconocidas", "unknown"),
        "single_origin": ("origen único", "single-origin"),
        "single-origin": ("origen único", "single-origin"),
    }
    pair = labels.get(status)
    if pair is None:
        return status.replace("_", " ")
    return pair[0] if es else pair[1]


def _brief_group_heading(status: str, *, es: bool) -> str:
    headings = {
        "quarantined_by_host": ("Cuarentena del host", "Host quarantine"),
        "reject": ("Rechazadas", "Rejected"),
        "followup_required": ("Seguimiento requerido", "Follow-up required"),
        "unknown": ("Desconocidas", "Unknown"),
        "single_origin": ("Origen único", "Single-origin"),
        "single-origin": ("Origen único", "Single-origin"),
    }
    pair = headings.get(status)
    if pair is None:
        return _brief_status_label(status, es=es)
    return pair[0] if es else pair[1]


def _brief_cell(value: str) -> str:
    return value.replace("\n", " ").replace("|", "\\|")


def _brief_count_line(counts: dict[str, int], *, es: bool) -> str:
    parts: list[str] = []
    seen: set[str] = set()
    ordered = list(_BRIEF_STATUS_ORDER) + sorted(
        status for status in counts if status not in _BRIEF_STATUS_ORDER
    )
    for status in ordered:
        count = counts.get(status, 0)
        if not count or status in seen:
            continue
        seen.add(status)
        parts.append(f"{count} {_brief_status_label(status, es=es)}")
    if not parts:
        return ""
    return ", ".join(parts) + "."


def _brief_source_dates(source: Mapping[str, Any], *, es: bool) -> str:
    """Keep publisher dates separate from reported/host observation times."""

    parts: list[str] = []
    published = str(source.get("published_at") or "").strip()
    if published:
        parts.append(("Publicación: " if es else "Published: ") + published)
    observed = str(source.get("observed_at") or "").strip()
    if observed:
        provenance = source.get("observed_at_provenance") or {}
        basis = provenance.get("basis") if isinstance(provenance, Mapping) else None
        status = provenance.get("status") if isinstance(provenance, Mapping) else None
        if basis == "host_capture":
            label = "Captura del host" if es else "Host capture"
        elif basis == "prior_record_assertion":
            label = "Observación del registro previo" if es else "Prior-record observation"
        elif basis == "worker_assertion":
            label = "Observación declarada por el worker" if es else "Worker-reported observation"
        else:
            label = "Observación declarada" if es else "Reported observation"
        if status == "future":
            label += " (observación futura no verificada)" if es else " (unverified future observation)"
        elif status == "timezone_missing":
            label += " (sin zona horaria; no verificada)" if es else " (timezone missing; unverified)"
        parts.append(f"{label}: {observed}")
    return "; ".join(parts)


def _brief_bound_rows(
    record: Mapping[str, Any],
    claims: list[Mapping[str, Any]],
    sources: Mapping[str, Mapping[str, Any]],
    epistemic: Mapping[str, Any],
    *,
    es: bool = False,
) -> list[tuple[str, str, str, str]]:
    """Rows of (text, urls, dates, status), adopted claims first."""

    evidence_by_claim = _evidence_by_claim(record)
    pending: list[tuple[int, str, str, str, str]] = []
    for index, claim in enumerate(claims):
        text = str(claim.get("text") or "").strip()
        if not text:
            continue
        claim_id = str(claim.get("claim_id") or "")
        evidence_rows = evidence_by_claim.get(claim_id, [])
        status = _claim_disposition(claim_id, evidence_rows, epistemic)
        bound_source_ids = _claim_source_ids(claim, evidence_rows)
        if bound_source_ids and all(
            (sources.get(source_id) or {}).get("access_state") == "quarantined_by_host"
            for source_id in bound_source_ids
        ):
            status = "quarantined_by_host"
        urls: list[str] = []
        dates: list[str] = []
        for source_id in _claim_source_ids(claim, evidence_rows):
            source = sources.get(source_id) or {}
            url = str(source.get("url") or "").strip()
            observed = _brief_source_dates(source, es=es)
            if url and url not in urls:
                urls.append(url)
            if observed and observed not in dates:
                dates.append(observed)
        pending.append((index, text, ", ".join(urls), ", ".join(dates), status))
    pending.sort(key=lambda item: (item[4] != "adopt", item[0]))
    return [(text, urls, dates, status) for _, text, urls, dates, status in pending]


def render_brief(record: Mapping[str, Any], *, language: str = "es") -> str:
    """Decision brief projected from the sealed record. Not a second source of truth."""

    es = str(language or "es").casefold().startswith("es")
    sources = {
        str(row.get("source_id")): row
        for row in record.get("sources") or []
        if isinstance(row, Mapping) and row.get("source_id")
    }
    synthesis = record.get("synthesis") if isinstance(record.get("synthesis"), Mapping) else {}
    recommendation = (
        synthesis.get("recommendation")
        if isinstance(synthesis, Mapping) and isinstance(synthesis.get("recommendation"), Mapping)
        else {}
    )
    decision = str(recommendation.get("decision") or "").strip() or "SIN_DECISION"
    summary = str(recommendation.get("summary") or "").strip()
    claims = [row for row in record.get("claims") or [] if isinstance(row, Mapping)]
    epistemic = record.get("epistemic") if isinstance(record.get("epistemic"), Mapping) else {}
    bound_rows = _brief_bound_rows(record, claims, sources, epistemic, es=es)
    status_counts: dict[str, int] = {}
    for _text, _urls, _dates, status in bound_rows:
        status_counts[status] = status_counts.get(status, 0) + 1
    count_line = _brief_count_line(status_counts, es=es)
    contract_claims = synthesis.get("claims")
    contract_label = (
        (f"Síntesis del contrato ({len(contract_claims)} afirmaciones): " if es
         else f"Contract synthesis ({len(contract_claims)} claims): ")
        if isinstance(contract_claims, list)
        else ("Recomendación del contrato: " if es else "Contract recommendation: ")
    )
    retained_followups = [
        row for row in record.get("followups") or [] if isinstance(row, Mapping)
    ]
    followups = [
        row
        for row in record.get("followups") or []
        if isinstance(row, Mapping) and row.get("state") == "requested"
    ]
    limitations = [
        row for row in record.get("limitations") or [] if isinstance(row, Mapping)
    ]
    header = (
        "Este brief es una derivación del contrato sellado "
        "(`final/shared-research-contract.v1.json` y `final/research-record.v1.json`). "
        "No es una segunda fuente de verdad."
        if es
        else "This brief is a derivation of the sealed contract "
        "(`final/shared-research-contract.v1.json` and `final/research-record.v1.json`). "
        "It is not a second source of truth."
    )
    lines = [
        "# Brief",
        "",
        header,
        "",
        "## Decisión" if es else "## Decision",
        "",
        f"{contract_label}{decision}. {summary}".strip(),
        "",
    ]
    if count_line:
        population = (
            f"Filas de afirmaciones del registro ({len(bound_rows)}): " if es
            else f"Record claim rows ({len(bound_rows)}): "
        )
        lines.extend([population + count_line, ""])
    lines.extend([
        (f"Entradas de seguimiento retenidas: {len(retained_followups)}; acciones solicitadas: {len(followups)}."
         if es else f"Retained follow-up entries: {len(retained_followups)}; requested actions: {len(followups)}."),
        "",
    ])
    lines.extend(
        [
            "## Tabla de opciones" if es else "## Options",
            "",
            ("| Figura | Fuente | Fecha de la fuente / observación declarada |" if es
             else "| Figure | Source | Source date / reported observation |"),
            "|---|---|---|",
        ]
    )
    for text, urls, dates, _status in bound_rows:
        lines.append(
            f"| {_brief_cell(text)} | {_brief_cell(urls)} | {_brief_cell(dates)} |"
        )
    cheap = next(
        (
            str(row.get("text") or "").strip()
            for row in claims
            if "cheap" in str(row.get("text") or "").casefold()
            or "barat" in str(row.get("text") or "").casefold()
        ),
        "",
    )
    lines.extend(
        [
            "",
            "## Opción económica" if es else "## Cheaper option",
            "",
            cheap or ("No se identificó una opción más barata en el ledger." if es else "No cheaper option is named in the ledger."),
            "",
            "## Qué comprobar antes de decidir" if es else "## What to check before deciding",
            "",
        ]
    )
    if followups:
        for row in followups:
            action = str(row.get("exact_action") or row.get("gap") or "").strip()
            if action:
                lines.append(f"- {action}")
    else:
        lines.append("- " + ("Nada pendiente en el ledger." if es else "Nothing pending in the ledger."))
    lines.extend(["", "## Fuentes" if es else "## Sources", ""])
    for src in sources.values():
        url = str(src.get("url") or "").strip()
        if not url:
            continue
        observed = _brief_source_dates(src, es=es)
        lines.append(f"- {url}" + (f" ({observed})" if observed else ""))
    lines.extend(["", "## No verificado" if es else "## Not verified", ""])
    grouped: dict[str, list[str]] = {}
    for text, _urls, _dates, status in bound_rows:
        if status == "adopt":
            continue
        grouped.setdefault(status, []).append(text)
    listed: set[str] = set()
    group_order = [status for status in _BRIEF_STATUS_ORDER if status != "adopt"]
    group_order.extend(sorted(status for status in grouped if status not in group_order))
    for status in group_order:
        items = grouped.get(status) or []
        if not items:
            continue
        lines.append(f"### {_brief_group_heading(status, es=es)}")
        lines.append("")
        for text in items:
            if text in listed:
                continue
            listed.add(text)
            lines.append(f"- {text}")
        lines.append("")
    for row in limitations:
        text = str(row.get("text") or "").strip()
        claim_id = str(row.get("claim_id") or "")
        if not text or text in listed:
            continue
        if claim_id and _claim_disposition(
            claim_id, _evidence_by_claim(record).get(claim_id, []), epistemic
        ) == "adopt":
            continue
        listed.add(text)
        lines.append(f"- {text}")
    if not listed:
        lines.append("- " + ("Ningún hueco explícito en el ledger." if es else "No explicit gap in the ledger."))
    brief = "\n".join(lines) + "\n"
    roster_notice = str(record.get("roster_partial_notice") or "")
    inaccessible_audit_notice = str(record.get("inaccessible_audit_notice") or "")
    brief = _prepend_heading_notice(brief, "# Brief", roster_notice)
    brief = _prepend_heading_notice(brief, "# Brief", inaccessible_audit_notice)
    return brief


_DECISION_TEXT_MAX_CHARS = 4000
_LEDGER_COUNT_KEYS = {
    "adopt": "adopted",
    "followup_required": "follow_up",
    "unknown": "unknown",
}


def research_client_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """Fields a client can read without the canonical record body."""

    synthesis = record.get("synthesis") if isinstance(record.get("synthesis"), Mapping) else {}
    recommendation = (
        synthesis.get("recommendation")
        if isinstance(synthesis.get("recommendation"), Mapping)
        else {}
    )
    decision = str(recommendation.get("decision") or "").strip()
    summary = str(recommendation.get("summary") or "").strip()
    if decision and summary:
        decision_text = f"{decision}. {summary}"
    else:
        decision_text = decision or summary
    truncated = len(decision_text) > _DECISION_TEXT_MAX_CHARS
    if truncated:
        decision_text = decision_text[:_DECISION_TEXT_MAX_CHARS]
    confidence = synthesis.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        confidence_value: float | None = None
    else:
        confidence_value = float(confidence)
    stop = synthesis.get("stop_reason")
    if not isinstance(stop, str) or not stop.strip():
        stop = record.get("stop_reason")
    stop_reason = stop.strip() if isinstance(stop, str) and stop.strip() else None
    sources = {
        str(row.get("source_id")): row
        for row in record.get("sources") or []
        if isinstance(row, Mapping) and row.get("source_id")
    }
    claims = [row for row in record.get("claims") or [] if isinstance(row, Mapping)]
    epistemic = record.get("epistemic") if isinstance(record.get("epistemic"), Mapping) else {}
    counts = {"adopted": 0, "follow_up": 0, "unknown": 0}
    for _text, _urls, _dates, status in _brief_bound_rows(record, claims, sources, epistemic):
        key = _LEDGER_COUNT_KEYS.get(status, status)
        counts[key] = counts.get(key, 0) + 1
    payload: dict[str, Any] = {
        "confidence": confidence_value,
        "stop_reason": stop_reason,
        "ledger_counts": counts,
        "decision": decision_text,
    }
    if truncated:
        payload["decision_truncated"] = True
    return payload
