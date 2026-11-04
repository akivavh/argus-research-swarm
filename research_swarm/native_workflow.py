"""Offline, pending-only projection of the pinned native deep-research format.

This correlates caller-supplied retained data, not an authenticated provider
receipt. It neither runs Grok nor participates in live provider/controller paths.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
from typing import Any, Mapping, NoReturn, Sequence
from urllib.parse import urlsplit

from .archive import canonical_json
from .provider import ProviderError, WorkerOutput, _require_session_binding


# deep_research.rhai at xai-org/grok-build c845c64290aaae607c4e2994ac6b82843a30acd8.
# Candidate order, cap and verifier sharding below belong to this script only.
DEEP_RESEARCH_SCRIPT_SHA256 = "241c483c83fb88004907e7afb8fcc544a791f293ff9d2cdafb917c919c09d5f5"


@dataclass(frozen=True)
class NativeCandidateProjection:
    worker_output: WorkerOutput
    provenance: dict[str, Any]
    usage_total: None = None
    usage_missing_reason: str = (
        "Pending-only projection has no authoritative family token total; "
        "parent rollups and child counters may overlap or be incomplete."
    )


def _invalid(message: str) -> NoReturn:
    raise ProviderError("NATIVE_WORKFLOW_INVALID", message)


def _trim(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _http_url(value: Any) -> bool:
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return False
    try:
        parsed = urlsplit(value)
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname)
    except ValueError:
        return False


def project_deep_research_candidates(
    *,
    parent_session_id: str,
    workflow_id: str,
    script_sha256: str,
    observed_at: str,
    state: Mapping[str, Any],
    journal: Sequence[Mapping[str, Any]],
    session_documents: Mapping[str, Sequence[Any]],
) -> NativeCandidateProjection:
    """Retain native judgments separately; emit only leads/insufficient claims.

    The caller supplies the SHA-256 of the retained script and the separately
    captured documents for every physical session, including cancelled children.
    State membership, exact per-session bindings and verifier assignments must
    agree. These correlation checks do not establish native event authenticity,
    source applicability, origin bytes, exact citations or complete usage.

    No native evidence/quote/supported flag becomes an Argus citation or a
    verification_result. Unsupported and citation-less verdicts remain pending
    too. Missing/duplicate/foreign verdict IDs reject the import rather than
    inventing a verdict or silently selecting one of conflicting judgments.
    """
    if script_sha256 != DEEP_RESEARCH_SCRIPT_SHA256:
        _invalid("unsupported native script; candidate ordering is not established")
    if not workflow_id or state.get("run_id") != workflow_id:
        _invalid("workflow identity does not match the expected family")
    if state.get("status") != "complete":
        _invalid("a completed retained workflow snapshot is required")
    if not isinstance(observed_at, str) or not observed_at.strip():
        _invalid("the host observation timestamp is required")

    agents: dict[str, Mapping[str, Any]] = {}
    rows = state.get("agents")
    if not isinstance(rows, list):
        _invalid("native state omits physical agents")
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("agent_id"), str):
            _invalid("invalid native agent identity")
        sid = row["agent_id"]
        if sid in agents or sid == parent_session_id:
            _invalid("duplicate native physical session")
        agents[sid] = row
    if set(session_documents) != {parent_session_id, *agents}:
        _invalid("physical session documents do not match the declared family")
    bound_sessions: set[str] = set()
    for sid, documents in session_documents.items():
        try:
            bound = _require_session_binding(documents, sid)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderError("NATIVE_WORKFLOW_INVALID", "malformed physical session binding") from exc
        if bound in bound_sessions:
            _invalid("duplicate native physical session after UUID normalization")
        bound_sessions.add(bound)

    jobs: dict[str, Mapping[str, Any]] = {}
    seen_agents: set[str] = set()
    for entry in journal:
        if not isinstance(entry, Mapping):
            _invalid("invalid native journal row")
        if entry.get("kind") != "spawn_agent":
            continue
        result = entry.get("result")
        if not isinstance(result, Mapping):
            _invalid("invalid native spawn result")
        sid = result.get("agent_id")
        if not isinstance(sid, str) or sid not in agents or sid in seen_agents:
            _invalid("duplicate or foreign journal agent")
        seen_agents.add(sid)
        agent = agents[sid]
        label = agent.get("label")
        if not isinstance(label, str) or label in jobs:
            _invalid("duplicate or missing native job label")
        if result.get("success") is not True or result.get("cancelled") is not False or agent.get("state") != "done":
            _invalid("journal output is not a completed successful native job")
        jobs[label] = result

    researchers = {label: result for label, result in jobs.items() if label.startswith("researcher-")}
    if not researchers or set(researchers) != {f"researcher-{i}" for i in range(len(researchers))}:
        _invalid("research job ordering is missing or ambiguous")
    candidates: list[dict[str, Any]] = []
    for question_index in range(len(researchers)):
        result = researchers[f"researcher-{question_index}"]
        output = result.get("output")
        if not isinstance(output, Mapping) or not isinstance(output.get("claims"), list):
            _invalid("research job omits structured candidates")
        for original in output["claims"]:
            if not isinstance(original, Mapping):
                _invalid("malformed native candidate")
            values = {key: _trim(original.get(key)) for key in (
                "claim", "evidence", "source_title", "source_locator",
            )}
            # Match the pinned script's filter/cap before reconstructing IDs.
            if not all(values.values()) or len(candidates) >= 24:
                continue
            candidates.append({
                "id": f"claim-{len(candidates)}", "question_index": question_index,
                **values, "source_type": original.get("source_type"),
                "confidence": original.get("confidence"),
            })

    verifier_count = min(2, len(candidates))
    verifier_labels = {label for label in jobs if label.startswith("evidence-verifier-")}
    if verifier_labels != {f"evidence-verifier-{i}" for i in range(verifier_count)}:
        _invalid("missing or foreign verifier shard")
    verdicts: dict[str, Any] = {}
    for shard in range(verifier_count):
        output = jobs[f"evidence-verifier-{shard}"].get("output")
        if not isinstance(output, Mapping) or not isinstance(output.get("verdicts"), list):
            _invalid("verifier omits structured verdicts")
        expected = {c["id"] for i, c in enumerate(candidates) if i % verifier_count == shard}
        seen: set[str] = set()
        for verdict in output["verdicts"]:
            if not isinstance(verdict, Mapping):
                _invalid("malformed native verdict")
            claim_id = verdict.get("claim_id")
            if not isinstance(claim_id, str) or claim_id not in expected or claim_id in seen:
                _invalid("duplicate, foreign or conflicting native verdict ID")
            if type(verdict.get("supported")) is not bool or not isinstance(verdict.get("reason"), str):
                _invalid("invalid native verdict judgment")
            seen.add(claim_id)
            verdicts[claim_id] = deepcopy(dict(verdict))
        if seen != expected:
            _invalid("native verdict IDs are incomplete")

    urls = sorted({
        locator for row in [*candidates, *verdicts.values()]
        if _http_url(locator := row.get("source_locator"))
    })
    source_ids = {url: f"native-lead-{i}" for i, url in enumerate(urls)}
    sources = [{
        "source_id": source_ids[url], "parent_source_id": None, "kind": "lead",
        "url": url, "title": url, "publisher": "", "authority": "none",
        "scope": "about_source_content", "observed_at": observed_at,
        "access_state": "proposed",
        "exact_gap": "Native locator is not retained origin bytes or proof of target applicability.",
    } for url in urls]
    claims = [{
        "claim_id": c["id"], "parent_claim_id": None, "text": c["claim"],
        "claim_type": "material", "source_id": source_ids.get(c["source_locator"]),
        "relation": "insufficient", "quote": None, "locator": None,
        "temporal_state": "historical_unknown", "actionable_gap": True,
        "exact_gap": "Requires target applicability, retained-byte citation and Argus provenance validation.",
        "source_says": None, "evidence_supports": None,
        "semantic_rationale": c["evidence"],
        "limitation_scope": "Untrusted native candidate; native verdict alone cannot adopt or reject it.",
    } for c in candidates]
    worker = WorkerOutput.from_mapping({
        "summary": "Pending native workflow candidates and source leads.",
        "sources": sources, "claims": claims, "branch_proposals": [], "gaps": [], "coverage": [],
        "stop_reason": "Offline projection only; no provider receipt, usage total or verified run is constructed.",
    })
    return NativeCandidateProjection(worker, {
        "parent_session_id": parent_session_id, "workflow_id": workflow_id,
        "script_sha256": script_sha256, "state": deepcopy(dict(state)),
        "journal": deepcopy(list(journal)), "candidates": candidates, "verdicts": verdicts,
        "session_documents_sha256": {
            sid: hashlib.sha256(canonical_json(documents)).hexdigest()
            for sid, documents in session_documents.items()
        },
        "binding_scope": "Caller-supplied retained-data correlation only; not native-origin authentication or a ProviderReceipt.",
    })
