"""Durable application service shared by CLI and MCP adapters."""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .client_catalog import ROSTER_REQUIRED_GUIDANCE, ClientCatalog, ClientCatalogError
from .search_plan import resolve_search_plan
from .contracts.policy import OWNER_CONTEXT_PROVENANCE
from .roster import (
    MODE_RESOLUTION_RELATIVE,
    explicit_mode_contradicts_topology,
    mode_resolution_for_roster,
    public_roster_members,
    validate_roster,
)
from .roster_delivery import derive_roster_delivery, required_tool_notice, roster_partial_notice
from .usage_ledger import UsageLedgerComputer, attach_list_summaries
from .research_record import DETERMINISTIC_OUTPUT_CONTRACT
from .grok_candidate import (
    CANDIDATE_PATH_ENV, CANDIDATE_SHA_ENV, CONFIGURATION_RELATIVE_PATH,
    load_grok_candidate,
)
from .grok_isolation import GrokIsolationError, _require_regular

TERMINAL_STATES = frozenset(
    {"COMPLETED", "BLOCKED", "FAILED", "CANCELLED", "STALE_EXTERNAL_ARCHIVE"}
)
_IN_FLIGHT_RECOVERY_STATES = frozenset({"RUNNING", "WAITING_FOR_INPUT", "PAUSED"})
POLL_AFTER_MS = 2_000
CONSUMER_REPORTING_NOTICE = (
    "Report unexpected Argus behavior, even in COMPLETED runs, using "
    "akivavh/argus-research-swarm issue templates; attach final/issue-packet.md when present. "
    "Do not edit Argus code/configuration/run artifacts from a consuming project. "
    "Publish only authorized, redacted details, noting client changes and uncertainty."
)
DEFAULT_ARTIFACT_CHUNK_BYTES = 256 * 1024
MAX_ARTIFACT_CHUNK_BYTES = 1024 * 1024
# A terminal controller result plus the canonical record is megabytes.
# Clients that inline that payload never see the brief. #229.
GET_RESEARCH_MAX_BYTES = 64 * 1024
_IDENTITY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CLIENT_ARTIFACTS = (
    ("brief", "brief-md"),
    ("report", "report-md"),
    ("record", "research-record-v1"),
)


def _utf8_json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _recorded_output_contract(record: Mapping[str, Any] | None) -> dict[str, Any]:
    contract = record.get("output_contract") if isinstance(record, Mapping) else None
    if isinstance(contract, Mapping):
        return dict(contract)
    return {
        "kind": "not_recorded",
        "language": None,
        "custom_report_structure": None,
        "deliverable_satisfaction": "not_assessed",
        "limitation": "This run has no recorded output contract; current tool capabilities do not certify its language or format.",
    }


_COMPACT_RESULT_KEYS = (
    "completed_at",
    "created_at",
    "error",
    "executed_topology",
    "failed_branches",
    "provider_kind",
    "route_mode",
    "run_id",
    "selection_mode",
    "state",
    "stop_reason",
    "test_mode",
    "verification",
)


def _compact_result(result: Mapping[str, Any]) -> dict[str, Any]:
    return {key: result[key] for key in _COMPACT_RESULT_KEYS if key in result}


_CONTINUE_ROSTER_REQUIRED = (
    "continue_research inherits the prior run roster when roster and "
    "roster_sha256 are omitted. Pass roster_sha256=<prior> to pin that digest, "
    "or pass roster to replace it. This prior run has no roster.v1 to inherit."
)


class ServiceError(RuntimeError):
    """Stable error returned by every public adapter."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


class _CooperativeCancel(RuntimeError):
    pass


def default_archive_root() -> Path:
    configured = os.environ.get("RESEARCH_SWARM_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        if not local:
            raise ServiceError("CONFIGURATION_ERROR", "LOCALAPPDATA is unavailable")
        return (Path(local) / "ResearchSwarm").resolve()
    data_home = os.environ.get("XDG_DATA_HOME")
    base = Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    return (base / "research-swarm").resolve()


def _trusted_identity(name: str, default: str) -> str:
    value = os.environ.get(name, default).strip()
    if not _IDENTITY.fullmatch(value):
        raise ServiceError(
            "CONFIGURATION_ERROR",
            f"{name} must match {_IDENTITY.pattern}",
        )
    return value


def _external_allowed_roots() -> tuple[Path, ...]:
    configured = os.environ.get("RESEARCH_SWARM_EXTERNAL_ROOTS", "")
    roots = tuple(
        Path(value).expanduser().resolve()
        for value in configured.split(os.pathsep)
        if value.strip()
    )
    if not roots:
        raise ServiceError(
            "EXTERNAL_ROOTS_NOT_CONFIGURED",
            "set trusted RESEARCH_SWARM_EXTERNAL_ROOTS before indexing external archives",
        )
    return roots


def _plain(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    method = getattr(value, "to_dict", None)
    if callable(method):
        result = method()
        if isinstance(result, Mapping):
            return dict(result)
    if dataclasses.is_dataclass(value):
        return dataclasses.asdict(value)
    raise TypeError(f"cannot serialize {type(value).__name__}")


def _request(payload: Mapping[str, Any]) -> Any:
    try:
        from .models import ResearchRequest

        return ResearchRequest.from_mapping(payload)
    except ImportError:
        from .contracts import validate_request_mapping

        validate_request_mapping(payload)
        return dict(payload)
    except Exception as exc:
        raise ServiceError(
            str(getattr(exc, "code", "INVALID_RESEARCH_REQUEST")),
            str(exc),
        ) from exc


def _load_mode_resolution(archive: Any) -> dict[str, Any] | None:
    path = archive.path / MODE_RESOLUTION_RELATIVE
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _request_dict(value: Any) -> dict[str, Any]:
    return _plain(value) if not isinstance(value, Mapping) else dict(value)


_QUESTION_KEY = re.compile(r"\bQ(\d{1,2})\b", re.IGNORECASE)
_DECISION_TOKEN = re.compile(
    r"\b(KEEP_CURRENT|KEEP|PATCH|REPLACE|RETIRE|ADAPT|STOP)\b"
)
_TOKEN_RANK = {
    "STOP": 4,
    "REPLACE": 3,
    "RETIRE": 3,
    "PATCH": 2,
    "ADAPT": 2,
    "KEEP_CURRENT": 1,
    "KEEP": 1,
}
_TOKEN_NORM = {
    "KEEP_CURRENT": "KEEP",
    "KEEP": "KEEP",
    "REPLACE": "REPLACE",
    "RETIRE": "REPLACE",
    "PATCH": "PATCH",
    "ADAPT": "PATCH",
    "STOP": "STOP",
}
_DISPOSITION_RANK = {
    "reject": 3,
    "followup_required": 2,
    "unknown": 1,
    "adopt": 0,
}


def _question_group_key(text: str, claim_id: str) -> str:
    match = _QUESTION_KEY.search(text)
    if match:
        return f"Q{int(match.group(1)):02d}"
    return claim_id


def _decision_token(text: str) -> str | None:
    match = _DECISION_TOKEN.search(text)
    return match.group(1) if match else None


def _normalize_decision_token(token: str | None) -> str | None:
    if token is None:
        return None
    return _TOKEN_NORM.get(token, token)


def _lens_label(owner_branch_id: str) -> str:
    marker = ":roster:"
    if marker in owner_branch_id:
        return owner_branch_id.split(marker, 1)[1]
    if owner_branch_id:
        return owner_branch_id.rsplit(":", 1)[-1]
    return "unknown"


def _search_queries_from_receipts(
    receipts: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    queries: list[dict[str, Any]] = []
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            continue
        for tool in receipt.get("tool_receipts") or []:
            if not isinstance(tool, Mapping):
                continue
            query = tool.get("query")
            if not isinstance(query, str) or not query.strip():
                continue
            queries.append(
                {
                    "attempt_id": receipt.get("attempt_id"),
                    "call_id": tool.get("call_id"),
                    "tool_name": tool.get("tool_name"),
                    "query": query,
                }
            )
    return queries


def _receipt_propositions(result: Mapping[str, Any]) -> dict[str, Any]:
    from .proposition_identity import propositions_block

    return propositions_block(result)


def _receipt_verification(result: Mapping[str, Any]) -> dict[str, Any]:
    block = result.get("verification")
    if isinstance(block, Mapping) and block.get("mode"):
        return dict(block)
    request = result.get("request") if isinstance(result.get("request"), Mapping) else {}
    from .adversarial_verification import effective_verification

    return effective_verification(
        request.get("verification") if isinstance(request, Mapping) else None
    )


def _receipt_pre_verification(result: Mapping[str, Any]) -> dict[str, Any] | None:
    block = result.get("verification")
    if not isinstance(block, Mapping):
        return None
    snapshot = block.get("pre_verification")
    if isinstance(snapshot, Mapping) and snapshot:
        return dict(snapshot)
    return None


def _receipt_branch_budget(request: Mapping[str, Any] | None) -> dict[str, int | None]:
    from .intake import effective_branch_budget

    raw = request.get("branch_budget") if isinstance(request, Mapping) else None
    return effective_branch_budget(raw)


def _receipt_template_identity(request: Mapping[str, Any] | None) -> dict[str, str] | None:
    """Receipt block for a start that was expanded from a roster template."""

    if not isinstance(request, Mapping):
        return None
    template = request.get("template")
    if not isinstance(template, Mapping):
        return None
    template_id = template.get("template_id")
    digest = template.get("content_sha256")
    version = template.get("version")
    if not isinstance(template_id, str) or not template_id.strip():
        return None
    if not isinstance(digest, str) or len(digest) != 64:
        return None
    block = {"template_id": template_id, "content_sha256": digest}
    if isinstance(version, str) and version.strip():
        block["version"] = version.strip()
    return block


def _resolved_usage_actual(
    run_root: Path, telemetry: Mapping[str, Any]
) -> tuple[int | None, bool]:
    """Prefer every stdout envelope over receipt telemetry.

    Failed and retried invocations often never land in provider_receipts.
    Their envelopes are the complete set, same as attempts_by_stop_reason.
    """

    from .provider import invocation_usage_from_envelopes

    scanned = invocation_usage_from_envelopes(run_root)
    if scanned is not None:
        return scanned["actual"], bool(scanned["usage_missing"])
    actual = telemetry.get("total_tokens")
    if actual is None:
        actual = telemetry.get("budget_observed_tokens")
    if isinstance(actual, bool) or not isinstance(actual, int):
        actual = None
    missing = bool(telemetry.get("budget_usage_missing"))
    if missing:
        actual = None
    return actual, missing


def _receipt_usage_budget(
    run_root: Path, result: Mapping[str, Any]
) -> dict[str, Any] | None:
    estimate_path = run_root / "runtime" / "usage-estimate.v1.json"
    estimate: Mapping[str, Any] = {}
    if estimate_path.is_file():
        try:
            loaded = json.loads(estimate_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, Mapping):
            estimate = loaded
    request = result.get("request") if isinstance(result.get("request"), Mapping) else {}
    budget = request.get("usage_budget") if isinstance(request, Mapping) else None
    if not isinstance(budget, Mapping) and not estimate:
        return None
    telemetry = result.get("telemetry") if isinstance(result.get("telemetry"), Mapping) else {}
    actual, missing = _resolved_usage_actual(run_root, telemetry)
    stop = telemetry.get("budget_stop_reason") or result.get("stop_reason")
    ceiling = None
    if isinstance(budget, Mapping):
        ceiling = budget.get("max_total_tokens")
    if ceiling is None:
        ceiling = estimate.get("ceiling")
    return {
        "estimate": estimate.get("projected_total"),
        **{key: deepcopy(estimate[key]) for key in ("known_projection_tokens", "projection_scope",
            "projection_complete", "host_cost_unmeasured", "host_estimated_tokens", "budget_sufficiency",
            "host_followup", "potential_host_member_count") if key in estimate},
        "ceiling": ceiling,
        "actual": actual,
        "usage_missing": missing,
        "stopped_by_budget": stop == "USAGE_BUDGET_EXHAUSTED",
        "stop_reason": stop,
        "history": estimate.get("history"),
        "measured_on": estimate.get("measured_on"),
        "recommended_width": estimate.get("recommended_width"),
    }


def _owner_input_park_usage_budget(
    catalog: Any,
    run_id: str,
    *,
    satellite: bool,
    owner_id: str,
    client_id: str,
) -> dict[str, Any] | None:
    """Report zero spend when intake parked before any provider attempt."""

    scope_owner = None if satellite else owner_id
    scope_client = None if satellite else client_id
    try:
        attempts = catalog.list_attempts(
            run_id, owner_id=scope_owner, client_id=scope_client
        )
    except Exception:
        return None
    if attempts:
        return None
    ceiling = None
    try:
        sealed = json.loads(
            (catalog.archive(run_id).path / "request.v1.json").read_text(encoding="utf-8")
        )
        budget = sealed.get("usage_budget") if isinstance(sealed, dict) else None
        if isinstance(budget, dict):
            ceiling = budget.get("max_total_tokens")
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        ceiling = None
    return {"ceiling": ceiling, "actual": 0, "usage_missing": False}


def _receipt_campaign(
    request: Mapping[str, Any] | None,
    snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not isinstance(request, Mapping) or not isinstance(request.get("campaign"), Mapping):
        return None
    block = dict(request["campaign"])
    policy = block.get("policy")
    if isinstance(policy, Mapping):
        block["policy"] = dict(policy)
    if isinstance(snapshot, Mapping):
        for key in ("authorized", "reserved", "consumed", "remaining"):
            if key in snapshot:
                block[key] = snapshot[key]
    return block


def _receipt_prior_record(result: Mapping[str, Any]) -> dict[str, Any] | None:
    prior = result.get("prior_research_record")
    if not isinstance(prior, Mapping):
        return None
    parent_run_id = prior.get("prior_run_id")
    if not isinstance(parent_run_id, str) or not parent_run_id.strip():
        return None
    known = prior.get("known_claim_ids")
    if not isinstance(known, list):
        known = [
            row.get("claim_id")
            for row in (prior.get("claims") or [])
            if isinstance(row, Mapping) and row.get("claim_id")
        ]
    projected = prior.get("claims") if isinstance(prior.get("claims"), list) else []
    omitted = prior.get("prior_projection_omitted")
    omitted_claims = 0
    if isinstance(omitted, Mapping):
        try:
            omitted_claims = int(omitted.get("claims") or 0)
        except (TypeError, ValueError):
            omitted_claims = 0
    projection_tokens = prior.get("projection_tokens")
    if not isinstance(projection_tokens, int):
        from .research_record import projection_token_count

        projection_tokens = projection_token_count(prior)
    receipt = {
        "parent_run_id": parent_run_id,
        "parent_claims": len(known),
        "projected_claims": len(projected),
        "omitted_claims": omitted_claims,
        "projection_tokens": projection_tokens,
    }
    parent_seal = prior.get("parent_seal")
    if isinstance(parent_seal, Mapping) and "seal_digest_state" in parent_seal:
        receipt["parent_seal"] = {
            "seal_sha256": parent_seal.get("seal_sha256"),
            "seal_digest_state": parent_seal.get("seal_digest_state"),
        }
    return receipt


def _receipt_proposals(result: Mapping[str, Any]) -> dict[str, Any]:
    emitted = 0
    outputs = result.get("attempt_outputs") or {}
    if isinstance(outputs, Mapping):
        for output in outputs.values():
            if isinstance(output, Mapping):
                emitted += len(output.get("branch_proposals") or [])
    executed = 0
    skipped: dict[str, int] = {}
    for event in result.get("journal_events") or []:
        if not isinstance(event, Mapping):
            continue
        kind = event.get("event_type")
        payload = event.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        if kind == "branch_proposal_planned":
            executed += 1
        elif kind == "branch_proposal_skipped":
            reason = str(payload.get("reason") or "unknown")
            skipped[reason] = skipped.get(reason, 0) + 1
    return {
        "emitted": emitted,
        "executed": executed,
        "skipped_by_reason": skipped,
    }


def _stop_reason_from_envelope_file(path: Path) -> str | None:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    from .provider import (
        _cli_envelope_from_stdout,
        _cli_stop_reason,
        _cli_structured_output_error,
    )

    envelope = _cli_envelope_from_stdout(raw)
    if _cli_structured_output_error(envelope):
        return "structuredOutputError"
    return _cli_stop_reason(envelope)


def _attempts_by_stop_reason_from_envelopes(run_root: Path | None) -> dict[str, int] | None:
    """Count stopReason on every provider/attempt-*/stdout*.json, retries included."""

    if run_root is None:
        return None
    provider = run_root / "provider"
    if not provider.is_dir():
        return None
    counts: dict[str, int] = {}
    found = False
    for path in sorted(provider.glob("*/stdout*.json")):
        if not path.is_file():
            continue
        found = True
        reason = _stop_reason_from_envelope_file(path)
        if not reason:
            continue
        counts[reason] = counts.get(reason, 0) + 1
    if not found:
        return None
    return counts


def _attempts_by_stop_reason(
    receipts: Sequence[Mapping[str, Any]] | Sequence[Any],
    *,
    run_root: Path | None = None,
) -> dict[str, int]:
    """Count grok CLI stopReason values across every attempt, retries included.

    Failed attempts never land in provider_receipts. Envelope files on disk
    (stdout.json, stdout.retry-1.json) are the complete set.
    """

    envelope_counts = _attempts_by_stop_reason_from_envelopes(run_root)
    if envelope_counts is not None:
        return envelope_counts
    counts: dict[str, int] = {}
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            continue
        reasons = receipt.get("cli_stop_reasons")
        if not isinstance(reasons, (list, tuple)):
            continue
        for reason in reasons:
            key = str(reason).strip()
            if not key:
                continue
            counts[key] = counts.get(key, 0) + 1
    return counts


def _counts_by_profile_id_for_codes(
    result_dict: Mapping[str, Any],
    codes: frozenset[str],
) -> dict[str, int]:
    """Count attempts whose outcome.code is in ``codes``, per profile_id; omit zeros."""

    counts: dict[str, int] = {}
    for attempt in result_dict.get("attempts") or []:
        if not isinstance(attempt, Mapping):
            continue
        outcome = attempt.get("outcome") or {}
        if not isinstance(outcome, Mapping):
            continue
        if outcome.get("code") not in codes:
            continue
        profile_ref = attempt.get("profile_ref") or {}
        if not isinstance(profile_ref, Mapping):
            continue
        profile_id = profile_ref.get("profile_id")
        if not isinstance(profile_id, str) or not profile_id.strip():
            continue
        counts[profile_id] = counts.get(profile_id, 0) + 1
    return counts


def _initial_phase_empty_by_profile_id(
    result_dict: Mapping[str, Any],
) -> dict[str, int]:
    """Count INITIAL_PHASE_EMPTY attempts per profile_id; omit zeros."""

    return _counts_by_profile_id_for_codes(
        result_dict, frozenset({"INITIAL_PHASE_EMPTY"})
    )


def _empty_retry_receipt_fields(result_dict: Mapping[str, Any]) -> dict[str, Any]:
    """Reassignment and seeded URLs recorded when an empty retry changes strategy."""

    telemetry = result_dict.get("telemetry")
    if not isinstance(telemetry, Mapping):
        return {}
    fields: dict[str, Any] = {}
    reassigned = telemetry.get("lost_member_reassigned_to")
    if isinstance(reassigned, Mapping) and reassigned.get("branch_id"):
        fields["lost_member_reassigned_to"] = {
            "branch_id": str(reassigned.get("branch_id")),
            "reassigned_to": reassigned.get("reassigned_to"),
        }
    counts = telemetry.get("seeded_source_counts")
    if isinstance(counts, Mapping):
        seeded = {
            str(key): int(value)
            for key, value in counts.items()
            if isinstance(value, int) and not isinstance(value, bool) and value > 0
        }
        if seeded:
            fields["seeded_sources"] = seeded
    return fields


def _empty_resume_attempts_by_profile_id(
    result_dict: Mapping[str, Any],
) -> dict[str, int]:
    """Count empty-lens attempts (plan JSON or parse-missing) per profile_id.

    Includes the first miss and each in-session resume, up to the sealed
    cap of 5. Omits zeros. Sibling of ``initial_phase_empty_by_profile_id``;
    this field also counts ``WORKER_OUTPUT_MISSING``.
    """

    return _counts_by_profile_id_for_codes(
        result_dict, frozenset({"INITIAL_PHASE_EMPTY", "WORKER_OUTPUT_MISSING"})
    )


def _http_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("http://") or text.startswith("https://"):
        return text
    return None


def _claim_source_url(result: Mapping[str, Any], claim_id: str) -> str | None:
    source_ids: list[str] = []
    for packet in result.get("evidence") or []:
        if not isinstance(packet, Mapping):
            continue
        if packet.get("claim_id") != claim_id:
            continue
        source_id = packet.get("source_id")
        if isinstance(source_id, str) and source_id:
            source_ids.append(source_id)
        url = _http_url(packet.get("url"))
        if url:
            return url
        locator = packet.get("locator")
        if isinstance(locator, Mapping):
            url = _http_url(locator.get("url"))
            if url:
                return url
    sources = {
        item.get("source_id"): item
        for item in result.get("sources") or []
        if isinstance(item, Mapping)
    }
    for source_id in source_ids:
        source = sources.get(source_id)
        if not isinstance(source, Mapping):
            continue
        url = _http_url(source.get("url")) or _http_url(source.get("final_url"))
        if url:
            return url
        for observed in source.get("observed_urls") or []:
            url = _http_url(observed)
            if url:
                return url
    return None


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _generic_exact_gap(text: str) -> bool:
    lowered = text.strip().lower()
    if not lowered:
        return True
    return "not exactly verified" in lowered or lowered.startswith("not retrieved")


def _claim_evidence_packet(
    result: Mapping[str, Any], claim_id: str
) -> Mapping[str, Any] | None:
    for packet in result.get("evidence") or []:
        if isinstance(packet, Mapping) and packet.get("claim_id") == claim_id:
            return packet
    return None


def _published_claim_rows(
    contract_document: Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    """Claims the frozen contract actually carries, in contract order."""

    return [
        row
        for row in (contract_document.get("claims") or [])
        if isinstance(row, Mapping) and isinstance(row.get("claim_id"), str)
    ]


def _published_evidence_rows(
    contract_document: Mapping[str, Any],
    result: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Published packets, with the disposition the ledger recorded for each."""

    dispositions = {
        row["evidence_id"]: row.get("disposition")
        for row in (result.get("evidence") or [])
        if isinstance(row, Mapping) and isinstance(row.get("evidence_id"), str)
    }
    published: list[dict[str, Any]] = []
    for row in contract_document.get("evidence_packets") or []:
        if not isinstance(row, Mapping):
            continue
        packet = dict(row)
        packet["disposition"] = dispositions.get(str(packet.get("evidence_id")))
        published.append(packet)
    return published


def _claim_declared_status_lines(
    result: Mapping[str, Any], claim_id: str
) -> list[str]:
    """Print ledger-declared status only. Never invent confidence or dissent."""

    packet = _claim_evidence_packet(result, claim_id)
    if packet is None:
        return []
    lines: list[str] = []
    relation = packet.get("evidence_relation")
    if isinstance(relation, str) and relation.strip():
        lines.append(f"Epistemic: {relation.strip()}")
    if packet.get("retrieved") is False:
        lines.append("Retrieved: false")
    limitation = packet.get("limitation_scope")
    if isinstance(limitation, str) and limitation.strip():
        lines.append(f"Limitation: {limitation.strip()}")
    gap = packet.get("exact_gap")
    if isinstance(gap, str) and gap.strip() and not _generic_exact_gap(gap):
        lines.append(f"Gap: {gap.strip()}")
    counter = packet.get("counterevidence_source_ids") or []
    if isinstance(counter, list):
        ids = [item for item in counter if isinstance(item, str) and item.strip()]
        if ids:
            lines.append("Counterevidence: " + ", ".join(ids))
    return lines


def _append_claim_bindings(
    lines: list[str],
    result: Mapping[str, Any],
    claim_id: str,
    *,
    indent: str = "  ",
) -> None:
    url = _claim_source_url(result, claim_id)
    if url:
        lines.append(f"{indent}Source: {url}")
    for status in _claim_declared_status_lines(result, claim_id):
        lines.append(f"{indent}{status}")


def _failed_branch_rows(result: Mapping[str, Any]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    raw = result.get("failed_branches")
    if not isinstance(raw, list):
        return rows
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("code") or "").strip()
        if not code:
            continue
        rows.append(
            {
                "code": code,
                "branch_id": str(item.get("branch_id") or "").strip() or "(unknown)",
                "attempt_id": str(item.get("attempt_id") or "").strip(),
                "message": str(item.get("message") or "").strip(),
            }
        )
    return rows


def _troubleshooting_anchor(code: str) -> str:
    # Match CommonMark/GitHub anchors for headings like ### `CODE_NAME`.
    return code.strip().lower()


def _failed_branch_notice(rows: list[Mapping[str, str]]) -> str:
    if not rows:
        return ""
    codes = sorted({str(row["code"]) for row in rows})
    listed = ", ".join(f"`{code}`" for code in codes)
    return (
        f"{len(rows)} branch(es) failed ({listed}). "
        "Report it in akivavh/argus-research-swarm using the issue templates and "
        "attach `final/issue-packet.md` with authorized, redacted details. "
        "See `docs/TROUBLESHOOTING.md`."
    )


def _inaccessible_audit_source_rows(
    result: Mapping[str, Any],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in result.get("sources", []):
        if (
            not isinstance(item, Mapping)
            or item.get("declared_audit_source") is not True
            or item.get("access_state") != "inaccessible"
        ):
            continue
        rows.append(
            {
                "source_id": str(item.get("source_id") or ""),
                "declaration_kind": str(item.get("declaration_kind") or "unknown"),
                "title": str(item.get("title") or "Declared audit source"),
                "url": item.get("url"),
                "exact_gap": str(
                    item.get("exact_gap") or "The declared source was not retrieved."
                ),
            }
        )
    return rows


def _inaccessible_audit_source_notice(rows: Sequence[Mapping[str, Any]]) -> str:
    if not rows:
        return ""
    source_ids = ", ".join(f"`{row['source_id']}`" for row in rows)
    return (
        f"DECLARED AUDIT SOURCE INACCESSIBLE: {len(rows)} target(s) ({source_ids}). "
        "This report is incomplete for those declared sources; see the run receipt."
    )


def _build_issue_packet_markdown(
    run_id: str,
    rows: list[Mapping[str, str]],
    *,
    archive_path: Path | None = None,
) -> str:
    codes = sorted({str(row["code"]) for row in rows})
    lines = [
        "# Issue packet",
        "",
        "Attach this packet to an issue in akivavh/argus-research-swarm using the "
        "issue templates; publish only authorized, redacted details.",
        "",
        f"Run: `{run_id}`",
        "",
        f"{len(rows)} failed branch(es). Codes: "
        + ", ".join(f"`{code}`" for code in codes)
        + ".",
        "",
        "This run still sealed its ledger. Failed branches are reported here so "
        "clients do not need to open the multi-MB controller result.",
        "",
        "## Failed branches",
        "",
    ]
    for row in rows:
        code = str(row["code"])
        anchor = _troubleshooting_anchor(code)
        lines.append(f"- `{row['branch_id']}` — `{code}`")
        if row.get("attempt_id"):
            lines.append(f"  - attempt: `{row['attempt_id']}`")
        if row.get("message"):
            lines.append(f"  - message: {row['message']}")
        lines.append(
            f"  - docs: [`docs/TROUBLESHOOTING.md#{anchor}`]"
            f"(../docs/TROUBLESHOOTING.md#{anchor})"
        )
    repro_target = (
        str(archive_path)
        if archive_path is not None
        else f"<path-to-run-dir-for-{run_id}>"
    )
    lines.extend(
        [
            "",
            "## Reproduce / reprocess (no new provider spend)",
            "",
            "```",
            f"python scripts/reprocess_reference_run.py --run {repro_target}",
            "```",
            "",
            "Reprocessing re-merges the ledger under current engine rules. It does "
            "not invent severity: it reports the same codes and excludes "
            "non-representable branches from the frozen contract subset.",
            "",
        ]
    )
    return "\n".join(lines)


def _ledger_sources_section(result: Mapping[str, Any]) -> str:
    urls: list[str] = []
    for source in result.get("sources") or []:
        if not isinstance(source, Mapping):
            continue
        for candidate in (
            source.get("url"),
            source.get("final_url"),
            *(source.get("observed_urls") or []),
        ):
            url = _http_url(candidate)
            if url:
                urls.append(url)
    for packet in result.get("evidence") or []:
        if not isinstance(packet, Mapping):
            continue
        url = _http_url(packet.get("url"))
        if url:
            urls.append(url)
        locator = packet.get("locator")
        if isinstance(locator, Mapping):
            url = _http_url(locator.get("url"))
            if url:
                urls.append(url)
        citation = packet.get("citation")
        if isinstance(citation, Mapping):
            url = _http_url(citation.get("url"))
            if url:
                urls.append(url)
    for row in result.get("absence_ledger") or []:
        if not isinstance(row, Mapping):
            continue
        for source in row.get("checked_sources") or []:
            if isinstance(source, Mapping):
                url = _http_url(source.get("url"))
                if url:
                    urls.append(url)
    unique = list(dict.fromkeys(urls))
    if not unique:
        return ""
    lines = ["", "## Sources from the ledger", ""]
    lines.extend(f"- {url}" for url in unique)
    return "\n".join(lines) + "\n"


def _engine_identity_phrase(identity: Mapping[str, Any]) -> str:
    return (
        f"source={identity.get('source')} "
        f"package_version={identity.get('package_version')} "
        f"commit={identity.get('commit')} "
        f"branch={identity.get('branch')} "
        f"dirty={identity.get('dirty')} "
        f"distribution_tree_sha256={identity.get('distribution_tree_sha256')}"
    )


def _engine_mismatch_message(
    expected: Mapping[str, Any], actual: Mapping[str, Any]
) -> str:
    return (
        "supervisor engine identity does not match the identity sealed "
        "when the run was created; "
        f"sealed engine identity ({_engine_identity_phrase(expected)}); "
        f"current engine identity ({_engine_identity_phrase(actual)}); "
        "reinstall the sealed version to resume, or continue the run on the new engine"
    )


def _supervisor_exit_code(state: str, result: Mapping[str, Any] | None) -> str:
    if isinstance(result, Mapping):
        error = result.get("error")
        if isinstance(error, Mapping):
            code = str(error.get("code") or "").strip()
            if code:
                return code
    text = str(state or "").strip()
    return text or "0"


def _final_archive_ready(archive: Any) -> bool:
    """True when a previous finalize wrote its terminal bytes and then died.

    The receipt is the last artifact before the seal. Its presence means the
    immutable files are already the finalize output; a later pass must seal
    those bytes instead of regenerating them.
    """

    final = archive.path / "final"
    return (final / "controller-result.v1.json").is_file() and (
        final / "run-receipt.v1.json"
    ).is_file()


class ResearchService:
    """Thin lifecycle adapter; provider work never runs in a request handler."""

    def __init__(
        self,
        *,
        root: Path,
        owner_id: str,
        client_id: str,
        catalog: Any | None = None,
        launcher: Callable[[str], None] | None = None,
        controller_factory: Callable[[Path, Any], Any] | None = None,
        provider_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.root = root.expanduser().resolve()
        # Freeze the operator references now; archived reads do not require the
        # old executable to remain installed. Validate only an execution path.
        self._candidate_environment = {
            key: os.environ[key] for key in (CANDIDATE_PATH_ENV, CANDIDATE_SHA_ENV)
            if key in os.environ
        }
        self._operator_candidate = None
        self._candidate_loaded = False
        self.owner_id = owner_id
        self.client_id = client_id
        if catalog is None:
            from .catalog import Catalog

            catalog = Catalog(self.root)
        self.catalog = catalog
        self._launcher = launcher or self._launch_detached
        self._controller_factory = controller_factory
        self._provider_factory = provider_factory
        self._test_provider_barrier = self._load_test_provider_barrier()
        self.client_catalog = ClientCatalog(self.root)
        self._satellite_catalogs: list[Any] | None = None
        self._satellite_warnings: list[dict[str, str]] | None = None

    def _require_roster(self, roster: Mapping[str, Any] | None) -> dict[str, Any]:
        if roster is None:
            raise ServiceError("ROSTER_REQUIRED", ROSTER_REQUIRED_GUIDANCE)
        try:
            validated = validate_roster(roster)
        except Exception as exc:
            raise ServiceError("INVALID_ROSTER", str(exc)) from exc
        try:
            self.client_catalog.verify_roster_profile_pins(validated["members"])
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        return validated

    def _start_roster(
        self,
        roster: Mapping[str, Any] | None,
        *,
        request: Mapping[str, Any],
        allow_controller_owned_topology: bool,
    ) -> dict[str, Any] | None:
        """Resolve the roster for a new run, or None for controller-owned AUTO.

        ADR-0027 made every new run CLIENT_SELECTED so a principal Grok session
        could not invent the team. ADR-0045 reopens exactly one door: an AUTO run
        whose caller asks for controller-owned topology in so many words. The
        opt-in is a keyword here rather than a request field so research-request.v1
        stays byte-compatible, and it is off by default so no existing caller can
        reach LEGACY_DYNAMIC by omission.
        """

        if roster is not None:
            return self._require_roster(roster)
        if not allow_controller_owned_topology:
            raise ServiceError(
                "ROSTER_REQUIRED",
                ROSTER_REQUIRED_GUIDANCE
                + " Self-managed AUTO exists only from "
                "ResearchService.start_research(..., "
                "allow_controller_owned_topology=True); "
                "MCP and CLI do not accept that parameter.",
            )
        mode = str(request.get("mode") or "AUTO").upper()
        if mode != "AUTO":
            raise ServiceError(
                "ROSTER_REQUIRED",
                f"controller-owned topology is AUTO-only; mode={mode} needs a roster. "
                + ROSTER_REQUIRED_GUIDANCE,
            )
        return None

    def _usage_computer(self) -> UsageLedgerComputer:
        return UsageLedgerComputer(self.catalog, self.owner_id, self.client_id)

    def list_profiles(
        self,
        *,
        capability: str | None = None,
        domain: str | None = None,
    ) -> dict[str, Any]:
        try:
            listed = self.client_catalog.list_profiles(
                capability=capability, domain=domain
            )
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        listed["profiles"] = attach_list_summaries(
            list(listed.get("profiles") or []),
            self._usage_computer(),
        )
        listed["count"] = len(listed["profiles"])
        return listed

    def get_profile(self, profile_id: str, version: str | None = None) -> dict[str, Any]:
        try:
            fetched = self.client_catalog.get_profile(profile_id, version)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        snapshot = fetched.get("profile")
        profile_id_value = profile_id
        version_value = version
        if isinstance(snapshot, Mapping):
            profile_id_value = str(snapshot.get("profile_id") or profile_id)
            version_value = str(snapshot.get("version") or version or "")
        fetched["usage_ledger"] = self._usage_computer().ledger(
            profile_id_value, version_value
        )
        return fetched

    def get_profile_template(self) -> dict[str, Any]:
        return self.client_catalog.get_profile_template()

    def create_profile(self, snapshot: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return self.client_catalog.create_profile(snapshot)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def adapt_profile(
        self,
        profile_id: str,
        adaptations: Mapping[str, Any],
        *,
        version: str | None = None,
    ) -> dict[str, Any]:
        try:
            return self.client_catalog.adapt_profile(
                profile_id, version=version, adaptations=adaptations
            )
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def list_panels(self) -> dict[str, Any]:
        try:
            return self.client_catalog.list_panels()
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def get_panel(self, panel_id: str, version: str | None = None) -> dict[str, Any]:
        try:
            return self.client_catalog.get_panel(panel_id, version)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def create_panel(self, panel: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return self.client_catalog.create_panel(panel)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def adapt_panel(
        self,
        panel_id: str,
        adaptations: Mapping[str, Any],
        *,
        version: str | None = None,
    ) -> dict[str, Any]:
        try:
            return self.client_catalog.adapt_panel(
                panel_id, version=version, adaptations=adaptations
            )
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def list_presets(self) -> dict[str, Any]:
        try:
            return self.client_catalog.list_presets()
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def get_preset(self, preset_id: str, version: str | None = None) -> dict[str, Any]:
        try:
            value = self.client_catalog.get_preset(preset_id, version)
            value["output_contract"] = dict(DETERMINISTIC_OUTPUT_CONTRACT)
            return value
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def _selecting_client(self) -> dict[str, str]:
        kind = {
            "cli": "CLI",
            "codex": "CODEX",
            "claude": "CLAUDE",
            "cursor": "CURSOR",
        }.get(str(self.client_id).strip().lower(), "OTHER")
        return {"client_kind": kind, "client_name": str(self.client_id)}

    def expand_preset(
        self,
        preset_id: str,
        *,
        request: Mapping[str, Any] | None = None,
        question: str | None = None,
        owner_inputs: Mapping[str, str] | None = None,
        per_case: bool = False,
        version: str | None = None,
    ) -> dict[str, Any]:
        payload = dict(request or {})
        text = question if question is not None else str(payload.get("question") or "")
        try:
            return self.client_catalog.expand_preset(
                preset_id,
                question=text,
                version=version,
                request=payload,
                owner_inputs=owner_inputs,
                per_case=per_case,
                selecting_client=self._selecting_client(),
            )
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def list_templates(self) -> dict[str, Any]:
        from .roster_template import TemplateError, list_templates

        try:
            return {"templates": list_templates(self.root)}
        except TemplateError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def get_template(self, template_id: str, version: str | None = None) -> dict[str, Any]:
        from .roster_template import TemplateError, read_template

        try:
            return {"template": read_template(self.root, template_id, version)}
        except TemplateError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def save_template(
        self, run_id: str, *, source_root: Path | str | None = None
    ) -> dict[str, Any]:
        """Save a topic-free template. A foreign source root is read, never written."""

        from .archive import RunArchive
        from .roster_template import (
            TemplateError,
            assemble_template_from_run_dir,
            assert_template_source,
            read_catalog_seal_row,
            verified_seal_digest,
            write_template,
        )

        try:
            if source_root is None:
                record = self.catalog.get_run(run_id, self.owner_id, self.client_id)
                state = str(record.state)
                if state != "COMPLETED":
                    assert_template_source(
                        state=state, declared=1, merged=1, seal_matched=True
                    )
                verification = self.catalog.verify_run(
                    run_id, self.owner_id, self.client_id
                )
                matched = bool(
                    verification.valid
                    and verification.seal_digest_state == "MATCHED"
                    and verification.seal_sha256
                )
                if not matched:
                    assert_template_source(
                        state=state, declared=1, merged=1, seal_matched=False
                    )
                archive = self.catalog.archive(run_id)
                document = assemble_template_from_run_dir(
                    run_id=run_id,
                    run_dir=archive.path,
                    state=state,
                    seal_sha256=str(verification.seal_sha256),
                    seal_matched=True,
                )
            else:
                root = Path(source_root).expanduser().resolve()
                state, recorded = read_catalog_seal_row(root, run_id)
                if str(state).strip().upper() != "COMPLETED":
                    assert_template_source(
                        state=state, declared=1, merged=1, seal_matched=True
                    )
                archive = RunArchive(root, run_id)
                seal = verified_seal_digest(archive, recorded)
                document = assemble_template_from_run_dir(
                    run_id=run_id,
                    run_dir=archive.path,
                    state=state,
                    seal_sha256=seal,
                    seal_matched=True,
                )
            stored = write_template(self.root, document)
        except TemplateError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        except ServiceError:
            raise
        except Exception as exc:
            raise self._translate(exc) from exc
        return {"template": stored}

    def expand_template(
        self,
        template_id: str,
        *,
        request: Mapping[str, Any] | None = None,
        topic_slots: Sequence[str] | None = None,
        width: int | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:
        from .roster import build_roster, seal_roster_member
        from .roster_template import TemplateError, plan_template_start, read_template
        from .search_plan import normalize_search_plan

        client = dict(request or {})
        try:
            requested_search_plan = normalize_search_plan(client["search_plan"]) if "search_plan" in client else None
        except Exception as exc:
            raise self._translate(exc) from exc
        if client.get("preset"):
            raise ServiceError(
                "INVALID_START_ARGS",
                "pass template, preset, or roster, not a combination",
            )
        try:
            document = read_template(self.root, template_id, version)
            plan = plan_template_start(
                document,
                question=str(client.get("question") or ""),
                topic_slots=topic_slots,
                width=width,
                usage_budget=client.get("usage_budget"),
                branch_budget=client.get("branch_budget"),
                context_budget=client.get("context_budget"),
                tool_policy=client.get("tool_policy"),
                search_plan=requested_search_plan,
            )
        except TemplateError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        members: list[dict[str, Any]] = []
        try:
            for snapshot, slot_id, topic in zip(
                plan["snapshots"], plan["slot_ids"], plan["topics"]
            ):
                stored = self.client_catalog.create_profile(snapshot)["profile"]
                members.append(
                    seal_roster_member(
                        member_id=slot_id,
                        profile=stored,
                        focus=topic,
                        mission=str(stored["mission"]),
                        starter_queries=[topic],
                    )
                )
            roster = build_roster(
                roster_id=plan["roster_id"],
                topology=plan["topology"],
                selecting_client=self._selecting_client(),
                members=members,
                selection_reason=plan["selection_reason"],
                panel_non_substitutability_reason=plan["non_substitutability_reason"],
            )
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        merged: dict[str, Any] = {}
        for key in (
            "deliverable",
            "constraints",
            "social_scope",
            "time_window",
            "seed_urls",
            "retrieval",
            "local_sources",
            "lots",
            "owner_context",
            "visibility",
            "verification",
            "campaign",
            "prior_projection_tokens",
        ):
            if key in client and client[key] is not None:
                merged[key] = client[key]
        merged["question"] = plan["question"]
        merged.setdefault(
            "deliverable",
            "Evidence-grounded answer with citations and explicit gaps.",
        )
        client_mode = str(client.get("mode") or "AUTO").upper()
        merged["mode"] = plan["topology"] if client_mode == "AUTO" else client_mode
        merged["usage_budget"] = plan["usage_budget"]
        merged["branch_budget"] = plan["branch_budget"]
        merged["context_budget"] = plan["context_budget"]
        if plan.get("tool_policy"):
            merged["tool_policy"] = plan["tool_policy"]
        merged["search_plan"] = plan["search_plan"]
        merged["template"] = plan["template"]
        parsed = _request(merged)
        return {"request": parsed.to_dict(), "roster": roster}

    def _park_for_owner_inputs(
        self, run_id: str, expanded: Mapping[str, Any]
    ) -> None:
        """Create OWNER_INPUT rows and park the run before any provider call."""

        from .archive import utc_now
        from .models import (
            FOLLOWUP_RESPONSE_SCHEMA,
            InputLifecycleState,
            InputRequestKind,
            PendingInputRequest,
            validate_pending_input_request,
        )

        preset = expanded["preset"]
        missing = {str(key) for key in expanded.get("missing_owner_inputs") or []}
        specs = [
            item
            for item in preset.get("owner_inputs") or []
            if isinstance(item, Mapping) and str(item.get("key")) in missing
        ]
        created_at = utc_now()
        requests = []
        for spec in specs:
            key = str(spec["key"])
            requests.append(
                validate_pending_input_request(
                    PendingInputRequest(
                        request_id=f"input-request:owner-input:{key}",
                        kind=InputRequestKind.OWNER_INPUT,
                        state=InputLifecycleState.OPEN,
                        branch_id="branch:intake",
                        attempt_id="attempt:intake:owner-input",
                        followup_id=f"owner-input:{key}",
                        prompt=str(spec["prompt"]),
                        response_schema=dict(FOLLOWUP_RESPONSE_SCHEMA),
                        created_at=created_at,
                    )
                ).to_dict()
            )
        self.catalog.save_controller_checkpoint(
            run_id,
            {
                "run_id": run_id,
                "state": "WAITING_FOR_INPUT",
                "branches": [],
                "attempts": [],
                "pending_input_requests": requests,
                "input_bindings": [],
            },
            owner_id=self.owner_id,
            client_id=self.client_id,
        )
        self.catalog.update_run(
            run_id,
            state="WAITING_FOR_INPUT",
            owner_id=self.owner_id,
            client_id=self.client_id,
        )

    def _materialize_bound_owner_inputs(self, run_id: str) -> None:
        """Write bound OWNER_INPUT answers into sealed-request owner_context."""

        pending = self.catalog.list_pending_input_requests(
            run_id, owner_id=self.owner_id, client_id=self.client_id
        )
        bindings = {
            str(item.get("request_id")): item
            for item in self.catalog.list_input_bindings(
                run_id, owner_id=self.owner_id, client_id=self.client_id
            )
        }
        additions: list[dict[str, str]] = []
        for request in pending:
            if request.get("kind") != "OWNER_INPUT":
                continue
            if request.get("state") != "BOUND":
                continue
            key = str(request.get("followup_id") or "").rsplit(":", 1)[-1]
            binding = bindings.get(str(request.get("request_id")))
            if not key or not isinstance(binding, Mapping):
                continue
            response = binding.get("response") if isinstance(binding.get("response"), Mapping) else {}
            answer = str(response.get("answer") or "").strip()
            if not answer:
                continue
            additions.append(
                {
                    "provenance": "owner_stated",
                    "statement": f"{key}: {answer}",
                }
            )
        if not additions:
            return
        archive = self.catalog.archive(run_id)
        path = archive.path / "request.v1.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        context = list(payload.get("owner_context") or [])
        existing = {str(row.get("statement")) for row in context if isinstance(row, Mapping)}
        for row in additions:
            if row["statement"] not in existing:
                context.append(row)
        payload["owner_context"] = context
        from .archive import canonical_json

        archive.write_atomic("request.v1.json", canonical_json(payload) + b"\n")

    def resolve_roster(self, **kwargs: Any) -> dict[str, Any]:
        computer = self._usage_computer()
        kwargs.setdefault("usage_lookup", computer.selection_summary_for)
        try:
            return self.client_catalog.resolve_roster(**kwargs)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    @classmethod
    def from_environment(
        cls,
        *,
        root: Path | None = None,
        client_id: str | None = None,
        **kwargs: Any,
    ) -> "ResearchService":
        return cls(
            root=(root or default_archive_root()),
            owner_id=_trusted_identity("RESEARCH_SWARM_OWNER_ID", "local-owner"),
            client_id=_trusted_identity(
                "RESEARCH_SWARM_CLIENT_ID",
                client_id or "local-client",
            ),
            **kwargs,
        )

    def capabilities(self) -> dict[str, Any]:
        from .verification import verify_universal_interface_marker

        provider_context = self._configured_provider_context()
        client_verification = verify_universal_interface_marker(
            root=self.root,
            runtime_version=__version__,
        )
        preset_rows = [
            row
            for row in (self.client_catalog.list_presets().get("presets") or [])
            if isinstance(row, dict) and row.get("preset_id")
        ]
        return {
            "runtime": "research-swarm",
            "output_contract": dict(DETERMINISTIC_OUTPUT_CONTRACT),
            "consumer_reporting_notice": CONSUMER_REPORTING_NOTICE,
            "version": __version__,
            "provider": "grok-cli",
            "provider_kind": provider_context["provider_kind"],
            "test_mode": provider_context["test_mode"],
            "provider_configuration_status": provider_context["status"],
            "requested_model": "grok-4.6",
            "resolved_model_policy": "grok-4.6",
            "observed_backend_model_policy": "grok-4.6-build",
            "model_fallback": False,
            "reasoning_effort": "provider_default",
            "modes": ["AUTO", "SINGLE", "BATCHES", "PANEL"],
            "mode_aliases": {"BATCH": "BATCHES"},
            "capabilities": [
                "DISCOVERY",
                "SOURCE_TRACE",
                "PRIMARY_DOC_ANALYSIS",
                "SCIENTIFIC_METHOD",
                "QUANTITATIVE_ANALYSIS",
                "DOMAIN_ADJUDICATION",
                "ADVERSARIAL_CHECK",
            ],
            "archive_root": str(self.root),
            "satellite_roots": [
                str(catalog.root) for catalog in self._open_satellite_catalogs()
            ],
            # These claims are recomputed from a fail-closed marker binding the
            # installed runtime, archive, U2 receipt, and live client configs.
            "archive_shared": client_verification.verified,
            "archive_shared_status": client_verification.status,
            "private_is_logical_isolation": True,
            "durable_supervisor": client_verification.verified,
            "durable_supervisor_status": client_verification.status,
            "feature_status": {
                "archive_shared": client_verification.status,
                "durable_supervisor": client_verification.status,
            },
            "universal_interface_verification": client_verification.to_dict(),
            "mcp_tasks": False,
            "poll_after_ms": POLL_AFTER_MS,
            "capacity_profile": self.catalog.capacity_profile(),
            "artifact_uri_template": "research://runs/{run_id}/artifacts/{artifact_id}",
            "roster_selection_mode": "CLIENT_SELECTED",
            "roster_required_for_start": True,
            # ADR-0045: an AUTO caller that explicitly asks for controller-owned
            # topology starts LEGACY_DYNAMIC with no roster, and worker
            # branch_proposals grow the run. Every other start still needs one.
            "controller_owned_topology_opt_in": {
                "mode": "AUTO",
                "parameter": "allow_controller_owned_topology",
                "selection_mode": "LEGACY_DYNAMIC",
                "default": False,
                "reachable_from": "python_api_only",
                "guidance": (
                    "MCP and CLI do not accept this parameter. "
                    "Only ResearchService.start_research(..., "
                    "allow_controller_owned_topology=True) does."
                ),
            },
            "owner_context_provenance": sorted(OWNER_CONTEXT_PROVENANCE),
            "local_sources": {
                "request_field": "local_sources",
                "cli_flag": "--local-source",
                "host_frozen": True,
                "worker_receives_paths": False,
                "worker_sandbox_unchanged": True,
            },
            "team_presets": {
                "schema_version": "team-preset.v1",
                "ids": [row["preset_id"] for row in preset_rows],
                "use_when": {
                    str(row["preset_id"]): str(row.get("use_when") or "")
                    for row in preset_rows
                },
            },
            "mcp_advanced_flag": "--advanced",
            "search_plan": {"schema_version": "research-request.v1.3",
                            "values": ["x_first", "parallel", "web_first"],
                            "default": "x_first", "host_web_followup": True},
            "catalog_guidance": ROSTER_REQUIRED_GUIDANCE,
            "lens_origin": {
                "values": ["authored_for_run", "registry", "catalog"],
                "derived_by": "server",
                "roster_schema": "roster.v2",
            },
        }

    def _start_attachment_loader(
        self, parsed: Any, validated_roster: Mapping[str, Any] | None
    ) -> Callable[[], Any] | None:
        if not parsed.local_sources:
            return None
        from .local_sources import MAX_LOCAL_SOURCE_TOTAL_BYTES, freeze_local_sources
        from .lots import assign_lots_to_members, reject_lots_over_budget
        from .models import is_batch_mode

        topology = (
            str(validated_roster.get("topology"))
            if validated_roster is not None
            else parsed.mode.value
        )
        if parsed.lots and not is_batch_mode(topology):
            raise ServiceError(
                "LOTS_ONLY_FOR_BATCHES",
                "lots are only valid for BATCHES; PANEL replicates the full corpus",
            )
        if is_batch_mode(topology) and not parsed.lots:
            raise ServiceError(
                "LOTS_REQUIRED",
                "BATCHES requires declared lots so each causal group stays whole.",
            )
        max_total = MAX_LOCAL_SOURCE_TOTAL_BYTES
        if parsed.lots:
            max_total = len(parsed.lots) * MAX_LOCAL_SOURCE_TOTAL_BYTES
            if validated_roster is not None:
                assign_lots_to_members(
                    parsed.lots, validated_roster.get("members") or []
                )

        def load_local_sources() -> Any:
            frozen = freeze_local_sources(
                parsed.local_sources, max_total_bytes=max_total
            )
            if parsed.lots and frozen is not None:
                reject_lots_over_budget(
                    parsed.lots,
                    {
                        item.request_path: item.canonical_byte_count
                        for item in frozen.sources
                    },
                )
            return frozen

        return load_local_sources

    def _reject_batches_without_lots(
        self, parsed: Any, validated_roster: Mapping[str, Any] | None
    ) -> None:
        """Reject a BATCHES roster that has no lots and no local files.

        Local files keep the existing ``LOTS_REQUIRED`` message inside
        ``_start_attachment_loader``. This path is web retrieval, or any
        other request that brings no ``local_sources``.
        """

        if validated_roster is None or parsed.lots or parsed.local_sources:
            return
        from .models import is_batch_mode

        if not is_batch_mode(str(validated_roster.get("topology") or "")):
            return
        member_ids = [
            str(member.get("member_id"))
            for member in (validated_roster.get("members") or [])
            if isinstance(member, Mapping) and str(member.get("member_id") or "").strip()
        ]
        named = ", ".join(member_ids) if member_ids else "(no member_id)"
        raise ServiceError(
            "LOTS_REQUIRED",
            "BATCHES roster members "
            f"{named} have no lots. Each lot must declare seed_urls or local documents.",
        )

    def _preflight_usage_and_campaign(
        self,
        parsed: Any,
        request_dict: Mapping[str, Any],
        validated_roster: Mapping[str, Any] | None,
        *,
        idempotency_key: str,
        prior_campaign: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        from .usage_budget import (
            USAGE_BUDGET_EXCEEDED,
            collect_sealed_usage_samples,
            estimate_usage,
            reject_width_without_explicit_ceiling,
            roster_member_count,
        )

        campaign = parsed.campaign
        if prior_campaign and not campaign:
            raise ServiceError(
                "CAMPAIGN_REQUIRED_FOR_CONTINUATION",
                "the prior run is campaign-bound; continue_research must declare "
                "the same campaign id/digest and a new cell_slot",
            )
        if prior_campaign and campaign:
            if str(campaign.get("id")) != str(prior_campaign.get("id")):
                raise ServiceError(
                    "CAMPAIGN_POLICY_MISMATCH",
                    "continue_research cannot switch campaign id",
                )
            if str(campaign.get("policy_digest")) != str(prior_campaign.get("policy_digest")):
                raise ServiceError(
                    "CAMPAIGN_POLICY_MISMATCH",
                    "continue_research must echo the sealed campaign policy_digest",
                )
        member_count = roster_member_count(validated_roster)
        try:
            reject_width_without_explicit_ceiling(
                member_count, parsed.usage_budget or {}
            )
            estimate_roster = validated_roster
            if estimate_roster is None:
                estimate_roster = {"members": [{}]}
            estimate = estimate_usage(
                request=request_dict,
                roster=estimate_roster,
                samples=collect_sealed_usage_samples(
                    self.catalog, self.owner_id, self.client_id
                ),
            )
            if validated_roster is None:
                estimate["member_count"] = 0
                estimate["roster_absent"] = True
        except Exception as exc:
            raise self._translate(exc) from exc
        if estimate["exceeds_ceiling"] and not estimate["acknowledge_over_estimate"]:
            raise ServiceError(
                USAGE_BUDGET_EXCEEDED,
                "projected {projected} tokens exceed usage_budget.max_total_tokens "
                "{ceiling}; set acknowledge_over_estimate true to pass preflight "
                "(runtime cutoff still applies) or raise max_total_tokens".format(
                    projected=estimate["known_projection_tokens"],
                    ceiling=estimate["ceiling"],
                ),
            )
        campaign_reservation = None
        if campaign:
            from .campaign_policy import CampaignReservationError
            if estimate.get("projection_complete") is False:
                raise ServiceError("HOST_COST_UNMEASURED",
                    "Host follow-up cost is unmeasured; a complete campaign token reservation cannot be made.")

            try:
                campaign_reservation = self.catalog.reserve_campaign_start(
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                    campaign=campaign,
                    member_count=member_count,
                    estimated_tokens=int(estimate["projected_total"]),
                    idempotency_key=idempotency_key,
                )
            except CampaignReservationError as exc:
                raise ServiceError(exc.code, exc.message) from exc
        return estimate, campaign_reservation

    def start_research(
        self,
        request: Mapping[str, Any],
        *,
        idempotency_key: str,
        roster: Mapping[str, Any] | None = None,
        allow_controller_owned_topology: bool = False,
        preset: str | None = None,
        owner_inputs: Mapping[str, str] | None = None,
        per_case: bool = False,
        preset_version: str | None = None,
        template: str | None = None,
        topic_slots: Sequence[str] | None = None,
        width: int | None = None,
        template_version: str | None = None,
    ) -> dict[str, Any]:
        candidate_configuration = self._candidate_snapshot()
        exclusive = [name for name, present in (
            ("template", template),
            ("preset", preset),
            ("roster", roster is not None),
        ) if present]
        if len(exclusive) > 1:
            raise ServiceError(
                "INVALID_START_ARGS",
                "pass template, preset, or roster, not a combination",
            )
        caller_search_plan = "search_plan" in request
        caller_schema = request.get("schema_version")
        expanded: dict[str, Any] | None = None
        if template:
            expanded_template = self.expand_template(
                template,
                request=request,
                topic_slots=topic_slots,
                width=width,
                version=template_version,
            )
            request = expanded_template["request"]
            roster = expanded_template["roster"]
        if preset:
            expanded = self.expand_preset(
                preset,
                request=request,
                owner_inputs=owner_inputs,
                per_case=per_case,
                version=preset_version,
            )
            request = expanded["request"]
            roster = expanded["roster"]
        parsed = _request(request)
        request_dict = _request_dict(parsed)
        self._require_native_workflow_candidate(request_dict)
        validated_roster = self._start_roster(
            roster,
            request=request_dict,
            allow_controller_owned_topology=allow_controller_owned_topology,
        )
        replay_request = request
        if template and not caller_search_plan:
            # expand_template returns today's sealed form. Its automatic plan
            # must not change a pre-upgrade mutation's original payload.
            replay_request = {key: value for key, value in request.items() if key != "search_plan"}
            if caller_schema is None:
                replay_request.pop("schema_version", None)
            else:
                replay_request["schema_version"] = caller_schema
        try:
            replay = self.catalog.legacy_start_replay(
                replay_request, self.owner_id, self.client_id, idempotency_key, roster=validated_roster,
                provider_configuration=candidate_configuration)
        except Exception as exc:
            raise self._translate(exc) from exc
        if replay is not None:
            return self._run_response(replay)
        from .tool_policy import unknown_tool_policy_members

        unknown_members = unknown_tool_policy_members(
            request_dict.get("tool_policy")
            if isinstance(request_dict.get("tool_policy"), Mapping)
            else None,
            list((validated_roster or {}).get("members") or [])
            if isinstance(validated_roster, Mapping)
            else [],
        )
        if unknown_members:
            raise ServiceError(
                "TOOL_POLICY_UNKNOWN_MEMBER",
                f"tool_policy.members names unknown member_id(s): {unknown_members}",
            )
        from .search_plan import resolve_search_plan
        try:
            search_plan = resolve_search_plan(request_dict, validated_roster)
        except Exception as exc:
            raise self._translate(exc) from exc
        local_source_loader = self._start_attachment_loader(
            parsed, validated_roster
        )
        self._reject_batches_without_lots(parsed, validated_roster)
        estimate, campaign_reservation = self._preflight_usage_and_campaign(
            parsed,
            request_dict,
            validated_roster,
            idempotency_key=idempotency_key,
        )
        mode_note = self._mode_resolution_note(request_dict, validated_roster)
        try:
            record = self.catalog.start_run(
                request_dict,
                owner_id=self.owner_id,
                client_id=self.client_id,
                idempotency_key=idempotency_key,
                roster=validated_roster,
                local_source_loader=local_source_loader,
                **({"provider_configuration": candidate_configuration}
                   if candidate_configuration is not None else {}),
            )
        except Exception as exc:
            if parsed.campaign:
                self.catalog.release_campaign_start(
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                    campaign_id=str(parsed.campaign["id"]),
                    cell_slot=str(parsed.campaign["cell_slot"]),
                )
            raise self._translate(exc) from exc
        if parsed.campaign:
            self.catalog.bind_campaign_cell_run(
                owner_id=self.owner_id,
                client_id=self.client_id,
                campaign_id=str(parsed.campaign["id"]),
                cell_slot=str(parsed.campaign["cell_slot"]),
                run_id=record.run_id,
            )
        self._write_mode_resolution(record.run_id, mode_note)
        self._write_usage_estimate(
            record.run_id,
            estimate,
            campaign_reservation=campaign_reservation,
        )
        parked = False
        if (
            expanded
            and expanded.get("missing_owner_inputs")
            and not expanded.get("per_case")
        ):
            self._park_for_owner_inputs(record.run_id, expanded)
            parked = True
        response = (
            self.get_research(record.run_id) if parked else self._run_response(record)
        )
        response["roster_sha256"] = (
            validated_roster["roster_sha256"] if validated_roster is not None else None
        )
        response["selection_mode"] = (
            validated_roster["selection_mode"]
            if validated_roster is not None
            else "LEGACY_DYNAMIC"
        )
        if response["state"] not in TERMINAL_STATES and not parked:
            self._launcher(response["run_id"])
        response["context_budget"] = self._intake_context_budget(response["run_id"])
        response["retrieval"] = self._retrieval_notice(request)
        response["usage_estimate"] = estimate
        response["search_plan"] = search_plan
        return response

    def _load_terminal_record(
        self,
        catalog: Any,
        record: Any,
        run_id: str,
        satellite: bool,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        from .catalog import Catalog
        from .models import CatalogError
        from .research_record import (
            RECORD_ARTIFACT_ID,
            RECORD_RELATIVE_PATH,
            parse_canonical_record,
        )

        owner_id, client_id = self._catalog_scope(satellite)
        try:
            recorded = Catalog._recorded_seal_digest(record)
            if recorded:
                from .archive import (
                    anchored_seal_inventory,
                    read_inventoried_bytes,
                )

                inventory = anchored_seal_inventory(catalog.archive(run_id), recorded)
                if RECORD_RELATIVE_PATH not in inventory:
                    return None, None
                raw = read_inventoried_bytes(
                    catalog.archive(run_id),
                    RECORD_RELATIVE_PATH,
                    inventory,
                )
                return parse_canonical_record(raw), {
                    "seal_sha256": recorded,
                    "seal_digest_state": "MATCHED",
                }
            try:
                artifact = catalog.read_artifact(
                    run_id,
                    RECORD_ARTIFACT_ID,
                    owner_id=owner_id,
                    client_id=client_id,
                )
            except CatalogError:
                return None, None
            return parse_canonical_record(artifact["content"]), {
                "seal_sha256": None,
                "seal_digest_state": "UNRECORDED_LEGACY",
            }
        except Exception as exc:
            raise self._translate(exc) from exc

    def _seal_verified_record_bytes(
        self, catalog: Any, record: Any, run_id: str
    ) -> bytes | None:
        from .archive import read_path_against_recorded_seal
        from .catalog import Catalog
        from .research_record import RECORD_RELATIVE_PATH

        recorded = Catalog._recorded_seal_digest(record)
        if not recorded:
            return None
        try:
            return read_path_against_recorded_seal(
                catalog.archive(run_id),
                RECORD_RELATIVE_PATH,
                recorded,
            )
        except Exception as exc:
            raise self._translate(exc) from exc

    def _terminal_artifact_refs(self, run_id: str) -> dict[str, Any]:
        # get_research already loaded the verified record for its contract.
        listed = self.list_artifacts(run_id, _with_output_contract=False)
        by_id = {
            str(item.get("artifact_id") or ""): item
            for item in listed.get("artifacts") or []
            if isinstance(item, Mapping)
        }
        refs: dict[str, Any] = {}
        for name, artifact_id in _CLIENT_ARTIFACTS:
            item = by_id.get(artifact_id)
            if item is None:
                continue
            refs[name] = {
                "artifact_id": artifact_id,
                "uri": item.get("uri") or self._artifact_uri(run_id, artifact_id),
            }
        return refs

    def get_research(
        self, run_id: str, *, include_record: bool = False
    ) -> dict[str, Any]:
        catalog, record, satellite = self._resolve_run(run_id)
        if not satellite and self._cancel_without_live_lease(record):
            self._finalize_orphaned_cancel(run_id)
            record = self._get(run_id)
        response = self._run_response(record, catalog=catalog, satellite=satellite)
        if response["state"] in TERMINAL_STATES:
            parsed, seal = self._load_terminal_record(
                catalog, record, run_id, satellite
            )
            if seal is not None:
                response["record_seal"] = seal
            if parsed is not None:
                from .research_record import research_client_summary

                response["research_summary"] = research_client_summary(parsed)
                response["output_contract"] = _recorded_output_contract(parsed)
                if include_record:
                    response["research_record"] = parsed
            response["artifacts"] = self._terminal_artifact_refs(run_id)
            if (
                not include_record
                and _utf8_json_bytes(response) >= GET_RESEARCH_MAX_BYTES
            ):
                # The controller result is the multi-MB body. Keep the small
                # status fields; the summary and artifact URIs name the brief.
                full_result = response.get("result")
                if isinstance(full_result, Mapping):
                    response["result"] = _compact_result(full_result)
                if _utf8_json_bytes(response) >= GET_RESEARCH_MAX_BYTES:
                    response.pop("result", None)
                if _utf8_json_bytes(response) >= GET_RESEARCH_MAX_BYTES:
                    response.pop("roster_members", None)
        if response["state"] not in TERMINAL_STATES:
            owner_id, client_id = self._catalog_scope(satellite)
            try:
                checkpoint = catalog.load_checkpoint(
                    run_id,
                    owner_id=owner_id,
                    client_id=client_id,
                )
            except Exception as exc:
                raise self._translate(exc) from exc
            if isinstance(checkpoint, Mapping):
                self._apply_provider_context(response, checkpoint)
                response["progress"] = self._compact_progress(run_id, checkpoint)
                try:
                    durable_requests = catalog.list_pending_input_requests(
                        run_id,
                        owner_id=owner_id,
                        client_id=client_id,
                    )
                except Exception as exc:
                    raise self._translate(exc) from exc
                response["progress"]["input_required"] = [
                    dict(item)
                    for item in durable_requests
                    if item.get("state") == "OPEN"
                ]
                response["progress"]["bound_inputs_awaiting_resume"] = sum(
                    item.get("state") == "BOUND" for item in durable_requests
                )
                if response["progress"].get("input_required"):
                    response["input_required"] = list(
                        response["progress"]["input_required"]
                    )
            if not satellite and self._run_needs_recovery(record):
                state = str(response["state"])
                if (
                    state in _IN_FLIGHT_RECOVERY_STATES
                    and self._live_engine_mismatch(run_id) is not None
                ):
                    # Recovery is refused in this process. A detached supervisor
                    # is what left these runs RUNNING with an empty log.
                    try:
                        self.supervise(run_id)
                    except ServiceError as exc:
                        if exc.code != "ENGINE_IDENTITY_MISMATCH":
                            raise
                    response = self._run_response(
                        self._get(run_id),
                        catalog=catalog,
                        satellite=satellite,
                    )
                elif not self._has_engine_identity_mismatch(run_id, record):
                    self._launcher(run_id)
                    response["recovery_requested"] = True
        return response

    def provide_research_input(
        self,
        run_id: str,
        response: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(response, Mapping) or set(response) != {"request_id", "response"}:
            raise ServiceError(
                "INVALID_RESEARCH_INPUT",
                "response must contain exactly request_id and a typed response object",
            )
        try:
            result = self.catalog.add_input(
                run_id,
                self.owner_id,
                dict(response),
                idempotency_key,
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        result_value = _plain(result) if not isinstance(result, dict) else dict(result)
        result_value.pop("_idempotency_replay", None)
        record = self._get(run_id)
        return {"run": self._run_response(record), "input": result_value}

    def resume_research(self, run_id: str, *, idempotency_key: str) -> dict[str, Any]:
        current = self._get(run_id)
        if str(_plain(current).get("state")) in TERMINAL_STATES:
            try:
                mutation = self.catalog.get_mutation(
                    self.owner_id, "resume_research", idempotency_key
                )
            except Exception as exc:
                raise self._translate(exc) from exc
            if mutation is None:
                raise ServiceError(
                    "TERMINAL_RUN_IMMUTABLE",
                    "resume_research only accepts a PAUSED run; use continue_research",
                )
        else:
            self._assert_run_candidate_binding(run_id)
        try:
            record, launch = self.catalog.prepare_resume(
                run_id,
                self.owner_id,
                idempotency_key,
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        self._materialize_bound_owner_inputs(run_id)
        if launch:
            self._launcher(run_id)
        # Exact replays deliberately read the live record after the original
        # launch instead of returning the mutation's stale launch-time state.
        return self._run_response(self._get(run_id))

    def continue_research(
        self,
        run_id: str,
        request: Mapping[str, Any],
        *,
        idempotency_key: str,
        roster: Mapping[str, Any] | None = None,
        roster_sha256: str | None = None,
    ) -> dict[str, Any]:
        candidate_configuration = self._candidate_snapshot()
        prior_run = self._get(run_id)
        prior_request = (
            prior_run.request
            if isinstance(getattr(prior_run, "request", None), Mapping)
            else {}
        )
        from .usage_budget import (
            continuation_ceiling_notice,
            inherit_parent_explicit_ceiling,
        )

        request_in, inherited_ceiling = inherit_parent_explicit_ceiling(
            request, prior_request
        )
        legacy_request_in = dict(request_in)
        if "search_plan" not in request_in and "search_plan" in prior_request:
            request_in = {**request_in, "search_plan": deepcopy(prior_request["search_plan"])}
        parsed = _request(request_in)
        try:
            prior = self.catalog.load_roster(run_id)
        except Exception as exc:
            raise self._translate(exc) from exc
        if roster is not None:
            validated_roster = self._require_roster(roster)
        elif prior is None:
            raise ServiceError("ROSTER_REQUIRED", _CONTINUE_ROSTER_REQUIRED)
        elif roster_sha256 is not None and prior.get("roster_sha256") != roster_sha256:
            raise ServiceError(
                "ROSTER_MISMATCH",
                "roster_sha256 does not match the prior run roster",
            )
        else:
            validated_roster = self._require_roster(prior)
        try:
            replay = self.catalog.legacy_start_replay(
                legacy_request_in, self.owner_id, self.client_id, idempotency_key,
                roster=validated_roster, operation="continue_research", continuation_of=run_id,
                provider_configuration=candidate_configuration)
        except Exception as exc:
            raise self._translate(exc) from exc
        if replay is not None:
            return self._run_response(replay)
        request_dict = _request_dict(parsed)
        from .search_plan import resolve_search_plan
        try:
            search_plan = resolve_search_plan(request_dict, validated_roster)
        except Exception as exc:
            raise self._translate(exc) from exc
        prior_campaign = None
        if isinstance(prior_request, Mapping) and isinstance(prior_request.get("campaign"), Mapping):
            prior_campaign = prior_request["campaign"]
        local_source_loader = self._start_attachment_loader(parsed, validated_roster)
        estimate, campaign_reservation = self._preflight_usage_and_campaign(
            parsed,
            request_dict,
            validated_roster,
            idempotency_key=idempotency_key,
            prior_campaign=prior_campaign,
        )
        mode_note = self._mode_resolution_note(request_dict, validated_roster)
        try:
            record = self.catalog.continue_run(
                request_dict,
                owner_id=self.owner_id,
                client_id=self.client_id,
                idempotency_key=idempotency_key,
                continuation_of=run_id,
                roster=validated_roster,
                local_source_loader=local_source_loader,
                **({"provider_configuration": candidate_configuration}
                   if candidate_configuration is not None else {}),
            )
        except Exception as exc:
            if parsed.campaign:
                self.catalog.release_campaign_start(
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                    campaign_id=str(parsed.campaign["id"]),
                    cell_slot=str(parsed.campaign["cell_slot"]),
                )
            raise self._translate(exc) from exc
        if parsed.campaign:
            self.catalog.bind_campaign_cell_run(
                owner_id=self.owner_id,
                client_id=self.client_id,
                campaign_id=str(parsed.campaign["id"]),
                cell_slot=str(parsed.campaign["cell_slot"]),
                run_id=record.run_id,
            )
        self._write_mode_resolution(record.run_id, mode_note)
        self._write_usage_estimate(
            record.run_id,
            estimate,
            campaign_reservation=campaign_reservation,
        )
        response = self._run_response(record)
        response["roster_sha256"] = validated_roster["roster_sha256"]
        response["selection_mode"] = validated_roster["selection_mode"]
        ingest = self._prior_ingest(
            prior_run,
            projection_tokens=request_dict.get("prior_projection_tokens"),
        )
        if ingest is not None:
            from .research_record import (
                PRIOR_RECORD_RELATIVE_PATH,
                write_prior_research_record,
            )

            archive = self.catalog.archive(response["run_id"])
            dest = archive.path / PRIOR_RECORD_RELATIVE_PATH
            if not dest.is_file() and not archive.sealed:
                write_prior_research_record(archive, ingest)
        if response["state"] not in TERMINAL_STATES:
            self._launcher(response["run_id"])
        response["context_budget"] = self._intake_context_budget(response["run_id"])
        response["retrieval"] = self._retrieval_notice(request)
        response["usage_estimate"] = estimate
        response["usage_ceiling"] = continuation_ceiling_notice(
            sealed_budget=parsed.usage_budget or {},
            parent_request=prior_request,
            inherited=inherited_ceiling,
        )
        response["search_plan"] = search_plan
        return response

    def cancel_research(self, run_id: str, *, idempotency_key: str) -> dict[str, Any]:
        try:
            record = self.catalog.request_cancel(
                run_id,
                self.owner_id,
                idempotency_key,
                reason="requested through public adapter",
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        return self._run_response(record)

    def list_runs(self, *, limit: int = 20, state: str | None = None) -> dict[str, Any]:
        if limit < 1 or limit > 200:
            raise ServiceError("INVALID_LIMIT", "limit must be between 1 and 200")
        per_catalog = min(1000, max(limit, 200))
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        try:
            records = self.catalog.list_runs(
                owner_id=self.owner_id,
                client_id=self.client_id,
                limit=per_catalog,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        for record in records:
            if self._cancel_without_live_lease(record):
                orphan_id = str(_plain(record)["run_id"])
                self._finalize_orphaned_cancel(orphan_id)
                record = self._get(orphan_id)
            response = self._run_response(record, catalog=self.catalog, satellite=False)
            seen.add(response["run_id"])
            merged.append(response)
        catalogs, warnings = self._satellite_scope()
        for catalog in catalogs:
            try:
                extra = catalog.list_runs(
                    owner_id=None,
                    client_id=None,
                    limit=per_catalog,
                )
            except Exception as exc:
                warnings.append({"root": str(catalog.root), "reason": str(exc)})
                continue
            for record in extra:
                response = self._run_response(record, catalog=catalog, satellite=True)
                if response["run_id"] in seen:
                    continue
                seen.add(response["run_id"])
                merged.append(response)
        merged.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        if state is not None:
            wanted = state.upper()
            merged = [run for run in merged if run["state"] == wanted]
        return {"runs": merged[:limit], "warnings": warnings}

    def _seal_inventory_for_run(
        self,
        catalog: Any,
        run_id: str,
        owner_id: str | None,
        client_id: str | None,
        cache: dict[tuple[str, str], tuple[str | None, Mapping[str, Mapping[str, Any]] | None]],
    ) -> tuple[str | None, Mapping[str, Mapping[str, Any]] | None]:
        key = (str(getattr(catalog, "root", "")), run_id)
        if key in cache:
            return cache[key]
        if not run_id:
            cache[key] = (None, None)
            return cache[key]
        from .archive import anchored_seal_inventory
        from .catalog import Catalog

        try:
            record = catalog.get_run(run_id, owner_id=owner_id, client_id=client_id)
            recorded = Catalog._recorded_seal_digest(record)
            if not recorded:
                cache[key] = (None, None)
                return cache[key]
            inventory = anchored_seal_inventory(catalog.archive(run_id), recorded)
        except Exception:
            cache[key] = (None, None)
            return cache[key]
        cache[key] = (recorded, inventory)
        return cache[key]

    def _resolve_evidence_match(
        self,
        catalog: Any,
        item: Mapping[str, Any],
        inventory: Mapping[str, Mapping[str, Any]] | None,
        recorded: str | None,
    ) -> dict[str, Any]:
        from .archive import read_inventoried_bytes, sha256_bytes
        from .catalog import _storage_name

        value = dict(item)
        value.pop("artifact_id", None)
        value.pop("artifact_sha256", None)
        if not recorded or inventory is None:
            value["index_only"] = True
            return value
        evidence_id = str(value.get("evidence_id") or "")
        relative = f"runtime/evidence/{_storage_name(evidence_id, 'evidence')}"
        try:
            raw = read_inventoried_bytes(
                catalog.archive(str(value.get("run_id") or "")),
                relative,
                inventory,
            )
        except Exception:
            value["index_only"] = True
            return value
        try:
            durable = json.loads(raw)
        except json.JSONDecodeError:
            value["index_only"] = True
            return value
        if not isinstance(durable, Mapping) or not isinstance(durable.get("text"), str):
            value["index_only"] = True
            return value
        value["text"] = durable["text"]
        value["source_uri"] = durable.get("source_uri")
        payload = durable.get("payload")
        value["payload"] = dict(payload) if isinstance(payload, Mapping) else payload
        value["index_only"] = False
        value["artifact_sha256"] = sha256_bytes(raw)
        return value

    def search_evidence(
        self,
        query: str,
        *,
        run_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        if not query.strip():
            raise ServiceError("INVALID_QUERY", "query must be non-empty")
        if limit < 1 or limit > 200:
            raise ServiceError("INVALID_LIMIT", "limit must be between 1 and 200")
        cache: dict[
            tuple[str, str],
            tuple[str | None, Mapping[str, Mapping[str, Any]] | None],
        ] = {}
        if run_id:
            catalog, _record, satellite = self._resolve_run(run_id)
            owner_id, client_id = self._catalog_scope(satellite)
            try:
                matches = catalog.search_evidence(
                    query,
                    owner_id=owner_id,
                    run_id=run_id,
                    limit=limit,
                    client_id=client_id,
                )
            except Exception as exc:
                raise self._translate(exc) from exc
            recorded, inventory = self._seal_inventory_for_run(
                catalog, run_id, owner_id, client_id, cache
            )
            _satellites, warnings = self._satellite_scope()
            return {
                "query": query,
                "matches": [
                    self._resolve_evidence_match(
                        catalog,
                        _plain(item) if not isinstance(item, dict) else item,
                        inventory,
                        recorded,
                    )
                    for item in matches
                ],
                "warnings": warnings,
            }
        merged: list[dict[str, Any]] = []
        seen: set[tuple[Any, Any]] = set()
        satellites, warnings = self._satellite_scope()
        catalogs: list[tuple[Any, str | None, str | None]] = [
            (self.catalog, self.owner_id, self.client_id)
        ]
        catalogs.extend((catalog, None, None) for catalog in satellites)
        for catalog, owner_id, client_id in catalogs:
            try:
                matches = catalog.search_evidence(
                    query,
                    owner_id=owner_id,
                    run_id=None,
                    limit=limit,
                    client_id=client_id,
                )
            except Exception as exc:
                if catalog is not self.catalog:
                    warnings.append({"root": str(catalog.root), "reason": str(exc)})
                continue
            for item in matches:
                value = _plain(item) if not isinstance(item, dict) else dict(item)
                identity = (value.get("run_id"), value.get("evidence_id"))
                if identity in seen:
                    continue
                seen.add(identity)
                recorded, inventory = self._seal_inventory_for_run(
                    catalog, str(value.get("run_id") or ""), owner_id, client_id, cache
                )
                merged.append(
                    self._resolve_evidence_match(catalog, value, inventory, recorded)
                )
        def _rank(item: Mapping[str, Any]) -> float:
            rank = item.get("rank")
            try:
                return float(rank)
            except (TypeError, ValueError):
                return 1e9

        merged.sort(key=_rank)
        return {"query": query, "matches": merged[:limit], "warnings": warnings}

    def list_artifacts(self, run_id: str, *, _with_output_contract: bool = True) -> dict[str, Any]:
        catalog, _record, satellite = self._resolve_run(run_id)
        owner_id, client_id = self._catalog_scope(satellite)
        try:
            artifacts = catalog.list_artifacts(
                run_id,
                owner_id=owner_id,
                client_id=client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        rendered = []
        for item in artifacts:
            value = _plain(item) if not isinstance(item, dict) else dict(item)
            artifact_id = str(value.get("artifact_id") or value.get("id") or "")
            value["artifact_id"] = artifact_id
            value["uri"] = self._artifact_uri(run_id, artifact_id)
            rendered.append(value)
        parsed = None
        if _with_output_contract and str(_plain(_record).get("state", "")).upper() in TERMINAL_STATES:
            parsed, _seal = self._load_terminal_record(catalog, _record, run_id, satellite)
        response = {
            "run_id": run_id,
            "artifacts": rendered,
            "consumer_reporting_notice": CONSUMER_REPORTING_NOTICE,
            "archive_root": str(catalog.root),
            "satellite": satellite,
        }
        if _with_output_contract:
            response["output_contract"] = _recorded_output_contract(parsed)
        return response

    def read_artifact(
        self,
        run_id: str,
        artifact_id: str,
        *,
        offset: int = 0,
        length: int = DEFAULT_ARTIFACT_CHUNK_BYTES,
    ) -> dict[str, Any]:
        if offset < 0:
            raise ServiceError("INVALID_ARTIFACT_RANGE", "offset must be non-negative")
        if length < 1 or length > MAX_ARTIFACT_CHUNK_BYTES:
            raise ServiceError(
                "INVALID_ARTIFACT_RANGE",
                f"length must be between 1 and {MAX_ARTIFACT_CHUNK_BYTES} bytes",
            )
        catalog, run_record, satellite = self._resolve_run(run_id)
        owner_id, client_id = self._catalog_scope(satellite)
        try:
            artifact = catalog.read_artifact(
                run_id,
                artifact_id,
                owner_id=owner_id,
                client_id=client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        value = _plain(artifact) if not isinstance(artifact, dict) else dict(artifact)
        raw = value.pop("content", value.pop("bytes", value.pop("data", None)))
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if artifact_id == "research-record-v1":
            sealed = self._seal_verified_record_bytes(catalog, run_record, run_id)
            if sealed is not None:
                raw = sealed
        if isinstance(raw, bytes):
            total_size = len(raw)
            chunk = raw[offset : offset + length]
            next_offset = offset + len(chunk)
            value["data_base64"] = base64.b64encode(chunk).decode("ascii")
            value["offset"] = offset
            value["length"] = len(chunk)
            value["total_size"] = total_size
            value["next_offset"] = None if next_offset >= total_size else next_offset
            value["eof"] = next_offset >= total_size
        value["run_id"] = run_id
        value["artifact_id"] = artifact_id
        value["uri"] = self._artifact_uri(run_id, artifact_id)
        return value

    def _compact_progress(
        self,
        run_id: str,
        checkpoint: Mapping[str, Any],
    ) -> dict[str, Any]:
        branches = checkpoint.get("branches", [])
        attempts = checkpoint.get("attempts", [])
        coverage = checkpoint.get("coverage", [])
        followups = checkpoint.get("followups", [])
        input_requests = checkpoint.get("pending_input_requests", [])
        progress: dict[str, Any] = {
            "route_mode": checkpoint.get("route_mode", "SINGLE"),
            "route_reason": checkpoint.get("route_reason"),
            "branches": [
                {
                    key: branch.get(key)
                    for key in (
                        "branch_id",
                        "parent_branch_id",
                        "capability",
                        "status",
                        "stop_reason",
                        "next_possible_step",
                    )
                }
                for branch in branches
                if isinstance(branch, Mapping)
            ],
            "attempt_counts": {
                status: sum(
                    isinstance(attempt, Mapping) and attempt.get("status") == status
                    for attempt in attempts
                )
                for status in (
                    "PLANNED",
                    "RUNNING",
                    "COMPLETED",
                    "FAILED",
                    "AMBIGUOUS",
                    "BLOCKED_MODEL_OR_TRACE",
                    "CANCELLED",
                )
            },
            "coverage_count": len(coverage) if isinstance(coverage, list) else 0,
            "followups": [
                dict(item)
                for item in followups
                if isinstance(item, Mapping)
            ],
            "input_required": [
                dict(item)
                for item in input_requests
                if isinstance(item, Mapping) and item.get("state") == "OPEN"
            ],
            "bound_inputs_awaiting_resume": sum(
                isinstance(item, Mapping) and item.get("state") == "BOUND"
                for item in input_requests
            ),
            "evidence_count": len(checkpoint.get("evidence", [])),
            "source_count": len(checkpoint.get("sources", [])),
            # Absences travel with the documents they were bounded to, so a
            # reader never has to take the prose summary's word for one.
            "bounded_absences": [
                dict(item)
                for item in checkpoint.get("absence_ledger", [])
                if isinstance(item, Mapping)
            ],
            "search_breadth_challenges": [
                dict(item)
                for item in checkpoint.get("search_breadth_challenges", [])
                if isinstance(item, Mapping)
            ],
        }
        events_path = self.catalog.archive(run_id).events_path
        try:
            lines = [line for line in events_path.read_bytes().splitlines() if line.strip()]
            if lines:
                event = json.loads(lines[-1])
                progress["last_event"] = {
                    key: event.get(key)
                    for key in ("sequence", "event_id", "event_type", "occurred_at")
                }
        except (OSError, json.JSONDecodeError):
            pass
        return progress

    @staticmethod
    def _owner_context_section(result: Mapping[str, Any]) -> str:
        """Print who asserted each line of the profile the run aimed at.

        A run steered by a profile is only as good as that profile, and the
        reader is the only one who can tell whether a guessed line is right.
        Printing the guesses separately is what makes that check possible
        without reading the intake payload.
        """

        request = result.get("request")
        rows = [
            row
            for row in (request.get("owner_context", []) if isinstance(request, Mapping) else [])
            if isinstance(row, Mapping) and row.get("statement")
        ]
        if not rows:
            return ""
        stated = [row for row in rows if row.get("provenance") == "owner_stated"]
        guessed = [row for row in rows if row.get("provenance") != "owner_stated"]
        lines = ["", "## Who this was researched for", ""]
        if stated:
            lines.append("Stated by you:")
            lines.append("")
            lines.extend(f"- {row['statement']}" for row in stated)
            lines.append("")
        if guessed:
            lines.append(
                "Assumed on your behalf — this run was steered by these, so correct "
                "any that are wrong:"
            )
            lines.append("")
            for row in guessed:
                origin = row.get("source_ref")
                suffix = f" (from {origin})" if origin else ""
                lines.append(f"- {row['statement']}{suffix}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _absence_section(result: Mapping[str, Any]) -> str:
        """Append each absence with the exact material it was measured against.

        The synthesis paragraph is written by the worker and can widen an
        absence the ledger stated narrowly. Printing the ledger's own version
        underneath means the wider sentence can never stand unaccompanied.
        """

        rows = [
            row
            for row in result.get("absence_ledger", [])
            if isinstance(row, Mapping)
        ]
        if not rows:
            return ""
        lines = [
            "",
            "## What was looked at, and only that",
            "",
            "Each line below states something a source does not say, followed by",
            "every source actually read for it. None of them is evidence about",
            "material nobody opened.",
            "",
        ]
        for row in rows:
            lines.append(f"- {row.get('claim_text')}")
            for source in row.get("checked_sources", []):
                if isinstance(source, Mapping) and source.get("url"):
                    lines.append(f"  - read: {source['url']}")
        challenges = [
            row
            for row in result.get("search_breadth_challenges", [])
            if isinstance(row, Mapping)
        ]
        if challenges:
            lines.extend(["", "### Unresolved after asking few parties", ""])
            for row in challenges:
                domains = ", ".join(row.get("authority_domains") or []) or "none"
                lines.append(f"- {row.get('claim_id')} — publishers read: {domains}")
        return "\n".join(lines) + "\n"

    @staticmethod
    def _followup_notes_section(result: Mapping[str, Any]) -> str:
        """Print unanswered gaps as end notes. They did not pause the run."""

        rows = [
            row
            for row in result.get("followups", [])
            if isinstance(row, Mapping) and row.get("state") == "requested"
        ]
        if not rows:
            return ""
        lines = [
            "",
            "## Notes for a later run",
            "",
            "These did not pause the run. Answer them only if you want a second pass.",
            "",
        ]
        for row in rows:
            action = str(row.get("exact_action") or row.get("gap") or "").strip()
            if action:
                lines.append(f"- {action}")
        if len(lines) == 5:
            return ""
        return "\n".join(lines) + "\n"

    @staticmethod
    def _ledger_findings_section(result: Mapping[str, Any]) -> str:
        """One canonical answer per question; other lenses stay as named backup.

        The canonical integrates every lens that answered that question. Backups
        remain audit copies, not the missing half of the answer. Disagreement is
        stated; the strongest dissent is kept. No invented consensus. Each
        rendered assertion prints its bound URL and any ledger-declared
        epistemic fields; missing fields stay silent.
        """

        claims = [
            row
            for row in result.get("claims", [])
            if isinstance(row, Mapping) and str(row.get("text") or "").strip()
        ]
        if not claims:
            return ""
        latest: dict[str, str] = {}
        for event in result.get("ledger_revisions", []):
            if not isinstance(event, Mapping):
                continue
            claim_id = event.get("claim_id")
            disposition = event.get("disposition")
            if isinstance(claim_id, str) and isinstance(disposition, str):
                latest[claim_id] = disposition
        evidence_counts: dict[str, int] = {}
        for packet in result.get("evidence") or []:
            if not isinstance(packet, Mapping):
                continue
            claim_id = packet.get("claim_id")
            if isinstance(claim_id, str):
                evidence_counts[claim_id] = evidence_counts.get(claim_id, 0) + 1
        followup_by_claim: dict[str, str] = {}
        for item in result.get("followups") or []:
            if not isinstance(item, Mapping):
                continue
            claim_id = item.get("claim_id")
            action = str(item.get("exact_action") or "").strip()
            if (
                isinstance(claim_id, str)
                and item.get("state") == "requested"
                and action
                and claim_id not in followup_by_claim
            ):
                followup_by_claim[claim_id] = action
        groups: dict[str, list[dict[str, Any]]] = {}
        order: list[str] = []
        for index, row in enumerate(claims):
            claim_id = str(row.get("claim_id") or "")
            text = str(row["text"]).strip()
            key = _question_group_key(text, claim_id)
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(
                {
                    "index": index,
                    "row": row,
                    "claim_id": claim_id,
                    "text": text,
                    "token": _decision_token(text),
                    "disposition": latest.get(claim_id, "unknown"),
                    "evidence_n": evidence_counts.get(claim_id, 0),
                    "lens": _lens_label(str(row.get("owner_branch_id") or "")),
                }
            )
        lines = ["", "## Findings from the ledger", ""]
        for key in order:
            members = groups[key]
            tokens = [item["token"] for item in members]
            dispositions = [item["disposition"] for item in members]
            present = [token for token in tokens if token is not None]
            if present and any(token is None for token in tokens):
                tokens_agree = False
            else:
                norms = {_normalize_decision_token(token) for token in present}
                tokens_agree = len(norms) <= 1
            dispositions_agree = len(set(dispositions)) <= 1
            disagree = not tokens_agree or not dispositions_agree
            ranked = sorted(
                members,
                key=lambda item: (
                    -(_TOKEN_RANK.get(item["token"] or "", 0) if disagree else 0),
                    -(_DISPOSITION_RANK.get(item["disposition"], 0) if disagree else 0),
                    -item["evidence_n"],
                    item["index"],
                ),
            )
            canonical = ranked[0]
            if disagree:
                unique_tokens = []
                for token in sorted(
                    present,
                    key=lambda token: (-_TOKEN_RANK.get(token, 0), token),
                ):
                    if token not in unique_tokens:
                        unique_tokens.append(token)
                if unique_tokens:
                    contrast = " vs ".join(unique_tokens)
                    dissent = canonical["token"] or canonical["disposition"]
                else:
                    unique_disps = []
                    for disposition in dispositions:
                        if disposition not in unique_disps:
                            unique_disps.append(disposition)
                    contrast = " vs ".join(unique_disps)
                    dissent = canonical["disposition"]
                head = (
                    f"- Canonical `{key}` (lenses disagree: {contrast}). "
                    f"Strongest dissent: {dissent} — "
                    f"`{canonical['disposition']}` {canonical['text']}"
                )
            else:
                head = (
                    f"- Canonical `{key}`: "
                    f"`{canonical['disposition']}` {canonical['text']}"
                )
            lines.append(head)
            _append_claim_bindings(lines, result, canonical["claim_id"])
            seen_texts = {_normalize_whitespace(canonical["text"])}
            if len(members) > 1:
                for item in ranked:
                    if item["claim_id"] == canonical["claim_id"]:
                        continue
                    norm = _normalize_whitespace(item["text"])
                    if norm in seen_texts:
                        continue
                    seen_texts.add(norm)
                    lines.append(
                        f"  `{item['lens']}` `{item['disposition']}` {item['text']}"
                    )
                    _append_claim_bindings(lines, result, item["claim_id"])
            next_action = followup_by_claim.get(canonical["claim_id"], "")
            if next_action:
                lines.append(f"  Next: {next_action}")
            if len(members) > 1:
                for item in members:
                    if item["claim_id"] == canonical["claim_id"]:
                        continue
                    lines.append(
                        f"  Backup `{item['lens']}`: "
                        f"`{item['disposition']}` {item['text']}"
                    )
                    _append_claim_bindings(lines, result, item["claim_id"])
        return "\n".join(lines) + "\n"

    def _refuse_mismatched_engine(self, run_id: str, archive: Any) -> None:
        """Abort before provider work when this process is not the sealed engine.

        A missing creation stamp is not a mismatch: adopt the live identity,
        write ``runtime/engine-identity.v1.json``, and continue. Only a stamp
        that is present and different refuses.
        """

        from .engine_identity import (
            capture_engine_identity,
            identities_match,
            load_engine_identity,
            receipt_engine,
            write_engine_identity,
            write_engine_identity_mismatch,
        )

        expected = load_engine_identity(archive)
        actual = capture_engine_identity()
        if expected is None:
            write_engine_identity(archive, actual)
            archive.append_event(
                "engine_identity_adopted",
                {"identity": receipt_engine(actual)},
                event_id=f"evt_engine-identity-adopted-{run_id}",
            )
            return
        if identities_match(expected, actual):
            return
        expected_receipt = receipt_engine(expected)
        actual_receipt = receipt_engine(actual)
        error = {
            "code": "ENGINE_IDENTITY_MISMATCH",
            "message": _engine_mismatch_message(expected_receipt, actual_receipt),
            "expected": expected_receipt,
            "actual": actual_receipt,
        }
        payload = {
            "code": error["code"],
            "expected": error["expected"],
            "actual": error["actual"],
        }
        write_engine_identity_mismatch(archive, payload)
        self._record_engine_mismatch_event(archive, run_id, payload)
        state = str(_plain(self._get(run_id)).get("state") or "")
        if state in _IN_FLIGHT_RECOVERY_STATES:
            self._seal_blocked_engine_mismatch(run_id, error)
        else:
            try:
                self.catalog.update_run(
                    run_id,
                    result={"run_id": run_id, "state": "QUEUED", "error": error},
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            except Exception:
                pass
        raise ServiceError(error["code"], error["message"])

    def _record_engine_mismatch_event(
        self, archive: Any, run_id: str, payload: Mapping[str, Any]
    ) -> None:
        """Journal the refusal once. A prior get may already hold this event id."""

        from .archive import ArchiveError

        try:
            archive.append_event(
                "ENGINE_IDENTITY_MISMATCH",
                payload,
                event_id=f"evt_engine-identity-mismatch-{run_id}",
            )
        except ArchiveError as exc:
            if "reused with different content" not in str(exc):
                raise

    def _live_engine_mismatch(self, run_id: str) -> dict[str, Any] | None:
        from .engine_identity import (
            capture_engine_identity,
            identities_match,
            load_engine_identity,
            receipt_engine,
        )

        expected = load_engine_identity(self.catalog.archive(run_id))
        if expected is None:
            return None
        actual = capture_engine_identity()
        if identities_match(expected, actual):
            return None
        return {
            "expected": receipt_engine(expected),
            "actual": receipt_engine(actual),
        }

    def _seal_blocked_engine_mismatch(
        self, run_id: str, error: Mapping[str, Any]
    ) -> None:
        """Seal an in-flight run whose recovery the engine identity refused."""

        record = _plain(self._get(run_id))
        request = record.get("request")
        result = {
            "run_id": run_id,
            "request": dict(request) if isinstance(request, Mapping) else {},
            "state": "BLOCKED",
            "route_mode": "SINGLE",
            "route_reason": "Engine identity refused recovery.",
            "branches": [],
            "attempts": [],
            "sources": [],
            "claims": [],
            "evidence": [],
            "followups": [],
            "coverage": [],
            "retained_artifacts": [],
            "source_aliases": {},
            "staged_results": {},
            "provider_receipts": [],
            "summaries": [],
            "warnings": [],
            "stop_reason": "ENGINE_IDENTITY_MISMATCH",
            "error": dict(error),
        }
        supervisor_id = f"sup-{uuid.uuid4().hex}"
        try:
            lease = self.catalog.acquire_lease(run_id, supervisor_id, ttl_seconds=900)
        except Exception as exc:
            raise self._translate(exc) from exc
        lease_data = _plain(lease)
        token = lease_data.get("fencing_token")
        lease_token = str(lease_data.get("token") or "")
        try:
            self._finalize(run_id, "BLOCKED", result, token)
        finally:
            self._release_lease(run_id, supervisor_id, lease_token)

    def _refuse_invalid_roster_profiles(self, run_id: str) -> None:
        """Abort before the provider factory when a live registry file is unusable."""

        roster = self.catalog.load_roster(run_id)
        if not roster:
            return
        members = roster.get("members") or []
        if not isinstance(members, list):
            return
        try:
            self.client_catalog.verify_roster_profile_pins(members)
        except ClientCatalogError as exc:
            raise ServiceError(exc.code, exc.message) from exc

    def _has_engine_identity_mismatch(self, run_id: str, record: Any) -> bool:
        from .engine_identity import load_engine_identity, load_engine_identity_mismatch

        archive = self.catalog.archive(run_id)
        if load_engine_identity(archive) is None:
            return False
        value = _plain(record)
        result = value.get("result")
        if isinstance(result, Mapping):
            error = result.get("error")
            if isinstance(error, Mapping) and error.get("code") == "ENGINE_IDENTITY_MISMATCH":
                return True
        payload = load_engine_identity_mismatch(archive)
        return isinstance(payload, dict) and payload.get("code") == "ENGINE_IDENTITY_MISMATCH"

    # CIM/PowerShell supervisor launch on Windows can take seconds. A newborn
    # QUEUED run has no lease yet; polling must not treat that as an orphan.
    _SUPERVISOR_LAUNCH_GRACE = timedelta(seconds=20)

    @staticmethod
    def _run_created_at(record: Mapping[str, Any]) -> datetime | None:
        raw = record.get("created_at")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None

    @classmethod
    def _run_needs_recovery(cls, record: Any) -> bool:
        """Detect an orphan without assuming that polling owns provider work."""

        value = _plain(record)
        state = str(value.get("state", "")).upper()
        if state not in {"QUEUED", "RUNNING"}:
            return False
        now = datetime.now(timezone.utc)
        if not value.get("lease_owner"):
            if state == "QUEUED":
                created = cls._run_created_at(value)
                if created is None or now - created < cls._SUPERVISOR_LAUNCH_GRACE:
                    return False
            return True
        expires_at = value.get("lease_expires_at")
        if not isinstance(expires_at, str):
            return True
        try:
            expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return True
        return expires <= now

    def _cancel_without_live_lease(self, record: Any) -> bool:
        """True when cancel was requested and no supervisor still holds the run."""

        value = _plain(record)
        if not value.get("cancel_requested"):
            return False
        if str(value.get("state", "")).upper() not in {"QUEUED", "RUNNING"}:
            return False
        return not self._supervisor_lease_is_live(value)

    @staticmethod
    def _supervisor_lease_is_live(value: Mapping[str, Any]) -> bool:
        if not value.get("lease_owner"):
            return False
        expires_at = value.get("lease_expires_at")
        if not isinstance(expires_at, str) or not expires_at.strip():
            return False
        try:
            expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
        except ValueError:
            return False
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=timezone.utc)
        return expires > datetime.now(timezone.utc)

    def _finalize_orphaned_cancel(self, run_id: str) -> None:
        """Seal CANCELLED when the supervisor that would have stopped workers is gone.

        Does not construct a provider and does not call the launcher.
        """

        record = self._get(run_id)
        if not self._cancel_without_live_lease(record):
            return
        supervisor_id = f"sup-{uuid.uuid4().hex}"
        try:
            lease = self.catalog.acquire_lease(run_id, supervisor_id, ttl_seconds=60)
        except Exception as exc:
            translated = self._translate(exc)
            if translated.code in {"LEASE_HELD", "RUN_TERMINAL"}:
                return
            raise translated from exc
        lease_data = _plain(lease)
        token = lease_data.get("fencing_token")
        lease_token = str(lease_data.get("token") or "")
        try:
            current = _plain(self._get(run_id))
            # The lease just acquired is ours. Liveness here would always be true.
            if not current.get("cancel_requested"):
                return
            if str(current.get("state", "")).upper() not in {"QUEUED", "RUNNING"}:
                return
            try:
                checkpoint = self.catalog.load_checkpoint(
                    run_id,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            except Exception:
                checkpoint = None
            result = dict(checkpoint) if isinstance(checkpoint, dict) else {"run_id": run_id}
            result["state"] = "CANCELLED"
            result["stop_reason"] = result.get("stop_reason") or "cooperative cancellation"
            result["reason"] = "cancel requested and the supervisor lease is not live"
            if not isinstance(result.get("request"), Mapping):
                request_path = self.catalog.archive(run_id).path / "request.v1.json"
                try:
                    loaded = json.loads(request_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    loaded = None
                if isinstance(loaded, dict):
                    result["request"] = loaded
            now = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            attempts = result.get("attempts")
            if isinstance(attempts, list):
                for attempt in attempts:
                    if isinstance(attempt, dict) and attempt.get("status") in {"PLANNED", "RUNNING"}:
                        attempt["status"] = "CANCELLED"
                        attempt["finished_at"] = now
                        attempt["outcome"] = {
                            "code": "RUN_CANCELLED",
                            "message": "operator cancel sealed this attempt after the supervisor lease ended",
                        }
            self._finalize(run_id, "CANCELLED", result, token)
        finally:
            self._release_lease(run_id, supervisor_id, lease_token)

    def verify_run(self, run_id: str) -> dict[str, Any]:
        try:
            result = self.catalog.verify_run(
                run_id,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        value = _plain(result) if not isinstance(result, dict) else dict(result)
        value.setdefault("run_id", run_id)
        return value

    def index_external_archive(
        self,
        path: Path,
        sensitivity_manifest: Mapping[str, Any],
        *,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Internal clean-room migration hook; external bytes remain read-only in place."""

        resolved = path.expanduser().resolve(strict=True)
        if not isinstance(sensitivity_manifest, Mapping) or not sensitivity_manifest:
            raise ServiceError(
                "SENSITIVITY_CLASSIFICATION_REQUIRED",
                "a complete sensitivity manifest is required before indexing",
            )
        try:
            record = self.catalog.index_external_archive(
                resolved,
                owner_id=self.owner_id,
                client_id=self.client_id,
                sensitivity_manifest=dict(sensitivity_manifest),
                idempotency_key=idempotency_key,
                allowed_roots=_external_allowed_roots(),
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        return self._run_response(record)

    def verify_external_archive(self, run_id: str) -> dict[str, Any]:
        try:
            result = self.catalog.verify_external_archive(
                run_id,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc
        value = _plain(result) if not isinstance(result, dict) else dict(result)
        value.setdefault("run_id", run_id)
        return value

    def supervise(self, run_id: str) -> None:
        """Acquire a fenced lease, execute one run, archive, and seal it."""

        exit_code = "0"
        self._append_supervisor_marker(run_id, "start")
        try:
            self._supervise_body(run_id)
        except Exception as exc:
            exit_code = str(getattr(exc, "code", "") or "") or type(exc).__name__
            self._append_supervisor_log(run_id, exc)
            raise
        finally:
            self._append_supervisor_marker(run_id, "exit", exit_code)

    def _supervise_body(self, run_id: str) -> None:
        self._capture_supervisor_stdio()
        record = self._get(run_id)
        archive = self.catalog.archive(run_id)
        if not archive.sealed and _final_archive_ready(archive):
            # The controller already finished and finalize persisted its bytes.
            # Sealing them is not provider work, so a later engine checkout
            # must not refuse or write an identity-mismatch file into the archive.
            self._lease_and_seal_existing(run_id)
            return
        if not archive.sealed:
            if not _plain(record).get("cancel_requested"):
                self._refuse_mismatched_engine(run_id, archive)
                self._refuse_invalid_roster_profiles(run_id)
        supervisor_id = f"sup-{uuid.uuid4().hex}"
        try:
            lease = self.catalog.acquire_lease(run_id, supervisor_id, ttl_seconds=900)
        except Exception as exc:
            translated = self._translate(exc)
            if translated.code in {"LEASE_HELD", "RUN_TERMINAL"}:
                return
            raise translated from exc
        lease_data = _plain(lease)
        token = lease_data.get("fencing_token")
        lease_token = lease_data.get("token")
        record = self._get(run_id)
        record_data = _plain(record)
        archive = self.catalog.archive(run_id)
        from .local_sources import load_local_source_bundle

        local_source_bundle = load_local_source_bundle(archive.path)
        from .research_record import load_prior_research_record

        prior_research_record = load_prior_research_record(archive.path)
        if str(record_data.get("state")) != "RUNNING":
            record = self.catalog.update_run(
                run_id,
                state="RUNNING",
                owner_id=self.owner_id,
                fencing_token=token,
                client_id=self.client_id,
            )
            record_data = _plain(record)
        if archive.sealed:
            verification = archive.verify()
            result_data = archive.read_json("final/controller-result.v1.json")
            state = str(result_data.get("state", "FAILED")).upper()
            if not verification.valid:
                state = "FAILED"
                result_data = {
                    "run_id": run_id,
                    "state": state,
                    "error": {
                        "code": "SEALED_RUN_INVALID",
                        "message": "; ".join(verification.errors),
                    },
                }
            result_data["seal"] = verification.to_dict()
            try:
                self.catalog.update_run(
                    run_id,
                    state=state,
                    result=result_data,
                    owner_id=self.owner_id,
                    fencing_token=token,
                    client_id=self.client_id,
                )
            finally:
                self._release_lease(run_id, supervisor_id, lease_token)
            return
        if record_data.get("cancel_requested"):
            try:
                self._finalize(
                    run_id,
                    "CANCELLED",
                    {"run_id": run_id, "state": "CANCELLED", "reason": "cooperative cancellation"},
                    token,
                )
            finally:
                self._release_lease(run_id, supervisor_id, lease_token)
            return
        cancel_event = threading.Event()
        stop_cancel_watch = threading.Event()

        def watch_cancel() -> None:
            from .provider import CANCEL_POLL_INTERVAL_SECONDS

            while not stop_cancel_watch.is_set():
                try:
                    current = _plain(
                        self.catalog.get_run(
                            run_id,
                            owner_id=self.owner_id,
                            client_id=self.client_id,
                        )
                    )
                except Exception:
                    current = {}
                if current.get("cancel_requested"):
                    cancel_event.set()
                    return
                if stop_cancel_watch.wait(CANCEL_POLL_INTERVAL_SECONDS):
                    return

        controller = self._make_controller(
            run_id,
            supervisor_id=supervisor_id,
            lease_token=lease_token,
            fencing_token=token,
            cancel_requested=cancel_event.is_set,
        )
        checkpoint = self.catalog.load_checkpoint(
            run_id,
            owner_id=self.owner_id,
            client_id=self.client_id,
        )
        input_bindings = tuple(
            self.catalog.list_input_bindings(
                run_id,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
        )
        stop_heartbeat = threading.Event()
        heartbeat_errors: list[Exception] = []

        def periodic_heartbeat() -> None:
            while not stop_heartbeat.wait(60):
                try:
                    self.catalog.renew_lease(
                        run_id,
                        supervisor_id,
                        lease_token,
                        ttl_seconds=900,
                    )
                except Exception as exc:  # final fenced write remains authoritative
                    heartbeat_errors.append(exc)

        heartbeat_thread = threading.Thread(
            target=periodic_heartbeat,
            name=f"research-swarm-heartbeat-{run_id}",
            daemon=True,
        )
        heartbeat_thread.start()
        cancel_thread = threading.Thread(
            target=watch_cancel,
            name=f"research-swarm-cancel-{run_id}",
            daemon=True,
        )
        cancel_thread.start()
        try:
            try:
                result = controller.execute(
                    record_data["request"],
                    run_id,
                    sealed_request=True,
                    checkpoint=checkpoint,
                    input_bindings=input_bindings,
                    roster=self.catalog.load_roster(run_id),
                    local_source_bundle=local_source_bundle,
                    prior_research_record=prior_research_record,
                )
            except _CooperativeCancel:
                try:
                    preserved = self.catalog.load_checkpoint(
                        run_id,
                        owner_id=self.owner_id,
                        client_id=self.client_id,
                    )
                except Exception:
                    preserved = None
                if isinstance(preserved, dict) and preserved.get("attempts"):
                    result = dict(preserved)
                    result["state"] = "CANCELLED"
                    result["stop_reason"] = (
                        result.get("stop_reason") or "cooperative cancellation"
                    )
                else:
                    result = {
                        "run_id": run_id,
                        "state": "CANCELLED",
                        "reason": "cooperative cancellation",
                    }
            if heartbeat_errors:
                raise ServiceError(
                    "LEASE_HEARTBEAT_FAILED",
                    f"lease renewal failed {len(heartbeat_errors)} time(s); refusing an unfenced result",
                ) from heartbeat_errors[-1]
            result_data = _plain(result)
            state = str(result_data.get("state", "FAILED")).upper()
            if state not in TERMINAL_STATES | {"WAITING_FOR_INPUT"}:
                state = "FAILED"
                result_data.setdefault("warnings", []).append("controller returned a nonterminal state")
        except Exception as exc:
            self._append_supervisor_log(run_id, exc)
            error_code = getattr(exc, "code", "SUPERVISOR_FAILED")
            if not isinstance(error_code, str) or error_code == "":
                error_code = "SUPERVISOR_FAILED"
            cause: BaseException | None = exc
            seen: set[int] = set()
            while cause is not None and id(cause) not in seen:
                seen.add(id(cause))
                if isinstance(cause, sqlite3.Error) and (
                    (getattr(cause, "sqlite_errorcode", 0) or 0) & 0xFF
                ) == sqlite3.SQLITE_READONLY:
                    error_code = "SQLITE_WRITE_FAILED"
                    break
                cause = cause.__cause__ or cause.__context__
            error = {"code": error_code, "message": str(exc)}
            result_data = {
                "run_id": run_id,
                "state": "FAILED",
                "error": error,
            }
            state = "FAILED"
            try:
                preserved = self.catalog.load_checkpoint(
                    run_id,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            except Exception:
                preserved = None
            if isinstance(preserved, dict) and (
                preserved.get("attempt_outputs")
                or preserved.get("staged_results")
                or preserved.get("attempts")
            ):
                result_data = dict(preserved)
                result_data["state"] = "FAILED"
                result_data["error"] = error
        finally:
            stop_heartbeat.set()
            stop_cancel_watch.set()
            heartbeat_thread.join(timeout=5)
            cancel_thread.join(timeout=2)
        from .models import ArchiveError

        try:
            if state == "WAITING_FOR_INPUT":
                self.catalog.update_run(
                    run_id,
                    state="WAITING_FOR_INPUT",
                    owner_id=self.owner_id,
                    fencing_token=token,
                    client_id=self.client_id,
                )
            else:
                try:
                    self._finalize(
                        run_id, state, result_data, token,
                        persist_checkpoint=True,
                    )
                except ArchiveError as exc:
                    if "already has different bytes" not in str(exc):
                        raise
                    self._seal_existing_terminal_archive(run_id, token)
        finally:
            self._release_lease(run_id, supervisor_id, lease_token)

    def _lease_and_seal_existing(self, run_id: str) -> None:
        """Seal an already-written final archive and publish its terminal state."""

        supervisor_id = f"sup-{uuid.uuid4().hex}"
        try:
            lease = self.catalog.acquire_lease(run_id, supervisor_id, ttl_seconds=900)
        except Exception as exc:
            translated = self._translate(exc)
            if translated.code in {"LEASE_HELD", "RUN_TERMINAL"}:
                return
            raise translated from exc
        lease_data = _plain(lease)
        token = lease_data.get("fencing_token")
        lease_token = str(lease_data.get("token") or "")
        try:
            current = str(_plain(self._get(run_id)).get("state") or "")
            if current != "RUNNING":
                self.catalog.update_run(
                    run_id,
                    state="RUNNING",
                    owner_id=self.owner_id,
                    fencing_token=token,
                    client_id=self.client_id,
                )
            self._seal_existing_terminal_archive(run_id, token)
        finally:
            self._release_lease(run_id, supervisor_id, lease_token)

    def _seal_existing_terminal_archive(self, run_id: str, fencing_token: Any) -> None:
        """Seal the bytes already in final/ and leave the catalog terminal.

        Regenerating those bytes is what wedges a run: write_once refuses a
        second serialization that is not byte-identical. The on-disk controller
        result is the outcome that gets published. A non-terminal archived
        state still becomes FAILED, with a reported code, so the run cannot
        stay RUNNING after its supervisor is gone.
        """

        archive = self.catalog.archive(run_id)
        result_path = archive.path / "final" / "controller-result.v1.json"
        result_data: dict[str, Any] | None = None
        if result_path.is_file():
            try:
                loaded = json.loads(result_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                loaded = None
            if isinstance(loaded, dict):
                result_data = loaded
        if result_data is None:
            result_data = {
                "run_id": run_id,
                "state": "FAILED",
                "error": {
                    "code": "FINALIZE_ARCHIVE_UNREADABLE",
                    "message": "final/controller-result.v1.json could not be read",
                },
            }
        state = str(result_data.get("state") or "FAILED").upper()
        if state not in TERMINAL_STATES:
            state = "FAILED"
            result_data = {
                "run_id": run_id,
                "state": "FAILED",
                "error": {
                    "code": "FINALIZE_NONTERMINAL_ARCHIVE",
                    "message": "archived controller result was not terminal",
                },
            }
        self._append_supervisor_marker(
            run_id,
            "exit",
            _supervisor_exit_code(state, result_data),
        )
        verification = self.catalog.seal_run(
            run_id, owner_id=self.owner_id, client_id=self.client_id
        )
        if not getattr(verification, "valid", False):
            state = "FAILED"
            errors = getattr(verification, "errors", ())
            result_data = {
                "run_id": run_id,
                "state": "FAILED",
                "error": {
                    "code": "SEALED_RUN_INVALID",
                    "message": "; ".join(str(item) for item in errors),
                },
            }
        published = dict(result_data)
        published["seal"] = _plain(verification)
        self.catalog.update_run(
            run_id,
            state=state,
            result=published,
            owner_id=self.owner_id,
            fencing_token=fencing_token,
            client_id=self.client_id,
        )

    def _supervisor_log_path(self, run_id: str) -> Path:
        return self.root / "runs" / run_id / "runtime" / "supervisor.log"

    def _capture_supervisor_stdio(self) -> None:
        """Send a detached supervisor's stdout and stderr to its run log."""

        raw = os.environ.get("RESEARCH_SWARM_SUPERVISOR_LOG", "").strip()
        if not raw:
            return
        path = Path(raw)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = path.open("a", encoding="utf-8")
        except OSError:
            return
        sys.stdout = handle
        sys.stderr = handle

    def _append_supervisor_marker(
        self, run_id: str, kind: str, code: str | None = None
    ) -> None:
        """Write a start or exit line before the archive is sealed.

        The line has to land before ``seal_run``. A write after the seal
        shows up as an unsealed file and ``verify`` fails.
        """

        try:
            archive = self.catalog.archive(run_id)
        except Exception:
            return
        if archive.sealed:
            return
        path = archive.path / "runtime" / "supervisor.log"
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        )
        if kind == "start":
            line = f"{stamp} supervisor start\n"
        else:
            line = f"{stamp} supervisor exit code={code or '0'}\n"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        except OSError:
            return

    def _append_supervisor_log(self, run_id: str, exc: BaseException) -> None:
        """Record a supervisor failure under runtime/ before any seal."""

        import traceback

        try:
            archive = self.catalog.archive(run_id)
        except Exception:
            return
        if archive.sealed:
            return
        path = archive.path / "runtime" / "supervisor.log"
        stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {type(exc).__name__}: {exc}\n")
                traceback.print_exception(type(exc), exc, exc.__traceback__, file=handle)
                cause: BaseException | None = exc
                seen: set[int] = set()
                while cause is not None and id(cause) not in seen:
                    seen.add(id(cause))
                    if isinstance(cause, sqlite3.Error):
                        handle.write(
                            f"sqlite_errorcode={getattr(cause, 'sqlite_errorcode', None)}; "
                            f"sqlite_errorname={getattr(cause, 'sqlite_errorname', None)}\n"
                        )
                    cause = cause.__cause__ or cause.__context__
        except OSError:
            return

    def _release_lease(self, run_id: str, supervisor_id: str, lease_token: str) -> None:
        try:
            self.catalog.release_lease(run_id, supervisor_id, lease_token)
        except Exception:
            # A terminal update may have cleared it atomically, or a newer fencing
            # owner may already exist. Never release somebody else's lease.
            pass

    def _make_controller(
        self,
        run_id: str,
        *,
        supervisor_id: str,
        lease_token: str,
        fencing_token: int,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> Any:
        if self._controller_factory is not None:
            return self._controller_factory(self.root, self.catalog)
        from .controller import ResearchController
        from .host_fetch import HostSourceFetcher
        from .provider import GrokCLIProvider
        from .retention import RetentionStore

        run_root = self.root / "runs" / run_id
        archive = self.catalog.archive(run_id)
        self._assert_run_candidate_binding(run_id)
        renewal_lock = threading.Lock()

        def heartbeat() -> None:
            with renewal_lock:
                self.catalog.renew_lease(
                    run_id,
                    supervisor_id,
                    lease_token,
                    ttl_seconds=900,
                )

        def check_cancel() -> None:
            current = _plain(
                self.catalog.get_run(
                    run_id,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            )
            if current.get("cancel_requested"):
                raise _CooperativeCancel(run_id)

        def event_sink(
            event_type: str,
            payload: Mapping[str, Any],
            event_id: str | None = None,
        ) -> Mapping[str, Any]:
            heartbeat()
            event = archive.append_event(
                event_type,
                payload,
                event_id=event_id,
                allow_semantic_replay=True,
            )
            check_cancel()
            return event

        def checkpoint_sink(value: Mapping[str, Any]) -> None:
            heartbeat()
            self.catalog.save_controller_checkpoint(
                run_id,
                value,
                owner_id=self.owner_id,
                fencing_token=fencing_token,
                client_id=self.client_id,
            )
            check_cancel()

        def profile_selection_sink(
            selected_run_id: str,
            branch_id: str,
            attempt_id: str,
            snapshot: Mapping[str, Any],
            selection_reason: str,
        ) -> Mapping[str, Any]:
            if selected_run_id != run_id:
                raise ServiceError(
                    "PROFILE_RUN_ID_MISMATCH",
                    "a specialist profile cannot be archived into another run",
                )
            try:
                heartbeat()
                selected = self.catalog.archive_profile_selection(
                    run_id,
                    branch_id,
                    attempt_id,
                    snapshot,
                    selection_reason,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            except Exception as exc:
                # The controller serializes profile-archive failures into its
                # result, so retain their native traceback before that boundary.
                self._append_supervisor_log(run_id, exc)
                raise
            check_cancel()
            return selected

        def profile_lookup(
            profile_id: str,
            version: str,
            content_sha256: str,
        ) -> Mapping[str, Any]:
            resolved = self.client_catalog.get_profile(profile_id, version)
            snapshot = resolved["profile"]
            if str(snapshot.get("content_sha256")) != content_sha256:
                raise ServiceError(
                    "ROSTER_PROFILE_HASH_MISMATCH",
                    f"{profile_id}@{version} catalog hash does not match roster pin",
                )
            return snapshot

        provider = None
        native_live = False
        if self._provider_factory is not None:
            provider = self._provider_factory()
        else:
            fixture_path = os.environ.get("RESEARCH_SWARM_TEST_PROVIDER_FIXTURE")
            if fixture_path:
                if os.environ.get("RESEARCH_SWARM_TEST_MODE") != "1":
                    raise ServiceError(
                        "TEST_PROVIDER_DISABLED",
                        "fixture provider requires trusted RESEARCH_SWARM_TEST_MODE=1",
                    )
                from .provider import ScriptedProvider

                fixture = json.loads(Path(fixture_path).resolve(strict=True).read_text(encoding="utf-8"))
                if not isinstance(fixture, list):
                    raise ServiceError("INVALID_TEST_FIXTURE", "provider fixture must be an array")
                barrier_file: Path | None = None
                barrier_timeout_seconds: float | None = None
                if self._test_provider_barrier is not None:
                    barrier_file, barrier_timeout_seconds = self._test_provider_barrier
                provider = ScriptedProvider(
                    fixture,
                    resolved_model="grok-4.6",
                    release_barrier_file=barrier_file,
                    release_barrier_timeout_seconds=barrier_timeout_seconds,
                )
            else:
                # Provider execution must happen from a purpose-built empty
                # workspace, never from the run archive (or a client/repo
                # working tree that may contain AGENTS.md/Claude.md).  The
                # isolation module additionally replaces HOME/USERPROFILE and
                # verifies Grok's effective discovery inventory before every
                # physical invocation.
                provider_workspace = (
                    self.root / "provider-runtime" / "workspaces" / run_id
                )
                provider_class = GrokCLIProvider
                request_path = run_root / "request.v1.json"
                sealed_request = json.loads(request_path.read_text(encoding="utf-8")) if request_path.exists() else {}
                if "native_workflow" in sealed_request:
                    self._require_native_workflow_candidate(sealed_request)
                    from .native_workflow_worker import NativeWorkflowProvider

                    provider_class = NativeWorkflowProvider
                    native_live = True
                provider = provider_class(
                    cwd=provider_workspace,
                    timeout_seconds=None,
                    artifact_fetcher=HostSourceFetcher(),
                    cancel_requested=cancel_requested,
                    **({"operator_candidate": self._operator_candidate}
                       if self._operator_candidate is not None else {}),
                )

        from .profiles import ProfileRegistry

        def _reserve_session(invocation: Any) -> None:
            request_payload = {}
            try:
                request_payload = json.loads(
                    (run_root / "request.v1.json").read_text(encoding="utf-8")
                )
            except Exception:
                return
            campaign = request_payload.get("campaign")
            if not isinstance(campaign, Mapping):
                return
            from .campaign_policy import CampaignReservationError

            try:
                self.catalog.reserve_campaign_session(
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                    campaign_id=str(campaign["id"]),
                    session_id=str(invocation.session_id),
                    attempt_id=str(invocation.attempt_id),
                    run_id=run_root.name,
                )
            except CampaignReservationError:
                raise

        return ResearchController(
            provider,
            retention=RetentionStore(run_root),
            event_sink=event_sink,
            checkpoint_sink=checkpoint_sink,
            capacity_profile=self.catalog.capacity_profile(),
            profile_registry=ProfileRegistry(self.root / "profile-registry"),
            profile_selection_sink=profile_selection_sink,
            profile_lookup=profile_lookup,
            campaign_session_reserver=_reserve_session,
            **({"provider_kind": "grok_workflow_live", "test_mode": False} if native_live else {}),
        )

    def _finalize(
        self,
        run_id: str,
        state: str,
        result: Mapping[str, Any],
        fencing_token: Any,
        *,
        persist_checkpoint: bool = False,
    ) -> None:
        """Write terminal artifacts and seal before publishing terminal state."""

        archive = self.catalog.archive(run_id)
        if archive.sealed:
            return
        if _final_archive_ready(archive):
            self._seal_existing_terminal_archive(run_id, fencing_token)
            return
        from .engine_identity import (
            capture_engine_identity,
            load_engine_identity,
            receipt_engine,
        )

        engine = receipt_engine(
            load_engine_identity(archive) or capture_engine_identity()
        )
        mode_resolution = _load_mode_resolution(archive)
        result_dict = dict(result)
        if persist_checkpoint and not isinstance(result_dict.get("attempts"), list):
            preserved = self.catalog.load_checkpoint(
                run_id, owner_id=self.owner_id, client_id=self.client_id,
            )
            if isinstance(preserved, Mapping):
                result_dict = {**preserved, **result_dict}
        from .proposition_identity import apply_proposition_identity

        apply_proposition_identity(result_dict)
        from .host_quarantine import apply_host_quarantine

        apply_host_quarantine(result_dict, archive.host_blocked_raw_sources())
        contract_document: dict[str, Any] | None = None
        self._index_controller_evidence(run_id, result_dict)
        try:
            self._index_controller_artifacts(run_id, result_dict, archive.path)
        except Exception as exc:
            # Missing or mismatched provider evidence invalidates completion,
            # but the run still receives an honest terminal receipt and seal.
            state = "FAILED"
            result_dict["state"] = state
            result_dict["error"] = {
                "code": str(getattr(exc, "code", "PROVIDER_ARCHIVE_INDEX_FAILED")),
                "message": str(exc),
            }
        terminal_checkpoint = None
        if persist_checkpoint:
            from .controller import ControllerResult

            checkpoint_input = dict(result_dict)
            if "request" not in checkpoint_input:
                run_data = _plain(self._get(run_id))
                checkpoint_input["request"] = run_data["request"]
                checkpoint_input.setdefault("created_at", run_data["created_at"])
            # Publication adds projections that from_checkpoint cannot restore.
            # Keep the execution ledger canonical; recompute publication on resume.
            terminal_checkpoint = ControllerResult.from_sealed_payload(
                checkpoint_input
            ).checkpoint()
        if state == "COMPLETED":
            from .controller import ControllerResult
            from .publication import publish_controller_result

            controller_result = ControllerResult.from_checkpoint(result_dict)
            if controller_result.contract_ready:
                published = publish_controller_result(
                    controller_result,
                    artifact_root=archive.path,
                    verify_artifacts=True,
                )
                omitted = published.omitted
                omitted_claims = list(omitted.get("omitted_claims") or [])
                omitted_packets = list(omitted.get("omitted_packets") or [])
                omitted_sources = list(omitted.get("omitted_sources") or [])
                rebound_packets = list(omitted.get("rebound_packets") or [])
                downgraded_claims = list(omitted.get("downgraded_claims") or [])
                if (
                    omitted_claims
                    or omitted_packets
                    or omitted_sources
                    or rebound_packets
                    or downgraded_claims
                ):
                    result_dict["omitted_claims"] = omitted_claims
                    result_dict["omitted_packets"] = omitted_packets
                    result_dict["omitted_sources"] = omitted_sources
                    result_dict["rebound_packets"] = rebound_packets
                    result_dict["downgraded_claims"] = downgraded_claims
                omission_blob = (
                    f" omitted_claims={omitted_claims} "
                    f"omitted_packets={omitted_packets} "
                    f"omitted_sources={omitted_sources} "
                    f"rebound_packets={rebound_packets}"
                    if omitted_claims
                    or omitted_packets
                    or omitted_sources
                    or rebound_packets
                    else ""
                )
                if published.contract_document is not None:
                    contract_document = published.contract_document
                    warnings = result_dict.get("warnings")
                    if not isinstance(warnings, list):
                        warnings = []
                        result_dict["warnings"] = warnings
                    if published.contract_kind == "subset" and omission_blob:
                        warnings.append(
                            "Frozen contract emitted as representable subset."
                            + omission_blob
                        )
                elif result_dict.get("selection_mode") != "CLIENT_SELECTED":
                    state = "FAILED"
                    result_dict["state"] = state
                    err = published.full_compile_error or {}
                    result_dict["error"] = {
                        "code": err.get("code") or "CONTRACT_COMPILATION_FAILED",
                        "message": err.get("message") or "contract compilation failed",
                    }
                else:
                    warnings = result_dict.get("warnings")
                    if not isinstance(warnings, list):
                        warnings = []
                        result_dict["warnings"] = warnings
                    err = published.full_compile_error or {}
                    code = err.get("code") or "CONTRACT_COMPILATION_FAILED"
                    warning = (
                        "Frozen contract not emitted; bound sibling evidence was "
                        f"preserved. {code}: {err.get('message') or ''}"
                    )
                    if published.contract_fallback_error is not None:
                        result_dict["contract_fallback_error"] = (
                            published.contract_fallback_error
                        )
                        subset_info = published.contract_fallback_error.get(
                            "subset_compile"
                        ) or {}
                        warning += (
                            f" Fallback also failed: {subset_info.get('code')}: "
                            f"{subset_info.get('message')}"
                        )
                    warning += omission_blob
                    warnings.append(warning)
        result_dict["state"] = state
        result_dict["completed_at"] = result_dict.get("completed_at") or datetime.now(
            timezone.utc
        ).isoformat(timespec="microseconds").replace("+00:00", "Z")
        if terminal_checkpoint is not None:
            # An actively supervised result has a persisted execution graph.
            # Direct archive projections need not have that runtime history.
            # Keep the current lease authoritative before writing final bytes.
            terminal_checkpoint.update(
                state=state,
                completed_at=result_dict["completed_at"],
                error=result_dict.get("error"),
            )
            self.catalog.save_controller_checkpoint(
                run_id, terminal_checkpoint, owner_id=self.owner_id,
                fencing_token=fencing_token, client_id=self.client_id,
            )
        failed_rows = _failed_branch_rows(result_dict)
        failure_notice = _failed_branch_notice(failed_rows)
        inaccessible_audit_sources = _inaccessible_audit_source_rows(result_dict)
        inaccessible_audit_notice = _inaccessible_audit_source_notice(
            inaccessible_audit_sources
        )
        try:
            sealed_roster = self.catalog.load_roster(run_id)
        except Exception:
            sealed_roster = None
        roster_delivery = derive_roster_delivery(
            result_dict, sealed_roster=sealed_roster
        )
        result_dict["roster_delivery"] = roster_delivery
        roster_notice = "\n\n".join(
            item
            for item in (
                roster_partial_notice(roster_delivery),
                required_tool_notice(roster_delivery),
            )
            if item
        )
        from .research_record import (
            RECORD_ARTIFACT_ID,
            RECORD_RELATIVE_PATH,
            build_research_record,
            render_brief,
            render_report,
        )

        if contract_document is not None:
            result_dict["shared_research_contract"] = contract_document
        record = build_research_record(
            result_dict,
            state=state,
            contract_document=contract_document,
            failure_notice=failure_notice,
            inaccessible_audit_notice=inaccessible_audit_notice,
            roster_partial_notice=roster_notice,
        )
        report = render_report(record)
        result_dict["report"] = report

        # Final artifacts are indexed before sealing so list_artifacts/read_artifact
        # cover every terminal outcome without scanning arbitrary paths.
        self.catalog.add_artifact(
            run_id,
            "controller-result-v1",
            json.dumps(result_dict, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            "application/json",
            owner_id=self.owner_id,
            relative_path="final/controller-result.v1.json",
            client_id=self.client_id,
        )
        self.catalog.add_artifact(
            run_id,
            RECORD_ARTIFACT_ID,
            json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            "application/json",
            owner_id=self.owner_id,
            relative_path=RECORD_RELATIVE_PATH,
            client_id=self.client_id,
        )
        self.catalog.add_artifact(
            run_id,
            "report-md",
            report,
            "text/markdown",
            owner_id=self.owner_id,
            relative_path="final/report.md",
            client_id=self.client_id,
        )
        request_block = (
            record.get("request") if isinstance(record.get("request"), Mapping) else {}
        )
        if state == "COMPLETED" and isinstance(request_block.get("preset"), Mapping):
            brief = render_brief(record, language="en")
            self.catalog.add_artifact(
                run_id,
                "brief-md",
                brief,
                "text/markdown",
                owner_id=self.owner_id,
                relative_path="final/brief.md",
                client_id=self.client_id,
            )
        if contract_document is not None:
            self.catalog.add_artifact(
                run_id,
                "shared-research-contract-v1",
                json.dumps(contract_document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                "application/json",
                owner_id=self.owner_id,
                relative_path="final/shared-research-contract.v1.json",
                client_id=self.client_id,
            )
        issue_packet_written = False
        if failed_rows:
            issue_packet = _build_issue_packet_markdown(
                run_id,
                failed_rows,
                archive_path=archive.path,
            )
            self.catalog.add_artifact(
                run_id,
                "issue-packet-md",
                issue_packet,
                "text/markdown",
                owner_id=self.owner_id,
                relative_path="final/issue-packet.md",
                client_id=self.client_id,
            )
            issue_packet_written = True
        request_payload = result_dict.get("request")
        campaign_binding = (
            request_payload.get("campaign")
            if isinstance(request_payload, Mapping)
            else None
        )
        campaign_snapshot = None
        if isinstance(campaign_binding, Mapping):
            telemetry = result_dict.get("telemetry") if isinstance(result_dict.get("telemetry"), Mapping) else {}
            actual, usage_missing = _resolved_usage_actual(archive.path, telemetry)
            self.catalog.settle_campaign_run(
                owner_id=self.owner_id,
                client_id=self.client_id,
                campaign_id=str(campaign_binding["id"]),
                cell_slot=str(campaign_binding["cell_slot"]),
                run_id=run_id,
                actual_tokens=actual,
                usage_missing=usage_missing,
            )
            campaign_snapshot = self.catalog.campaign_capacity_snapshot(
                owner_id=self.owner_id,
                client_id=self.client_id,
                campaign_id=str(campaign_binding["id"]),
            )
        campaign_receipt = _receipt_campaign(
            request_payload if isinstance(request_payload, Mapping) else None,
            campaign_snapshot,
        )
        profile_selections = self.catalog.list_profile_selections(
            run_id,
            self.owner_id,
            self.client_id,
        )
        provider_receipts = list(result_dict.get("provider_receipts", []))
        from .source_origin import (
            annotate_source_origins,
            summarize_sources_by_origin,
            tool_call_counts,
            web_url_discovery_metrics,
            with_published_claim_contributions,
        )
        from .host_quarantine import receipt_rows
        from .tool_policy import receipt_tool_policy

        sources = [
            dict(row)
            if isinstance(row, Mapping)
            else row
            for row in (result_dict.get("sources") or [])
        ]
        annotate_source_origins(
            [row for row in sources if isinstance(row, Mapping)]
        )
        discovery_metrics = web_url_discovery_metrics(
            [row for row in sources if isinstance(row, Mapping)]
        )
        manifest = dict(result_dict.get("coverage_manifest") or {})
        manifest["n_web_exclusive"] = discovery_metrics["n_web_exclusive"]
        manifest["shared_urls"] = discovery_metrics["shared_urls"]
        origin_summary = manifest.get("sources_by_origin")
        if not isinstance(origin_summary, Mapping):
            origin_summary = summarize_sources_by_origin(
                [row for row in sources if isinstance(row, Mapping)],
                tool_call_counts(
                    journal_events=result_dict.get("journal_events") or [],
                    provider_receipts=provider_receipts,
                ),
                evidence=[
                    row
                    for row in (result_dict.get("evidence") or [])
                    if isinstance(row, Mapping)
                ],
                claims=[
                    row
                    for row in (result_dict.get("claims") or [])
                    if isinstance(row, Mapping)
                ],
            )
            manifest["sources_by_origin"] = origin_summary
        if isinstance(contract_document, Mapping) and isinstance(
            origin_summary, Mapping
        ):
            # The claim counters describe what the run published, so they are
            # recomputed on the emitted subset rather than the pre-compile ledger.
            origin_summary = with_published_claim_contributions(
                origin_summary,
                claims=_published_claim_rows(contract_document),
                evidence=_published_evidence_rows(contract_document, result_dict),
                sources=[row for row in sources if isinstance(row, Mapping)],
            )
            manifest["sources_by_origin"] = origin_summary
        request_payload = result_dict.get("request")
        echoed_policy = receipt_tool_policy(
            request_payload.get("tool_policy")
            if isinstance(request_payload, Mapping)
            else None,
            provider_receipts=provider_receipts,
        )
        continuation_of = None
        try:
            continuation_of = self.catalog.get_run(
                run_id, self.owner_id, self.client_id
            ).continuation_of
        except Exception:
            continuation_of = None
        from .capability_usage import derive_capability_usage
        from .context_budget import derive_context_budget

        capability_usage = derive_capability_usage(
            result=result_dict,
            sources_by_origin=origin_summary if isinstance(origin_summary, Mapping) else None,
            tool_policy=echoed_policy,
            mode_resolution=mode_resolution,
            continuation_of=continuation_of,
        )
        context_budget = derive_context_budget(
            run_root=archive.path,
            result=result_dict,
        )
        block_error = result_dict.get("error")
        receipt_error = None
        if (
            isinstance(block_error, Mapping)
            and str(block_error.get("code") or "") == "ROSTER_DELIVERY_EMPTY"
        ):
            receipt_error = {
                "code": "ROSTER_DELIVERY_EMPTY",
                "message": str(block_error.get("message") or ""),
            }
        host_quarantined_sources = receipt_rows(sources)
        from .web_followup import receipt_block as web_followup_receipt
        web_followup = web_followup_receipt(result_dict, contract_document, final_claims=record["claims"])
        if web_followup is not None:
            self.catalog.add_artifact(run_id, "web-followup-v1",
                json.dumps(web_followup, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                "application/json", owner_id=self.owner_id, relative_path="final/web-followup.v1.json",
                client_id=self.client_id)
        receipt = {
            "schema_version": "run-receipt.v1",
            **({"web_followup": web_followup} if web_followup is not None else {}),
            **({"search_plan": deepcopy((result_dict.get("telemetry") or {}).get("search_plan"))}
               if isinstance((result_dict.get("telemetry") or {}).get("search_plan"), Mapping)
               else ({"search_plan": resolve_search_plan(request_payload, sealed_roster)}
                     if isinstance(request_payload, Mapping) and "search_plan" in request_payload else {})),
            "run_id": run_id,
            "state": state,
            "roster_members": public_roster_members(sealed_roster),
            "engine": engine,
            "requested_model": "grok-4.6",
            **({"mode_resolution": mode_resolution} if mode_resolution else {}),
            "model_fallback": False,
            "contract_emitted": contract_document is not None,
            **(
                {
                    "contract_fallback_error": result_dict["contract_fallback_error"],
                }
                if isinstance(result_dict.get("contract_fallback_error"), dict)
                else {}
            ),
            **(
                {
                    "omitted_claims": result_dict["omitted_claims"],
                    "omitted_packets": result_dict["omitted_packets"],
                    **(
                        {
                            "omitted_sources": result_dict["omitted_sources"],
                        }
                        if isinstance(result_dict.get("omitted_sources"), list)
                        else {}
                    ),
                    **(
                        {
                            "rebound_packets": result_dict["rebound_packets"],
                        }
                        if isinstance(result_dict.get("rebound_packets"), list)
                        else {}
                    ),
                    **(
                        {
                            "downgraded_claims": result_dict["downgraded_claims"],
                        }
                        if isinstance(result_dict.get("downgraded_claims"), list)
                        else {}
                    ),
                }
                if isinstance(result_dict.get("omitted_claims"), list)
                else {}
            ),
            "local_source_bundle_sha256": result_dict.get(
                "local_source_bundle_sha256"
            ),
            **(
                {"host_quarantined_sources": host_quarantined_sources}
                if host_quarantined_sources
                else {}
            ),
            "inaccessible_audit_source_count": len(inaccessible_audit_sources),
            "inaccessible_audit_source_ids": [
                row["source_id"] for row in inaccessible_audit_sources
            ],
            "inaccessible_audit_sources": inaccessible_audit_sources,
            "provider_receipts": provider_receipts,
            "attempts_by_stop_reason": _attempts_by_stop_reason(
                provider_receipts, run_root=archive.path
            ),
            "search_queries": _search_queries_from_receipts(provider_receipts),
            "branch_genealogy": list(result_dict.get("branch_genealogy") or []),
            "profile_selections": profile_selections,
            "initial_phase_empty_by_profile_id": _initial_phase_empty_by_profile_id(
                result_dict
            ),
            **_empty_retry_receipt_fields(result_dict),
            "empty_resume_attempts_by_profile_id": _empty_resume_attempts_by_profile_id(
                result_dict
            ),
            "roster_delivery": roster_delivery,
            **({"error": receipt_error} if receipt_error else {}),
            "coverage_manifest": manifest,
            "sources_by_origin": dict(origin_summary),
            "n_web_exclusive": discovery_metrics["n_web_exclusive"],
            "shared_urls": discovery_metrics["shared_urls"],
            **({"tool_policy": echoed_policy} if echoed_policy else {}),
            "branch_budget": _receipt_branch_budget(
                request_payload if isinstance(request_payload, Mapping) else None
            ),
            **(
                {"template": template_block}
                if (
                    template_block := _receipt_template_identity(
                        request_payload if isinstance(request_payload, Mapping) else None
                    )
                )
                else {}
            ),
            "proposals": _receipt_proposals(result_dict),
            "verification": _receipt_verification(result_dict),
            **(
                {"pre_verification": pre_verification}
                if (
                    pre_verification := _receipt_pre_verification(result_dict)
                )
                else {}
            ),
            "capability_usage": capability_usage,
            "context_budget": context_budget,
            "propositions": _receipt_propositions(result_dict),
            **(
                {"usage_budget": usage_budget_block}
                if (usage_budget_block := _receipt_usage_budget(archive.path, result_dict))
                else {}
            ),
            **(
                {"campaign": campaign_receipt}
                if campaign_receipt
                else {}
            ),
            **(
                {"prior_record": prior_record}
                if (prior_record := _receipt_prior_record(result_dict))
                else {}
            ),
            "terminal_artifact_ids": [
                "controller-result-v1",
                RECORD_ARTIFACT_ID,
                "report-md",
                *(["web-followup-v1"] if web_followup is not None else []),
                *(["shared-research-contract-v1"] if contract_document is not None else []),
                *(["issue-packet-md"] if issue_packet_written else []),
            ],
        }
        self.catalog.add_artifact(
            run_id,
            "run-receipt-v1",
            json.dumps(receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            "application/json",
            owner_id=self.owner_id,
            relative_path="final/run-receipt.v1.json",
            client_id=self.client_id,
        )
        self._append_supervisor_marker(
            run_id,
            "exit",
            _supervisor_exit_code(state, result_dict),
        )
        verification = self.catalog.seal_run(
            run_id, owner_id=self.owner_id, client_id=self.client_id
        )
        final_result = result_dict
        final_result["seal"] = _plain(verification)
        self.catalog.update_run(
            run_id,
            state=state,
            result=final_result,
            owner_id=self.owner_id,
            fencing_token=fencing_token,
            client_id=self.client_id,
        )

    def _index_controller_evidence(
        self,
        run_id: str,
        result: Mapping[str, Any],
    ) -> None:
        claims = {
            str(item.get("claim_id")): item
            for item in result.get("claims", [])
            if isinstance(item, Mapping) and item.get("claim_id")
        }
        sources = {
            str(item.get("source_id")): item
            for item in result.get("sources", [])
            if isinstance(item, Mapping) and item.get("source_id")
        }
        rows = []
        for item in result.get("evidence", []):
            if not isinstance(item, Mapping):
                continue
            value = dict(item)
            claim = claims.get(str(value.get("claim_id")), {})
            source = sources.get(str(value.get("source_id")), {})
            value["claim_text"] = claim.get("text") or value.get("exact_gap") or "Unknown claim"
            value["source_uri"] = source.get("url")
            rows.append(value)
        if rows:
            from .models import IdempotencyConflict

            try:
                self.catalog.sync_evidence(
                    run_id,
                    rows,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )
            except IdempotencyConflict as exc:
                # Followup waves can re-emit the same evidence_id with updated
                # text; first durable write wins so seal can complete.
                warnings = result.get("warnings")
                if not isinstance(warnings, list):
                    warnings = []
                    result["warnings"] = warnings
                warnings.append(f"Skipped evidence reindex: {exc}")

    def _index_controller_artifacts(
        self,
        run_id: str,
        result: Mapping[str, Any],
        run_root: Path,
    ) -> None:
        def artifact_id(kind: str, relative: str) -> str:
            digest = hashlib.sha256(relative.encode("utf-8")).hexdigest()[:20]
            return f"{kind}-{digest}"

        for retained in result.get("retained_artifacts", []):
            if not isinstance(retained, Mapping):
                continue
            media_type = str(retained.get("media_type") or "application/octet-stream")
            for kind, path_key, hash_key, size_key, artifact_media in (
                ("source-raw", "raw_path", "raw_sha256", "raw_byte_count", media_type),
                (
                    "source-canonical",
                    "canonical_path",
                    "canonical_sha256",
                    "canonical_byte_count",
                    "text/plain",
                ),
            ):
                relative = retained.get(path_key)
                digest = retained.get(hash_key)
                if isinstance(relative, str) and isinstance(digest, str):
                    try:
                        self.catalog.register_existing_artifact(
                            run_id,
                            artifact_id(kind, relative),
                            relative,
                            artifact_media,
                            digest,
                            expected_size=retained.get(size_key),
                            owner_id=self.owner_id,
                            client_id=self.client_id,
                        )
                    except OSError as exc:
                        if kind == "source-raw" and relative.startswith("sources/raw/"):
                            from .archive import _host_quarantine_entry
                            from .host_quarantine import apply_host_quarantine

                            apply_host_quarantine(
                                result, [_host_quarantine_entry(relative, exc)]
                            )
                            continue
                        raise
        for receipt in result.get("provider_receipts", []):
            if not isinstance(receipt, Mapping):
                continue
            paths = receipt.get("provider_artifact_paths")
            if not isinstance(paths, Mapping):
                paths = {}
            # Backward-compatible traces remain indexable, but new Grok
            # receipts explicitly enumerate every immutable attempt artifact.
            if receipt.get("trace_path") and "trace" not in paths:
                paths = {**dict(paths), "trace": receipt["trace_path"]}
            native_proof = receipt.get("native_workflow")
            native_bundle_sha = native_proof.get("evidence_bundle_sha256") if isinstance(native_proof, Mapping) else None
            if receipt.get("provider") in {"grok-workflow", "grok-workflow-fixture"}:
                if (not {"trace", "receipt", "native_evidence"} <= set(paths)
                    or not isinstance(native_bundle_sha, str)
                    or re.fullmatch(r"[0-9a-f]{64}", native_bundle_sha) is None):
                    raise ServiceError("PROVIDER_ARCHIVE_INCOMPLETE", "native workflow receipt omits its retained family proof")
            elif "native_evidence" in paths:
                raise ServiceError("PROVIDER_ARCHIVE_INVALID", "native evidence bundle requires a native workflow receipt")
            expected_hashes = {
                "prompt": receipt.get("prompt_sha256"),
                "schema": receipt.get("schema_sha256"),
                "command": receipt.get("command_sha256"),
                "stdout": receipt.get("stdout_sha256"),
                "stderr": receipt.get("stderr_sha256"),
                "terminal": receipt.get("terminal_sha256"),
                "trace": receipt.get("trace_sha256"),
                "native_evidence": native_bundle_sha,
            }
            media_types = {
                "prompt": "text/markdown",
                "schema": "application/schema+json",
                "command": "application/json",
                "preflight": "application/json",
                "authorization": "application/json",
                "session_binding": "application/json",
                "stdout": "application/json",
                "stderr": "text/plain",
                "terminal": "application/json",
                "trace": "application/gzip",
                "receipt": "application/json",
                "native_evidence": "application/gzip",
            }
            required = {
                "prompt",
                "schema",
                "command",
                "preflight",
                "authorization",
                "session_binding",
                "stdout",
                "stderr",
                "terminal",
                "trace",
                "receipt",
            }
            if receipt.get("provider") == "grok-cli" and receipt.get("attempt_id") != "reconciled":
                missing = required - set(paths)
                if missing:
                    # Failed/ambiguous attempts may retain partial receipts after a
                    # collision or interrupted archive; do not fail the whole seal.
                    attempt_id = str(receipt.get("attempt_id") or "")
                    attempt_status = None
                    for attempt in result.get("attempts") or []:
                        if isinstance(attempt, Mapping) and attempt.get("attempt_id") == attempt_id:
                            attempt_status = attempt.get("status")
                            break
                    if attempt_status in {
                        "FAILED",
                        "AMBIGUOUS",
                        "BLOCKED_MODEL_OR_TRACE",
                        "CANCELLED",
                    }:
                        result.setdefault("warnings", []).append(
                            "Skipped incomplete provider archive for "
                            f"{attempt_id} ({attempt_status}): missing {sorted(missing)}"
                        )
                        continue
                    raise ServiceError(
                        "PROVIDER_ARCHIVE_INCOMPLETE",
                        f"provider receipt omits attempt artifacts: {sorted(missing)}",
                    )
                unexpected = set(paths) - required
                if unexpected:
                    raise ServiceError(
                        "PROVIDER_ARCHIVE_INVALID",
                        f"provider receipt contains unexpected attempt artifacts: {sorted(unexpected)}",
                    )
            validated: list[tuple[str, str, str, int]] = []
            artifact_bytes: dict[str, bytes] = {}
            for kind, path_value in paths.items():
                if kind not in media_types or not isinstance(path_value, str):
                    raise ServiceError(
                        "PROVIDER_ARCHIVE_INVALID",
                        f"unsupported provider artifact mapping {kind!r}",
                    )
                resolved = Path(path_value).resolve()
                try:
                    relative = resolved.relative_to(run_root.resolve()).as_posix()
                except ValueError as exc:
                    raise ServiceError(
                        "PROVIDER_ARTIFACT_OUTSIDE_ARCHIVE",
                        "provider artifacts must be retained below the run archive",
                    ) from exc
                if not resolved.is_file():
                    raise ServiceError(
                        "PROVIDER_ARCHIVE_INCOMPLETE",
                        f"provider artifact is missing: {relative}",
                    )
                raw = resolved.read_bytes()
                actual_hash = hashlib.sha256(raw).hexdigest()
                expected_hash = expected_hashes.get(str(kind))
                if isinstance(expected_hash, str) and expected_hash != actual_hash:
                    raise ServiceError(
                        "PROVIDER_ARTIFACT_HASH_MISMATCH",
                        f"receipt hash does not match {relative}",
                    )
                if kind == "preflight":
                    try:
                        preflight = json.loads(raw)
                        claimed = preflight.pop("sha256")
                    except (json.JSONDecodeError, KeyError, TypeError) as exc:
                        raise ServiceError(
                            "PROVIDER_PREFLIGHT_INVALID",
                            f"invalid provider preflight artifact: {relative}",
                        ) from exc
                    preflight_hash = hashlib.sha256(
                        json.dumps(
                            preflight,
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest()
                    if claimed != preflight_hash or claimed != receipt.get("preflight_sha256"):
                        raise ServiceError(
                            "PROVIDER_PREFLIGHT_HASH_MISMATCH",
                            f"preflight semantic hash does not match {relative}",
                        )
                if kind == "receipt":
                    try:
                        archived_receipt = json.loads(raw)
                    except json.JSONDecodeError as exc:
                        raise ServiceError(
                            "PROVIDER_RECEIPT_INVALID",
                            f"invalid provider receipt artifact: {relative}",
                        ) from exc
                    if archived_receipt != dict(receipt):
                        raise ServiceError(
                            "PROVIDER_RECEIPT_MISMATCH",
                            f"provider receipt bytes do not match controller receipt: {relative}",
                        )
                artifact_bytes[str(kind)] = raw
                validated.append(
                    (str(kind), relative, actual_hash, len(raw))
                )
            if (
                receipt.get("provider") == "grok-cli"
                and receipt.get("attempt_id") != "reconciled"
            ):
                self._validate_grok_attempt_bindings(
                    run_id,
                    receipt,
                    artifact_bytes,
                )
            for kind, relative, actual_hash, size in validated:
                self.catalog.register_existing_artifact(
                    run_id,
                    artifact_id(f"provider-{kind}", relative),
                    relative,
                    media_types[str(kind)],
                    actual_hash,
                    expected_size=size,
                    owner_id=self.owner_id,
                    client_id=self.client_id,
                )

    @staticmethod
    def _validate_grok_attempt_bindings(
        run_id: str,
        receipt: Mapping[str, Any],
        artifacts: Mapping[str, bytes],
    ) -> None:
        """Cross-bind the two unhashed identity artifacts before indexing.

        ``authorization.json`` and ``session-binding.json`` deliberately carry
        campaign and physical-attempt identity that is not represented by a
        standalone byte hash in :class:`ProviderReceipt`.  Parsing and binding
        them here closes the provider-return/final-seal race: contradictory
        bytes cannot become the archive's canonical account merely because
        every other artifact hash still matches.
        """

        from .provider import (
            ASSIGNED_TOOLS,
            KNOWN_WEB_TOOL_CONTRACTS,
            TOOL_CONTRACT_ASSIGNED,
            TOOL_CONTRACT_NONE,
            TOOL_CONTRACT_WEB,
        )

        def object_artifact(kind: str) -> dict[str, Any]:
            try:
                value = json.loads(artifacts[kind])
            except (KeyError, UnicodeError, json.JSONDecodeError) as exc:
                raise ServiceError(
                    "PROVIDER_ARCHIVE_INVALID",
                    f"provider {kind} artifact is not valid JSON",
                ) from exc
            if not isinstance(value, dict):
                raise ServiceError(
                    "PROVIDER_ARCHIVE_INVALID",
                    f"provider {kind} artifact must be an object",
                )
            return value

        authorization = object_artifact("authorization")
        session_binding = object_artifact("session_binding")
        authorization_fields = {
            "campaign_id",
            "authorization_sha256",
            "stage_id",
            "run_id",
            "attempt_id",
            "session_id",
            "requested_model",
            "tool_contract",
            "allowed_tools",
            "frozen_corpus_sha256",
            "frozen_corpus_payload_sha256",
            "authorization_grant_path",
            "authorization_grant_sha256",
        }
        injected_fields = authorization_fields | {"authorization_state"}
        if frozenset(authorization) not in {
            frozenset(authorization_fields),
            frozenset(injected_fields),
        }:
            raise ServiceError(
                "PROVIDER_ARCHIVE_INVALID",
                "provider authorization artifact has an unsupported shape",
            )
        session_fields = {
            "run_id",
            "attempt_id",
            "session_id",
            "resume",
            "tool_contract",
            "frozen_corpus_sha256",
            "frozen_corpus_payload_sha256",
        }
        if set(session_binding) != session_fields or type(session_binding.get("resume")) is not bool:
            raise ServiceError(
                "PROVIDER_ARCHIVE_INVALID",
                "provider session binding artifact has an unsupported shape",
            )

        attempt_id = receipt.get("attempt_id")
        session_id = receipt.get("session_id")
        if not isinstance(attempt_id, str) or not attempt_id.strip():
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider receipt has no physical attempt identity",
            )
        try:
            uuid.UUID(str(session_id))
        except (TypeError, ValueError) as exc:
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider receipt session_id is not a UUID",
            ) from exc

        tool_contract = receipt.get("tool_contract")
        if tool_contract not in {
            TOOL_CONTRACT_WEB,
            TOOL_CONTRACT_NONE,
            TOOL_CONTRACT_ASSIGNED,
        }:
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider receipt tool contract is invalid",
            )
        frozen_corpus_sha256 = receipt.get("frozen_corpus_sha256")
        frozen_payload_sha256 = receipt.get("frozen_corpus_payload_sha256")

        def _sha256(value: object) -> bool:
            return isinstance(value, str) and bool(re.fullmatch(r"[a-f0-9]{64}", value))

        if tool_contract in {TOOL_CONTRACT_WEB, TOOL_CONTRACT_ASSIGNED}:
            if frozen_corpus_sha256 is not None or frozen_payload_sha256 is not None:
                raise ServiceError(
                    "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                    f"{tool_contract} provider receipt cannot carry a frozen corpus binding",
                )
            expected_contracts = (
                KNOWN_WEB_TOOL_CONTRACTS
                if tool_contract == TOOL_CONTRACT_WEB
                else (ASSIGNED_TOOLS,)
            )
        elif frozen_corpus_sha256 is None and frozen_payload_sha256 is None:
            # Operational BATCHES NONE: no frozen corpus, no tools.
            expected_contracts = (frozenset(),)
        elif _sha256(frozen_corpus_sha256) and _sha256(frozen_payload_sha256):
            expected_contracts = (frozenset(),)
        else:
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "NONE provider receipt requires both frozen corpus hashes or neither",
            )

        expected_identity = {
            "run_id": run_id,
            "attempt_id": attempt_id,
            "session_id": session_id,
            "tool_contract": tool_contract,
            "frozen_corpus_sha256": frozen_corpus_sha256,
            "frozen_corpus_payload_sha256": frozen_payload_sha256,
        }
        if any(
            authorization.get(name) != value
            or session_binding.get(name) != value
            for name, value in expected_identity.items()
        ):
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider authorization/session identity differs from the receipt",
            )
        if (
            receipt.get("requested_model") != "grok-4.6"
            or receipt.get("resolved_model") != "grok-4.6"
            or receipt.get("expected_backend_model") != "grok-4.6-build"
            or receipt.get("observed_backend_model") != "grok-4.6-build"
            or authorization.get("requested_model") != receipt.get("requested_model")
        ):
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider authorization/receipt model binding is invalid",
            )
        allowed_tools = authorization.get("allowed_tools")
        if (
            not isinstance(allowed_tools, list)
            or len(allowed_tools) != len(set(allowed_tools))
            or frozenset(allowed_tools) not in expected_contracts
        ):
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider authorization tool binding is invalid",
            )

        injected = set(authorization) == injected_fields
        if injected:
            # Null-grant shapes: test fixture or default local Grok login (no token).
            if authorization.get("authorization_state") not in {
                "injected_test_runner",
                "local_operator_login",
            }:
                raise ServiceError(
                    "PROVIDER_ARCHIVE_INVALID",
                    "provider injected authorization state is invalid",
                )
            expected_null = (
                "campaign_id",
                "authorization_sha256",
                "stage_id",
                "authorization_grant_path",
                "authorization_grant_sha256",
            )
            if any(authorization.get(name) is not None for name in expected_null) or any(
                receipt.get(name) is not None
                for name in (
                    "campaign_id",
                    "authorization_sha256",
                    "campaign_stage_id",
                    "authorization_grant_sha256",
                )
            ):
                raise ServiceError(
                    "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                    "injected provider authorization cannot claim a live campaign grant",
                )
            return

        campaign_pairs = (
            ("campaign_id", "campaign_id"),
            ("authorization_sha256", "authorization_sha256"),
            ("stage_id", "campaign_stage_id"),
            ("authorization_grant_sha256", "authorization_grant_sha256"),
        )
        if any(
            not isinstance(authorization.get(auth_name), str)
            or not str(authorization[auth_name]).strip()
            or authorization.get(auth_name) != receipt.get(receipt_name)
            for auth_name, receipt_name in campaign_pairs
        ):
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider campaign authorization differs from the receipt",
            )
        for digest_name in ("authorization_sha256", "authorization_grant_sha256"):
            if not re.fullmatch(r"[a-f0-9]{64}", str(authorization[digest_name])):
                raise ServiceError(
                    "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                    f"provider {digest_name} is not a sealed SHA-256",
                )
        grant_path = authorization.get("authorization_grant_path")
        if not isinstance(grant_path, str) or not grant_path.strip():
            raise ServiceError(
                "PROVIDER_ARTIFACT_BINDING_MISMATCH",
                "provider authorization grant path is missing",
            )

    def _open_satellite_catalogs(self) -> list[Any]:
        catalogs, _warnings = self._satellite_scope()
        return catalogs

    def _satellite_scope(self) -> tuple[list[Any], list[dict[str, str]]]:
        if self._satellite_catalogs is not None and self._satellite_warnings is not None:
            return self._satellite_catalogs, list(self._satellite_warnings)
        from .catalog import Catalog

        configured = os.environ.get("RESEARCH_SWARM_EXTERNAL_ROOTS", "")
        opened: list[Any] = []
        warnings: list[dict[str, str]] = []
        seen: set[Path] = {self.root}
        for value in configured.split(os.pathsep):
            if not value.strip():
                continue
            path = Path(value).expanduser().resolve()
            if path in seen:
                continue
            seen.add(path)
            try:
                opened.append(Catalog.open_existing(path))
            except Exception as exc:
                warnings.append({"root": str(path), "reason": str(exc)})
        self._satellite_catalogs = opened
        self._satellite_warnings = warnings
        return opened, list(warnings)

    def _catalog_scope(self, satellite: bool) -> tuple[str | None, str | None]:
        if satellite:
            return None, None
        return self.owner_id, self.client_id

    def _resolve_run(self, run_id: str) -> tuple[Any, Any, bool]:
        from .catalog import RunNotFoundError

        try:
            record = self.catalog.get_run(
                run_id,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
            return self.catalog, record, False
        except RunNotFoundError:
            pass
        except Exception as exc:
            raise self._translate(exc) from exc
        for catalog in self._open_satellite_catalogs():
            try:
                record = catalog.get_run(run_id, owner_id=None, client_id=None)
                return catalog, record, True
            except RunNotFoundError:
                continue
            except Exception:
                continue
        raise self._translate(RunNotFoundError(run_id))

    def _get(self, run_id: str) -> Any:
        try:
            return self.catalog.get_run(
                run_id,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
        except Exception as exc:
            raise self._translate(exc) from exc

    def _prior_ingest(
        self, prior: Any, *, projection_tokens: int | None = None
    ) -> dict[str, Any] | None:
        from .archive import read_path_against_recorded_seal
        from .catalog import Catalog
        from .models import CatalogError
        from .research_record import (
            RECORD_ARTIFACT_ID,
            RECORD_RELATIVE_PATH,
            compact_ingest,
            parse_canonical_record,
        )

        value = _plain(prior)
        if str(value.get("state") or "").upper() not in TERMINAL_STATES:
            return None
        parent_id = str(value["run_id"])
        try:
            parent = self.catalog.get_run(
                parent_id, owner_id=self.owner_id, client_id=self.client_id
            )
            recorded = Catalog._recorded_seal_digest(parent)
            if recorded:
                raw = read_path_against_recorded_seal(
                    self.catalog.archive(parent_id),
                    RECORD_RELATIVE_PATH,
                    recorded,
                )
                canonical = parse_canonical_record(raw)
                digest_state = "MATCHED"
            else:
                try:
                    artifact = self.catalog.read_artifact(
                        parent_id,
                        RECORD_ARTIFACT_ID,
                        owner_id=self.owner_id,
                        client_id=self.client_id,
                    )
                except CatalogError as exc:
                    raise ServiceError(
                        "PRIOR_RECORD_MISSING",
                        "continue_research on a terminal run requires "
                        "final/research-record.v1.json",
                    ) from exc
                canonical = parse_canonical_record(artifact["content"])
                digest_state = "UNRECORDED_LEGACY"
        except ServiceError:
            raise
        except FileNotFoundError as exc:
            raise ServiceError(
                "PRIOR_RECORD_MISSING",
                "continue_research on a terminal run requires "
                "final/research-record.v1.json",
            ) from exc
        except Exception as exc:
            raise self._translate(exc) from exc
        tokens = projection_tokens if isinstance(projection_tokens, int) else None
        ingest = compact_ingest(canonical, projection_tokens=tokens)
        ingest["parent_seal"] = {
            "seal_sha256": recorded,
            "seal_digest_state": digest_state,
        }
        return ingest

    def _mode_resolution_note(
        self,
        request: Mapping[str, Any],
        roster: Mapping[str, Any] | None,
    ) -> dict[str, str] | None:
        if roster is None:
            return None
        request_mode = str(request.get("mode") or "AUTO")
        topology = str(roster.get("topology") or "")
        if explicit_mode_contradicts_topology(request_mode, topology):
            raise ServiceError(
                "MODE_TOPOLOGY_MISMATCH",
                f"request.mode={request_mode} contradicts roster.topology={topology}; "
                "with a roster, topology governs",
            )
        return mode_resolution_for_roster(request_mode, topology)

    def _write_mode_resolution(
        self, run_id: str, note: Mapping[str, Any] | None
    ) -> None:
        if note is None:
            return
        archive = self.catalog.archive(run_id)
        destination = archive.path / MODE_RESOLUTION_RELATIVE
        if archive.sealed or destination.is_file():
            return
        archive.write_atomic(MODE_RESOLUTION_RELATIVE, dict(note))

    def _write_usage_estimate(
        self,
        run_id: str,
        estimate: Mapping[str, Any],
        *,
        campaign_reservation: Mapping[str, Any] | None,
    ) -> None:
        archive = self.catalog.archive(run_id)
        destination = archive.path / "runtime" / "usage-estimate.v1.json"
        if archive.sealed or destination.is_file():
            return
        payload = {"schema_version": "usage-estimate.v1", **dict(estimate)}
        if campaign_reservation:
            payload["campaign"] = dict(campaign_reservation)
        archive.write_atomic("runtime/usage-estimate.v1.json", payload)

    def _run_response(
        self,
        record: Any,
        *,
        catalog: Any | None = None,
        satellite: bool = False,
    ) -> dict[str, Any]:
        value = _plain(record)
        run_id = str(value["run_id"])
        state = str(value.get("state", "UNKNOWN")).upper()
        response: dict[str, Any] = {
            "run_id": run_id,
            "consumer_reporting_notice": CONSUMER_REPORTING_NOTICE,
            "output_contract": _recorded_output_contract(None),
            "uri": f"research://runs/{run_id}",
            "state": state,
            "cancel_requested": bool(value.get("cancel_requested")),
            "poll_after_ms": 0 if state in TERMINAL_STATES else POLL_AFTER_MS,
            "continuation_of": value.get("continuation_of"),
            "created_at": value.get("created_at"),
            "updated_at": value.get("updated_at"),
        }
        if value.get("result") is not None:
            response["result"] = value["result"]
            if isinstance(value["result"], Mapping):
                self._apply_provider_context(response, value["result"])
                failed_rows = _failed_branch_rows(value["result"])
                if failed_rows:
                    # Top-level so MCP/get_research clients see failures without
                    # opening the multi-MB result body.
                    response["failed_branch_count"] = len(failed_rows)
                    response["failed_branch_codes"] = sorted(
                        {row["code"] for row in failed_rows}
                    )
                    response["failed_branch_notice"] = _failed_branch_notice(failed_rows)
                inaccessible_rows = _inaccessible_audit_source_rows(value["result"])
                if inaccessible_rows:
                    response["inaccessible_audit_source_count"] = len(
                        inaccessible_rows
                    )
                    response["inaccessible_audit_source_ids"] = [
                        row["source_id"] for row in inaccessible_rows
                    ]
                    response["inaccessible_audit_source_notice"] = (
                        _inaccessible_audit_source_notice(inaccessible_rows)
                    )
                delivery = value["result"].get("roster_delivery")
                if not isinstance(delivery, Mapping):
                    delivery = derive_roster_delivery(value["result"])
                response["roster_delivery"] = delivery
                notice = roster_partial_notice(delivery)
                if notice:
                    response["roster_partial_notice"] = notice
                tool_notice = required_tool_notice(delivery)
                if tool_notice:
                    response["required_tool_notice"] = tool_notice
        if "provider_kind" not in response:
            request_path = (catalog or self.catalog).archive(run_id).path / "request.v1.json"
            try:
                provider_request = json.loads(request_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                provider_request = {}
            self._apply_provider_context(response, self._configured_provider_context(provider_request))
        if value.get("input_required") is not None:
            response["input_required"] = value["input_required"]
        if catalog is not None:
            response["archive_root"] = str(catalog.root)
            response["satellite"] = satellite
            try:
                roster = catalog.load_roster(run_id)
            except Exception:
                roster = None
            members = public_roster_members(roster)
            if members:
                response["roster_members"] = members
        archive_catalog = catalog if catalog is not None else self.catalog
        try:
            note = _load_mode_resolution(archive_catalog.archive(run_id))
        except Exception:
            note = None
        if note is not None:
            response["mode_resolution"] = note
        if state == "WAITING_FOR_INPUT" and "usage_budget" not in response:
            parked_budget = _owner_input_park_usage_budget(
                archive_catalog,
                run_id,
                satellite=satellite,
                owner_id=self.owner_id,
                client_id=self.client_id,
            )
            if parked_budget is not None:
                response["usage_budget"] = parked_budget
        return response

    def _retrieval_notice(self, request: Any) -> dict[str, Any]:
        """Declared retrieval intent for the start/continue response."""

        from .intake import retrieval_intake_notice

        if isinstance(request, Mapping):
            return retrieval_intake_notice(request)
        # A caller that hands over an already parsed ResearchRequest has made
        # the choice explicitly; there is no undeclared shape left to warn on.
        return retrieval_intake_notice(_request_dict(request))

    def _intake_context_budget(self, run_id: str) -> dict[str, Any]:
        from .context_budget import intake_context_budget

        try:
            root = self.catalog.archive(run_id).path
        except Exception:
            root = None
        return intake_context_budget(root)

    def _configured_provider_context(self, request: Mapping[str, Any] | None = None) -> dict[str, Any]:
        fixture_configured = bool(os.environ.get("RESEARCH_SWARM_TEST_PROVIDER_FIXTURE"))
        trusted_test_mode = os.environ.get("RESEARCH_SWARM_TEST_MODE") == "1"
        if fixture_configured:
            return {
                "provider_kind": "scripted_fixture",
                "test_mode": trusted_test_mode,
                "status": (
                    "READY_CONTROLLED"
                    if trusted_test_mode
                    else "BLOCKED_TEST_MODE_REQUIRED"
                ),
            }
        if self._provider_factory is not None:
            return {
                "provider_kind": "injected_controlled",
                "test_mode": True,
                "status": "READY_CONTROLLED",
            }
        return {
            "provider_kind": ("grok_workflow_live" if isinstance(request, Mapping) and "native_workflow" in request
                              else "grok_cli_live"),
            "test_mode": False,
            "status": "CONFIGURED_NOT_YET_TRACE_VERIFIED",
        }

    def _require_native_workflow_candidate(self, request: Mapping[str, Any]) -> None:
        if "native_workflow" not in request or self._provider_factory is not None:
            return
        if os.environ.get("RESEARCH_SWARM_TEST_PROVIDER_FIXTURE") and os.environ.get("RESEARCH_SWARM_TEST_MODE") == "1":
            return
        from .native_workflow_worker import QUALIFIED_NATIVE_BINARY_SHA256

        self._candidate_snapshot()
        if self._operator_candidate is None or self._operator_candidate.binary_pin.sha256 != QUALIFIED_NATIVE_BINARY_SHA256:
            raise ServiceError("NATIVE_WORKFLOW_BINARY_UNQUALIFIED", "native_workflow requires the qualified operator candidate before a run can start")

    def _candidate_snapshot(self) -> dict[str, Any] | None:
        if not self._candidate_loaded:
            try:
                self._operator_candidate = load_grok_candidate(self._candidate_environment)
            except GrokIsolationError as exc:
                raise ServiceError(exc.code, exc.message) from exc
            self._candidate_loaded = True
        candidate = self._operator_candidate
        if candidate is None:
            return None
        try:
            candidate.assert_unchanged()
        except GrokIsolationError as exc:
            raise ServiceError(exc.code, exc.message) from exc
        return candidate.snapshot()

    def _assert_run_candidate_binding(self, run_id: str) -> None:
        """A resume cannot silently change the operator's runtime selection."""
        from .archive import canonical_json, sha256_bytes
        run_root = self.catalog.archive(run_id).path
        path = run_root / CONFIGURATION_RELATIVE_PATH
        expected = self._candidate_snapshot()
        try:
            manifest_path = run_root / "manifest.v1.json"
            _require_regular(manifest_path, "run manifest")
            manifest = json.loads(manifest_path.read_bytes())
            marker = manifest.get("provider_configuration_sha256")
            if marker is None and expected is None and not path.exists() and not path.is_symlink():
                return  # Existing default-binary runs keep their original behavior.
            _require_regular(path, "operator provider configuration binding")
            if expected is None or path.stat().st_size > 64 * 1024:
                raise ValueError("configuration binding differs")
            raw = path.read_bytes()
            if raw != canonical_json(expected) or marker != sha256_bytes(raw):
                raise ValueError("configuration binding differs")
        except (OSError, ValueError, AttributeError, GrokIsolationError):
            raise ServiceError("BLOCKED_PROVIDER_CANDIDATE_DRIFT",
                               "Operator Grok candidate configuration differs from the run binding") from None

    @staticmethod
    def _load_test_provider_barrier() -> tuple[Path, float] | None:
        """Validate the opt-in file barrier used only by detached wire tests."""

        file_value = os.environ.get("RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE")
        timeout_value = os.environ.get(
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS"
        )
        if file_value is None and timeout_value is None:
            return None
        if os.environ.get("RESEARCH_SWARM_TEST_MODE") != "1":
            raise ServiceError(
                "TEST_PROVIDER_BARRIER_DISABLED",
                "provider barrier requires trusted RESEARCH_SWARM_TEST_MODE=1",
            )
        if not os.environ.get("RESEARCH_SWARM_TEST_PROVIDER_FIXTURE"):
            raise ServiceError(
                "TEST_PROVIDER_BARRIER_REQUIRES_FIXTURE",
                "provider barrier is forbidden for the live provider",
            )
        if not file_value or not timeout_value:
            raise ServiceError(
                "INVALID_TEST_PROVIDER_BARRIER",
                "provider barrier file and timeout must both be explicitly configured",
            )
        try:
            timeout_seconds = float(timeout_value)
        except ValueError as exc:
            raise ServiceError(
                "INVALID_TEST_PROVIDER_BARRIER",
                "provider barrier timeout must be numeric",
            ) from exc
        if not 0.1 <= timeout_seconds <= 300:
            raise ServiceError(
                "INVALID_TEST_PROVIDER_BARRIER",
                "provider barrier timeout must be between 0.1 and 300 seconds",
            )
        release_file = Path(file_value).expanduser().resolve()
        if not release_file.name or not release_file.parent.is_dir():
            raise ServiceError(
                "INVALID_TEST_PROVIDER_BARRIER",
                "provider barrier file must have an existing parent directory",
            )
        return release_file, timeout_seconds

    @staticmethod
    def _apply_provider_context(
        response: dict[str, Any],
        source: Mapping[str, Any],
    ) -> None:
        kind = source.get("provider_kind")
        test_mode = source.get("test_mode")
        if isinstance(kind, str) and kind:
            response["provider_kind"] = kind
        if isinstance(test_mode, bool):
            response["test_mode"] = test_mode

    def _reserve(self, operation: str, key: str, payload: Mapping[str, Any]) -> Any:
        try:
            return self.catalog.reserve_mutation(
                self.owner_id,
                operation,
                key,
                dict(payload),
            )
        except Exception as exc:
            raise self._translate(exc) from exc

    def _reservation_result(self, reservation: Any) -> dict[str, Any] | None:
        value = _plain(reservation)
        if not value.get("is_replay"):
            return None
        if value.get("status") == "PENDING":
            try:
                reservation = self.catalog.wait_mutation(
                    str(value["owner_id"]),
                    str(value["operation"]),
                    str(value["key"]),
                    timeout_seconds=5.0,
                )
            except Exception as exc:
                raise self._translate(exc) from exc
            value = _plain(reservation)
        status = str(value.get("status", "UNKNOWN")).upper()
        if status == "PENDING":
            raise ServiceError(
                "IDEMPOTENT_MUTATION_PENDING",
                "the matching mutation is still in progress; retry with the same idempotency key",
            )
        if status == "FAILED":
            raise ServiceError(
                "IDEMPOTENT_MUTATION_FAILED",
                str(value.get("error") or "the original mutation failed"),
            )
        if status != "COMPLETE":
            raise ServiceError(
                "IDEMPOTENT_MUTATION_STATE_INVALID",
                f"unsupported replay state {status}",
            )
        result = value.get("result")
        if not isinstance(result, Mapping):
            raise ServiceError(
                "IDEMPOTENT_MUTATION_RESULT_INVALID",
                "the completed mutation has no stable object result",
            )
        return dict(result)

    def _complete_reservation(self, reservation: Any, result: Mapping[str, Any]) -> None:
        try:
            self.catalog.complete_mutation(reservation, dict(result))
        except TypeError:
            self.catalog.complete_mutation(_plain(reservation).get("token"), dict(result))

    def _launch_detached(self, run_id: str) -> None:
        self._assert_run_candidate_binding(run_id)
        command = [
            sys.executable,
            "-m",
            "research_swarm.cli",
            "--root",
            str(self.root),
            "_supervise",
            run_id,
        ]
        log_path = self._supervisor_log_path(run_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        child_env = {
            **os.environ,
            "RESEARCH_SWARM_ROOT": str(self.root),
            "RESEARCH_SWARM_OWNER_ID": self.owner_id,
            "RESEARCH_SWARM_CLIENT_ID": self.client_id,
            "RESEARCH_SWARM_SUPERVISOR_LOG": str(log_path),
        }
        if self._operator_candidate is not None:
            child_env.update(self._operator_candidate.child_environment())
        else:
            # Ambient mutation after service construction cannot opt a worker in.
            child_env.pop(CANDIDATE_PATH_ENV, None)
            child_env.pop(CANDIDATE_SHA_ENV, None)
        working_directory = os.getcwd()
        if os.name == "nt":
            # MCP clients commonly terminate the entire stdio process tree. A
            # direct Popen child therefore is not durable on Windows even with
            # DETACHED_PROCESS. Win32_Process.Create makes the supervisor a CIM
            # service child, outside the client-owned process tree. CurrentDirectory
            # must be the caller's cwd: WMI does not inherit it, and without it
            # `python -m research_swarm` resolves through the editable install.
            arguments = self._windows_cim_create_arguments(
                command,
                child_env,
                current_directory=working_directory,
            )
            broker_script = self._windows_cim_create_broker_script(arguments)
            broker_encoded = base64.b64encode(broker_script.encode("utf-16le")).decode("ascii")
            try:
                completed = subprocess.run(
                    [
                        "powershell.exe",
                        "-NoProfile",
                        "-NonInteractive",
                        "-EncodedCommand",
                        broker_encoded,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ServiceError("SUPERVISOR_LAUNCH_FAILED", str(exc)) from exc
            if completed.returncode != 0:
                raise ServiceError(
                    "SUPERVISOR_LAUNCH_FAILED",
                    (completed.stderr or completed.stdout or "CIM process creation failed")[-2000:],
                )
            return
        log_handle = log_path.open("ab")
        try:
            subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=log_handle,
                close_fds=True,
                cwd=working_directory,
                env=child_env,
                start_new_session=True,
            )
        except OSError as exc:
            raise ServiceError("SUPERVISOR_LAUNCH_FAILED", str(exc)) from exc
        finally:
            log_handle.close()

    @staticmethod
    def _ps_literal(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    def _windows_cim_create_arguments(
        self,
        command: Sequence[str],
        child_env: Mapping[str, str],
        *,
        current_directory: str | None = None,
    ) -> dict[str, str]:
        """Return Win32_Process.Create arguments for a detached supervisor."""

        exported = self._windows_supervisor_environment(child_env)
        target_lines = [
            f"$env:{key}={self._ps_literal(value)}" for key, value in exported.items()
        ]
        # The child records its own stdout and stderr from
        # RESEARCH_SWARM_SUPERVISOR_LOG. A PowerShell redirect would lock that
        # file and the supervisor would die before the first attempt.
        target_lines.append(
            "& "
            + self._ps_literal(command[0])
            + " "
            + " ".join(self._ps_literal(value) for value in command[1:])
        )
        target_lines.append("exit $LASTEXITCODE")
        target_encoded = base64.b64encode(
            ";".join(target_lines).encode("utf-16le")
        ).decode("ascii")
        target_command = subprocess.list2cmdline(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-EncodedCommand",
                target_encoded,
            ]
        )
        directory = (
            current_directory if current_directory is not None else os.getcwd()
        )
        return {
            "CommandLine": target_command,
            "CurrentDirectory": directory,
        }

    def _windows_cim_create_broker_script(self, arguments: Mapping[str, str]) -> str:
        assigned = ";".join(
            f"{key}={self._ps_literal(value)}" for key, value in arguments.items()
        )
        return (
            "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            f"-Arguments @{{{assigned}}};"
            "if($r.ReturnValue -ne 0){exit $r.ReturnValue}"
        )

    @staticmethod
    def _windows_supervisor_environment(
        environment: Mapping[str, str],
    ) -> dict[str, str]:
        """Return the exact trusted environment inherited by a CIM child.

        Windows MCP clients can close their whole process tree, so the
        supervisor is created through Win32_Process.Create.  That boundary
        does not inherit the caller environment automatically.  In
        particular, a live campaign's one-attempt token and the sealed Grok
        isolation paths must survive the stdio disconnect; omitting them would
        turn an accepted run into an unauthorised provider invocation.

        Only explicit control/path values cross this boundary.  Authentication
        bytes are never copied or serialized: ``RESEARCH_SWARM_GROK_AUTH_PATH``
        is merely a reference consumed by Grok's credential manager.
        """

        allowed = {
            "PATH",
            "PYTHONPATH",
            "RUST_LOG",
            "RESEARCH_SWARM_ROOT",
            "RESEARCH_SWARM_OWNER_ID",
            "RESEARCH_SWARM_CLIENT_ID",
            "RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN",
            "RESEARCH_SWARM_REQUIRE_LIVE_TOKEN",
            "RESEARCH_SWARM_GROK_ISOLATION_ROOT",
            "RESEARCH_SWARM_GROK_AUTH_PATH",
            CANDIDATE_PATH_ENV,
            CANDIDATE_SHA_ENV,
            "RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH",
            "RESEARCH_SWARM_TEST_MODE",
            "RESEARCH_SWARM_TEST_PROVIDER_FIXTURE",
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_FILE",
            "RESEARCH_SWARM_TEST_PROVIDER_BARRIER_TIMEOUT_SECONDS",
            "RESEARCH_SWARM_SUPERVISOR_LOG",
        }
        return {
            key: value
            for key, value in environment.items()
            if key in allowed
        }

    @staticmethod
    def _artifact_uri(run_id: str, artifact_id: str) -> str:
        if not _IDENTITY.fullmatch(run_id) or not _IDENTITY.fullmatch(artifact_id):
            raise ServiceError("INVALID_ARTIFACT_ID", "unsafe run or artifact identifier")
        return f"research://runs/{run_id}/artifacts/{artifact_id}"

    @staticmethod
    def _translate(exc: Exception) -> ServiceError:
        if isinstance(exc, ServiceError):
            return exc
        stable_codes = {
            "AccessDeniedError": "ACCESS_DENIED",
            "ArchiveError": "ARCHIVE_ERROR",
            "ArchiveSealedError": "ARCHIVE_SEALED",
            "CatalogError": "CATALOG_ERROR",
            "IdempotencyConflict": "IDEMPOTENCY_CONFLICT",
            "IntakeError": "INVALID_RESEARCH_REQUEST",
            "LeaseConflict": "LEASE_HELD",
            "RunNotFoundError": "RUN_NOT_FOUND",
            "StaleFencingToken": "STALE_FENCING_TOKEN",
        }
        code = str(
            getattr(exc, "code", stable_codes.get(type(exc).__name__, "STORE_ERROR"))
        )
        message = str(getattr(exc, "message", exc))
        return ServiceError(code, message)


__all__ = [
    "POLL_AFTER_MS",
    "DEFAULT_ARTIFACT_CHUNK_BYTES",
    "MAX_ARTIFACT_CHUNK_BYTES",
    "ResearchService",
    "ServiceError",
    "TERMINAL_STATES",
    "default_archive_root",
]
