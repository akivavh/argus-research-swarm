"""Execution bridge for the sealed U3 live campaign.

The campaign store owns authorization, ordering, idempotency and the terminal
stage receipt.  This module owns only execution and deterministic read-back of
the resulting archives.  All expensive boundaries are injectable so the
complete campaign can be rehearsed without a provider or a network.

Live Grok processes receive :class:`LiveCampaignAttemptAuthorizer` directly;
the process-wide environment is never used as an authorization transport.
This matters for PROFILE and capacity work, which can use multiple threads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from .archive import RunArchive, atomic_write, canonical_json, sha256_bytes
from .builtin_profiles import builtin_qualification_pack, builtin_specialist_candidates
from .catalog import Catalog
from .host_fetch import HostSourceFetcher
from .live_campaign import LiveStageContext
from .profile_evaluation import (
    PROFILE_QUALIFICATION_EXECUTION_CONTRACT,
    adjudicate_qualification,
    build_blind_package,
)
from .profiles import ProfileRegistry, ProfileRegistryError, promotion_receipt_content_sha256
from .provider import (
    EXPECTED_BACKEND_MODEL,
    REQUESTED_MODEL,
    TOOL_CONTRACT_NONE,
    TOOL_CONTRACT_WEB,
    WEB_TOOLS,
    GrokCLIProvider,
    ProviderInvocation,
    build_frozen_corpus_payload,
    verify_grok_provider_preflight_receipt,
)
from .models import is_batch_mode
from .service import ResearchService


_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_TERMINAL = frozenset({"COMPLETED", "BLOCKED", "FAILED", "CANCELLED"})
_SUCCESS = "COMPLETED"
_REQUIRED_RESULT_FIELDS = frozenset(
    {
        "status",
        "provider_invocation_state",
        "resolved_model",
        "observed_backend_model",
        "trace_integrity",
        "tool_receipts",
        "session_ids",
        "run_ids",
        "evidence",
        "criteria",
        "summary",
        "failure_code",
    }
)


class LiveExecutionError(RuntimeError):
    """A stage could not produce an honest, sealed disposition."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class ResearchRunDriver(Protocol):
    def run(
        self,
        context: LiveStageContext,
        request: Mapping[str, Any],
        *,
        idempotency_key: str,
        roster: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


class CapacityDriver(Protocol):
    def run(
        self, context: LiveStageContext, benchmark_pack: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class ProfileQualificationDriver(Protocol):
    def run(self, context: LiveStageContext) -> Mapping[str, Any]: ...


class QualificationArmRunner(Protocol):
    def __call__(
        self,
        context: LiveStageContext,
        *,
        profile: Mapping[str, Any],
        workload: Mapping[str, Any],
        arm: str,
    ) -> Mapping[str, Any]: ...


class OfflineProfileJudge(Protocol):
    def __call__(self, package: Mapping[str, Any]) -> Mapping[str, Any]: ...


class FrozenCorpusAcquirer(Protocol):
    def __call__(
        self, context: LiveStageContext, workload: Mapping[str, Any]
    ) -> Mapping[str, Any]: ...


class FrozenCorpusAnalyzer(Protocol):
    accepts_frozen_corpus_bytes: bool

    def __call__(
        self,
        context: LiveStageContext,
        *,
        profile: Mapping[str, Any],
        workload: Mapping[str, Any],
        arm: str,
        frozen_corpus: Mapping[str, Any],
    ) -> Mapping[str, Any]: ...


def _verify_offline_receipt(
    path: Path, *, expected_judge_id: str, expected_package_sha256: str
) -> dict[str, Any]:
    from .offline_judges import verify_offline_judge_receipt

    return verify_offline_judge_receipt(
        path,
        expected_judge_id=expected_judge_id,
        expected_package_sha256=expected_package_sha256,
    )


def _json_copy(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _is_reparse(path: Path) -> bool:
    info = path.lstat()
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(
        attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def _safe_stage_directory(context: LiveStageContext) -> Path:
    root = context.root.expanduser().resolve()
    directory = context.attempt_token_path.parent.resolve()
    try:
        directory.relative_to(root)
    except ValueError as exc:
        raise LiveExecutionError(
            "LIVE_STAGE_ARCHIVE_ESCAPE", "attempt directory is outside the campaign archive"
        ) from exc
    if not directory.is_dir() or _is_reparse(directory):
        raise LiveExecutionError(
            "LIVE_STAGE_ARCHIVE_UNSAFE", "attempt directory is missing or redirected"
        )
    return directory


def _write_evidence(
    context: LiveStageContext, name: str, value: Mapping[str, Any]
) -> dict[str, Any]:
    """Write one immutable canonical stage projection and return a root-relative ref."""

    if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        raise LiveExecutionError("LIVE_STAGE_EVIDENCE_NAME_INVALID", name)
    directory = _safe_stage_directory(context) / "evidence"
    directory.mkdir(parents=True, exist_ok=True)
    if _is_reparse(directory):
        raise LiveExecutionError(
            "LIVE_STAGE_ARCHIVE_UNSAFE", "stage evidence directory is redirected"
        )
    path = directory / name
    raw = canonical_json(value) + b"\n"
    if path.exists():
        if not path.is_file() or _is_reparse(path) or path.read_bytes() != raw:
            raise LiveExecutionError(
                "LIVE_STAGE_EVIDENCE_CONFLICT", f"immutable evidence differs: {name}"
            )
    else:
        atomic_write(path, raw)
    relative = path.resolve().relative_to(context.root.resolve()).as_posix()
    return {"path": relative, "sha256": sha256_bytes(raw), "size": len(raw)}


def _artifact_reference(context: LiveStageContext, path: Path) -> dict[str, Any]:
    root = context.root.resolve()
    resolved = path.expanduser().resolve(strict=True)
    try:
        relative = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise LiveExecutionError(
            "LIVE_STAGE_EVIDENCE_ESCAPE", "evidence artifact is outside the archive"
        ) from exc
    if not resolved.is_file() or _is_reparse(resolved):
        raise LiveExecutionError(
            "LIVE_STAGE_EVIDENCE_UNSAFE", "evidence artifact is missing or redirected"
        )
    raw = resolved.read_bytes()
    return {"path": relative, "sha256": sha256_bytes(raw), "size": len(raw)}


def _read_json_if_file(path: Path) -> Any | None:
    try:
        if path.is_file() and not _is_reparse(path):
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return None


def _verification_valid(value: Mapping[str, Any]) -> bool:
    return bool(value.get("valid") is True and value.get("sealed") is True)


def _receipt_tools(receipts: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    for receipt in receipts:
        rows = receipt.get("tool_receipts")
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, Mapping):
                    continue
                name = row.get("tool_name") or row.get("tool")
                if name in WEB_TOOLS:
                    counts[str(name)] += 1
        names = receipt.get("tool_names")
        if isinstance(names, list):
            # A trace may expose a name without a per-call projection.  Count
            # it once only when no retained row for that receipt names it.
            row_names = {
                str(row.get("tool_name") or row.get("tool"))
                for row in rows or []
                if isinstance(row, Mapping)
            }
            for name in names:
                if name in WEB_TOOLS and name not in row_names:
                    counts[str(name)] += 1
    return [
        {"tool": name, "call_count": int(counts.get(name, 0))}
        for name in ("WebSearch", "WebFetch")
    ]


def _trace_projection(observations: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    receipts: list[Mapping[str, Any]] = []
    sessions: list[str] = []
    run_ids: list[str] = []
    valid = True
    invoked = False
    ambiguous = False
    for observation in observations:
        run_id = observation.get("run_id")
        if isinstance(run_id, str) and run_id and run_id not in run_ids:
            run_ids.append(run_id)
        verification = observation.get("verification")
        if not isinstance(verification, Mapping) or not _verification_valid(verification):
            valid = False
        result = observation.get("controller_result")
        if not isinstance(result, Mapping):
            valid = False
            continue
        error = result.get("error")
        if isinstance(error, Mapping) and "AMBIGU" in str(error.get("code", "")).upper():
            ambiguous = True
        raw_receipts = result.get("provider_receipts")
        if not isinstance(raw_receipts, list):
            valid = False
            continue
        attempts = result.get("attempts")
        if not isinstance(attempts, list):
            valid = False
            attempts = []
        attempt_sessions = {
            str(row.get("session_id"))
            for row in attempts
            if isinstance(row, Mapping) and isinstance(row.get("session_id"), str)
        }
        observation_receipt_sessions: list[str] = []
        for raw in raw_receipts:
            if not isinstance(raw, Mapping):
                valid = False
                continue
            receipt = dict(raw)
            receipts.append(receipt)
            invoked = True
            session_id = receipt.get("session_id")
            if isinstance(session_id, str) and session_id and session_id not in sessions:
                sessions.append(session_id)
                observation_receipt_sessions.append(session_id)
            elif isinstance(session_id, str) and session_id:
                observation_receipt_sessions.append(session_id)
            tool_names = receipt.get("tool_names")
            receipt_tools = receipt.get("tool_receipts")
            if not isinstance(tool_names, list) or not isinstance(receipt_tools, list):
                valid = False
            else:
                observed_names = {str(name) for name in tool_names}
                observed_names.update(
                    str(row.get("tool_name") or row.get("tool"))
                    for row in receipt_tools
                    if isinstance(row, Mapping)
                )
                if not observed_names <= WEB_TOOLS:
                    valid = False
            if (
                receipt.get("requested_model") != REQUESTED_MODEL
                or receipt.get("resolved_model") != REQUESTED_MODEL
                or receipt.get("observed_backend_model") != EXPECTED_BACKEND_MODEL
                or not _SHA256.fullmatch(str(receipt.get("trace_sha256", "")))
                or receipt.get("exit_code") != 0
            ):
                valid = False
        if (
            len(observation_receipt_sessions) != len(set(observation_receipt_sessions))
            or set(observation_receipt_sessions) != attempt_sessions
        ):
            valid = False
    return {
        "provider_invocation_state": (
            "AMBIGUOUS" if ambiguous else "INVOKED" if invoked else "NOT_INVOKED"
        ),
        "resolved_model": REQUESTED_MODEL if invoked and valid else None,
        "observed_backend_model": EXPECTED_BACKEND_MODEL if invoked and valid else None,
        "trace_integrity": bool(invoked and valid),
        "tool_receipts": _receipt_tools(receipts),
        "session_ids": sessions,
        "run_ids": run_ids,
        "provider_receipts": receipts,
    }


def _run_projection(observation: Mapping[str, Any]) -> dict[str, Any]:
    result = observation.get("controller_result")
    if not isinstance(result, Mapping):
        result = {}
    contract = observation.get("contract")
    return {
        "run_id": observation.get("run_id"),
        "state": observation.get("state"),
        "verification": _json_copy(observation.get("verification", {})),
        "route_mode": result.get("route_mode"),
        "executed_topology": result.get("executed_topology"),
        "branches": _json_copy(result.get("branches", [])),
        "attempts": _json_copy(result.get("attempts", [])),
        "sources": _json_copy(result.get("sources", [])),
        "claims": _json_copy(result.get("claims", [])),
        "evidence": _json_copy(result.get("evidence", [])),
        "ledger_revisions": _json_copy(result.get("ledger_revisions", [])),
        "profile_selections": _json_copy(result.get("profile_selections", [])),
        "attempt_outputs": _json_copy(result.get("attempt_outputs", {})),
        "route_decisions": _json_copy(result.get("route_decisions", [])),
        "provider_receipts": _json_copy(result.get("provider_receipts", [])),
        "contract": _json_copy(contract) if isinstance(contract, Mapping) else None,
        "error": _json_copy(result.get("error")),
    }


def _official_adopted(result: Mapping[str, Any]) -> bool:
    sources = {
        str(row.get("source_id")): row
        for row in result.get("sources", [])
        if isinstance(row, Mapping) and row.get("source_id")
    }
    for evidence in result.get("evidence", []):
        if not isinstance(evidence, Mapping) or evidence.get("disposition") != "adopt":
            continue
        source = sources.get(str(evidence.get("source_id")), {})
        authority = str(source.get("authority_class") or source.get("authority") or "")
        if authority.startswith("primary_") or authority in {
            "official",
            "official_documentation",
            "primary_publisher",
            "primary_repository",
        }:
            citation = evidence.get("citation")
            if isinstance(citation, Mapping) and str(citation.get("quote", "")).strip():
                return True
    return False


def _retained_primary_material(result: Mapping[str, Any]) -> bool:
    """Prove primary bytes were retained without requiring a verbatim quote.

    Literal citation matching is a useful downstream quality check, but it is
    not the transport/topology boundary for the first specialist-panel canary.
    """

    for source in result.get("sources", []):
        if not isinstance(source, Mapping):
            continue
        authority = str(source.get("authority_class") or source.get("authority") or "")
        artifact = source.get("artifact_ref")
        if (
            source.get("access_state") == "retrieved"
            and source.get("origin_bytes_verified") is True
            and (
                authority.startswith("primary_")
                or authority
                in {"official", "official_documentation", "primary_publisher", "primary_repository"}
            )
            and isinstance(artifact, Mapping)
            and isinstance(artifact.get("path"), str)
            and _SHA256.fullmatch(str(artifact.get("sha256", "")))
        ):
            return True
    return False


def _experimental_panel_children(
    result: Mapping[str, Any], stage: Mapping[str, Any] | None = None
) -> list[Mapping[str, Any]]:
    if result.get("route_mode") != "PANEL" or result.get("executed_topology") != "PANEL":
        return []
    children = [
        row
        for row in result.get("branches", [])
        if isinstance(row, Mapping) and row.get("parent_branch_id") is not None
    ]
    capabilities = {str(row.get("capability", "")) for row in children}
    objectives = {" ".join(str(row.get("objective", "")).casefold().split()) for row in children}
    if (
        len(children) < 2
        or len(capabilities) != len(children)
        or len(objectives) != len(children)
        or any(not str(row.get("why_non_substitutable", "")).strip() for row in children)
    ):
        return []
    if stage is not None:
        stage_input = stage.get("input")
        contract = stage_input.get("panel_contract") if isinstance(stage_input, Mapping) else None
        if not isinstance(contract, Mapping):
            return []
        expected_capabilities = {
            str(value) for value in contract.get("required_capabilities", [])
        }
        minimum = contract.get("minimum_non_substitutable_capability_branches")
        maximum = contract.get("maximum_non_substitutable_capability_branches")
        if (
            capabilities != expected_capabilities
            or len(children) != minimum
            or len(children) != maximum
        ):
            return []
    return children


def _experimental_panel_sessions(
    result: Mapping[str, Any], trace: Mapping[str, Any], stage: Mapping[str, Any]
) -> bool:
    children = _experimental_panel_children(result, stage)
    if not children:
        return False
    branch_ids = {str(row.get("branch_id")) for row in children}
    child_sessions: dict[str, set[str]] = {branch_id: set() for branch_id in branch_ids}
    all_sessions: set[str] = set()
    for attempt in result.get("attempts", []):
        if not isinstance(attempt, Mapping):
            continue
        session_id = attempt.get("session_id")
        branch_id = str(attempt.get("branch_id", ""))
        if isinstance(session_id, str) and session_id:
            all_sessions.add(session_id)
            if branch_id in child_sessions:
                child_sessions[branch_id].add(session_id)
    traced = {str(value) for value in trace.get("session_ids", [])}
    stage_input = stage.get("input")
    contract = stage_input.get("panel_contract") if isinstance(stage_input, Mapping) else None
    expected_total = contract.get("maximum_total_provider_sessions") if isinstance(contract, Mapping) else None
    return (
        all(child_sessions.values())
        and len(set().union(*child_sessions.values())) == len(children)
        and len(all_sessions) == expected_total
        and all_sessions == traced
    )


def _experimental_panel_contributions(
    result: Mapping[str, Any], stage: Mapping[str, Any]
) -> bool:
    children = _experimental_panel_children(result, stage)
    if not children:
        return False
    attempts_by_branch: dict[str, list[str]] = {}
    for attempt in result.get("attempts", []):
        if not isinstance(attempt, Mapping):
            continue
        branch_id, attempt_id = attempt.get("branch_id"), attempt.get("attempt_id")
        if isinstance(branch_id, str) and isinstance(attempt_id, str):
            attempts_by_branch.setdefault(branch_id, []).append(attempt_id)
    outputs = result.get("attempt_outputs")
    if not isinstance(outputs, Mapping):
        return False
    contributions: list[set[str]] = []
    for branch in children:
        material: set[str] = set()
        for attempt_id in attempts_by_branch.get(str(branch.get("branch_id")), []):
            output = outputs.get(attempt_id)
            if not isinstance(output, Mapping):
                continue
            for claim in output.get("claims", []):
                if isinstance(claim, Mapping):
                    text = " ".join(str(claim.get("text", "")).casefold().split())
                    if text:
                        material.add("claim:" + text)
            for source in output.get("sources", []):
                if isinstance(source, Mapping):
                    locator = str(source.get("url", "")).strip().casefold()
                    if locator:
                        material.add("source:" + locator)
        if not material:
            return False
        contributions.append(material)
    return all(
        bool(current - set().union(*(other for index, other in enumerate(contributions) if index != current_index)))
        for current_index, current in enumerate(contributions)
    )


def _latest_ledger_only(result: Mapping[str, Any], contract: Mapping[str, Any] | None) -> bool:
    if not isinstance(contract, Mapping):
        return False
    synthesis = contract.get("synthesis")
    if not isinstance(synthesis, Mapping):
        return False
    revisions = [
        row for row in result.get("ledger_revisions", []) if isinstance(row, Mapping)
    ]
    latest: dict[str, str] = {}
    for row in revisions:
        claim_id, event_id = row.get("claim_id"), row.get("event_id")
        if isinstance(claim_id, str) and isinstance(event_id, str):
            latest[claim_id] = event_id
    cited = synthesis.get("ledger_event_ids")
    if not isinstance(cited, list) or not cited:
        return False
    synthesis_claims = synthesis.get("claims")
    if not isinstance(synthesis_claims, list):
        return False
    expected = {
        latest[str(row.get("claim_id"))]
        for row in synthesis_claims
        if isinstance(row, Mapping) and str(row.get("claim_id")) in latest
    }
    return bool(expected) and set(cited) == expected


def _criteria(
    stage: Mapping[str, Any], passes: Mapping[str, bool], evidence_path: str
) -> list[dict[str, Any]]:
    return [
        {
            "criterion_id": item["criterion_id"],
            "passed": bool(passes.get(str(item["criterion_id"]), False)),
            "evidence_paths": [evidence_path] if passes.get(str(item["criterion_id"]), False) else [],
        }
        for item in stage["acceptance_criteria"]
    ]


def _base_result(
    *,
    status: str,
    trace: Mapping[str, Any],
    evidence: Sequence[Mapping[str, Any]],
    criteria: Sequence[Mapping[str, Any]],
    summary: str,
    failure_code: str | None,
) -> dict[str, Any]:
    value = {
        "status": status,
        "provider_invocation_state": trace["provider_invocation_state"],
        "resolved_model": trace["resolved_model"],
        "observed_backend_model": trace["observed_backend_model"],
        "trace_integrity": trace["trace_integrity"],
        "tool_receipts": trace["tool_receipts"],
        "session_ids": trace["session_ids"],
        "run_ids": trace["run_ids"],
        "evidence": list(evidence),
        "criteria": list(criteria),
        "summary": summary,
        "failure_code": failure_code,
    }
    if set(value) != _REQUIRED_RESULT_FIELDS:
        raise AssertionError("live stage result shape drifted")
    return value


_CONTROLLED_FIXTURE_PROFILE: dict[str, Any] | None = None


def _controlled_fixture_profile() -> dict[str, Any]:
    """Deterministic CANDIDATE used only when a sealed stage omits roster."""

    global _CONTROLLED_FIXTURE_PROFILE
    if _CONTROLLED_FIXTURE_PROFILE is not None:
        return _CONTROLLED_FIXTURE_PROFILE
    from .models import (
        specialist_profile_content_sha256,
        validate_specialist_profile_snapshot,
    )

    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": "controlled-live-stage-fixture",
        "version": "1.0.0",
        "content_sha256": "",
        "qualification_state": "CANDIDATE",
        "domain": "controlled live-stage dry-run fixture",
        "capability": "DISCOVERY",
        "mission": "Answer the sealed stage request with retained public evidence or an explicit gap.",
        "verifiable_deliverables": ["A bounded evidence-backed answer or gap."],
        "method_checklist": [
            "Open sources directly.",
            "Separate discovery from verification.",
        ],
        "source_hierarchy": ["Primary publisher page", "Official report or PDF"],
        "limits": ["Public WebSearch/WebFetch only."],
        "contraindications": ["The client asks to invent roster topology."],
        "stop_rules": ["No novel useful next action remains."],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": [],
        "output_schema": {"type": "object"},
        "provenance": {
            "origin": "controlled live-stage fixture",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": None,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {"controlled_fixture": True},
            "known_failures": [],
            "decision_reason": "Fixture-only CANDIDATE for legacy stages without roster pins.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    _CONTROLLED_FIXTURE_PROFILE = validate_specialist_profile_snapshot(value)
    return _CONTROLLED_FIXTURE_PROFILE


def _legacy_stage_fixture_roster(context: LiveStageContext) -> dict[str, Any]:
    """Build a CLIENT_SELECTED roster for sealed stages that predate roster pins."""

    from .roster import build_roster

    snapshot = _controlled_fixture_profile()
    stage_id = str(context.stage.get("stage_id", "stage"))
    return build_roster(
        roster_id=f"controlled-legacy-{stage_id}",
        topology="SINGLE",
        selecting_client={
            "client_kind": "CLI",
            "client_name": "controlled-legacy-stage",
        },
        members=[
            {
                "member_id": "principal",
                "profile_id": snapshot["profile_id"],
                "profile_version": snapshot["version"],
                "profile_content_sha256": snapshot["content_sha256"],
                "qualification_state": snapshot["qualification_state"],
                "mission": snapshot["mission"],
                "focus": f"Execute sealed stage {stage_id}.",
                "starter_queries": [f"controlled {stage_id} query"],
            }
        ],
        selection_reason=(
            "Legacy sealed campaign stage omitted roster; controlled CLIENT_SELECTED "
            "fixture preserves ROSTER_REQUIRED at public start_research."
        ),
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason=(
            "Controlled dry-run/fixture acknowledgement for legacy stages."
        ),
    )


def _resolve_stage_roster(context: LiveStageContext) -> Mapping[str, Any]:
    """Return the stage roster pin, or a controlled fixture for legacy stages."""

    stage_input = context.stage.get("input")
    if not isinstance(stage_input, Mapping):
        raise LiveExecutionError(
            "ROSTER_REQUIRED",
            "live stage input is missing; public starts still require roster.v1",
        )
    roster = stage_input.get("roster")
    if isinstance(roster, Mapping):
        from .roster import validate_roster

        try:
            return validate_roster(roster)
        except Exception as exc:
            raise LiveExecutionError("INVALID_ROSTER", str(exc)) from exc
    return _legacy_stage_fixture_roster(context)


def _ensure_roster_profiles(service: Any, roster: Mapping[str, Any]) -> None:
    """Register fixture/sealed profiles needed before start_research."""

    from .client_catalog import ClientCatalogError

    fixture = _controlled_fixture_profile()
    for member in roster.get("members", []):
        profile_id = str(member["profile_id"])
        version = str(member["profile_version"])
        content_sha256 = str(member["profile_content_sha256"])
        try:
            got = service.client_catalog.get_profile(profile_id, version)
            if str(got["profile"].get("content_sha256")) == content_sha256:
                continue
        except ClientCatalogError:
            pass
        if (
            profile_id == fixture["profile_id"]
            and version == fixture["version"]
            and content_sha256 == fixture["content_sha256"]
        ):
            service.client_catalog.create_profile(fixture)
            continue
        raise LiveExecutionError(
            "ROSTER_PROFILE_UNRESOLVED",
            f"roster member {profile_id}@{version} is not in catalog or fixture bank",
        )


@dataclass
class SynchronousResearchRunDriver:
    """Run a public request through ResearchService and read the sealed result back."""

    provider_builder: Callable[[LiveStageContext], Any]
    client_id: str = "u3-live-campaign"

    def run(
        self,
        context: LiveStageContext,
        request: Mapping[str, Any],
        *,
        idempotency_key: str,
        roster: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        owner_id = str(context.authorization.get("owner_id", ""))
        if not owner_id:
            raise LiveExecutionError("LIVE_OWNER_ID_MISSING", "campaign owner is unavailable")
        if not isinstance(roster, Mapping):
            raise LiveExecutionError(
                "ROSTER_REQUIRED",
                "live research stages require an exact CLIENT_SELECTED roster.v1",
            )
        service = ResearchService(
            root=context.root,
            owner_id=owner_id,
            client_id=self.client_id,
            launcher=lambda _run_id: None,
            provider_factory=lambda: self.provider_builder(context),
        )
        _ensure_roster_profiles(service, roster)
        started = service.start_research(
            request, idempotency_key=idempotency_key, roster=roster
        )
        run_id = str(started["run_id"])
        service.supervise(run_id)
        terminal = service.get_research(run_id)
        state = str(terminal.get("state", "UNKNOWN")).upper()
        if state not in _TERMINAL:
            raise LiveExecutionError(
                "LIVE_RUN_NOT_TERMINAL", f"{run_id} stopped in state {state}"
            )
        verification = service.verify_run(run_id)
        result = terminal.get("result")
        if not isinstance(result, Mapping):
            result_path = context.root / "runs" / run_id / "final" / "controller-result.v1.json"
            result = _read_json_if_file(result_path)
        if not isinstance(result, Mapping):
            raise LiveExecutionError(
                "LIVE_RUN_RESULT_MISSING", f"{run_id} has no controller result"
            )
        contract = _read_json_if_file(
            context.root / "runs" / run_id / "final" / "shared-research-contract.v1.json"
        )
        return {
            "run_id": run_id,
            "state": state,
            "verification": dict(verification),
            "controller_result": dict(result),
            "contract": contract,
        }


@dataclass
class CatalogCapacityDriver:
    """Run the catalog-owned 1→2→4→8 green-prefix benchmark."""

    runner_builder: Callable[[LiveStageContext], Callable[[int, Mapping[str, Any]], Mapping[str, Any]]]

    def run(
        self, context: LiveStageContext, benchmark_pack: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        catalog = Catalog(context.root)
        profile = catalog.benchmark_capacity(
            benchmark_pack, self.runner_builder(context)
        )
        profile_path = context.root / "capacity-profile.v1.json"
        profile_raw = profile_path.read_bytes() if profile_path.is_file() else b""
        try:
            profile_readback = json.loads(profile_raw)
        except (UnicodeError, json.JSONDecodeError):
            profile_readback = None
        profile_artifact = {
            "path": "capacity-profile.v1.json",
            "sha256": sha256_bytes(profile_raw),
            "size": len(profile_raw),
        }
        profile_body = dict(profile)
        claimed_profile_sha = profile_body.pop("profile_sha256", None)
        profile_verified = bool(
            profile_raw
            and profile_readback == profile
            and claimed_profile_sha == sha256_bytes(canonical_json(profile_body))
        )
        levels = []
        provider_receipts: list[dict[str, Any]] = []
        session_ids: list[str] = []
        for row in profile.get("levels", []):
            level = dict(row)
            artifact = level.get("evidence")
            evidence_value = None
            if isinstance(artifact, Mapping) and isinstance(artifact.get("path"), str):
                evidence_value = _read_json_if_file(
                    context.root.joinpath(*PurePosixPath(artifact["path"]).parts)
                )
            runner_result = (
                evidence_value.get("runner_result")
                if isinstance(evidence_value, Mapping)
                else None
            )
            if isinstance(runner_result, Mapping):
                for receipt in runner_result.get("receipts", []):
                    if isinstance(receipt, Mapping):
                        value = dict(receipt)
                        provider_receipts.append(value)
                        session = value.get("session_id")
                        if isinstance(session, str) and session not in session_ids:
                            session_ids.append(session)
            levels.append({"summary": level, "evidence": evidence_value})
        return {
            "capacity_profile": _json_copy(profile),
            "levels": levels,
            "provider_receipts": provider_receipts,
            "session_ids": session_ids,
            "capacity_profile_artifact": profile_artifact,
            "capacity_profile_verified": profile_verified,
        }


def _profile_identity(snapshot: Mapping[str, Any]) -> dict[str, str]:
    return {
        key: str(snapshot[key])
        for key in ("profile_id", "version", "content_sha256", "qualification_state")
    }


def _semantic_sha(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


_BLIND_FORBIDDEN_KEYS = frozenset(
    {
        "arm",
        "arm_id",
        "arm_name",
        "profile_id",
        "profile_ref",
        "profile_method_applied",
        "qualification_state",
        "specialist_method",
        "is_baseline",
        "is_treatment",
    }
)


def _assert_blind_projection(value: Any, *, profile: Mapping[str, Any]) -> None:
    """Reject structural arm/profile identity before a judge package exists."""

    profile_id = str(profile["profile_id"]).casefold()
    content_sha = str(profile["content_sha256"]).casefold()

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            for raw_key, child in node.items():
                key = str(raw_key).casefold()
                if key in _BLIND_FORBIDDEN_KEYS or key.startswith("baseline_") or key.startswith(
                    "treatment_"
                ):
                    raise LiveExecutionError(
                        "PROFILE_BLINDING_LEAK",
                        f"sealed projection exposes forbidden field {raw_key!r}",
                    )
                visit(child)
            return
        if isinstance(node, list):
            for child in node:
                visit(child)
            return
        if isinstance(node, str):
            normalized = node.casefold().strip()
            # The words baseline/treatment may legitimately occur in scientific
            # prose.  Exact arm labels and the immutable profile identity may not.
            if normalized in {"baseline", "treatment", "baseline_arm", "treatment_arm"}:
                raise LiveExecutionError(
                    "PROFILE_BLINDING_LEAK", "sealed projection exposes an arm label"
                )
            if profile_id in normalized or normalized == content_sha:
                raise LiveExecutionError(
                    "PROFILE_BLINDING_LEAK", "sealed projection exposes profile identity"
                )

    visit(value)


def _validate_frozen_corpus(
    context: LiveStageContext,
    workload_id: str,
    value: Mapping[str, Any],
) -> dict[str, Any]:
    required = {
        "schema_version",
        "workload_id",
        "acquisition_run_id",
        "artifacts",
        "corpus_sha256",
    }
    if not isinstance(value, Mapping) or set(value) != required:
        raise LiveExecutionError(
            "PROFILE_FROZEN_CORPUS_INVALID", "frozen corpus has an unsupported shape"
        )
    corpus = deepcopy(dict(value))
    if (
        corpus["schema_version"] != "profile-frozen-corpus.v1"
        or corpus["workload_id"] != workload_id
        or not isinstance(corpus["acquisition_run_id"], str)
        or not corpus["acquisition_run_id"]
        or not isinstance(corpus["artifacts"], list)
        or not corpus["artifacts"]
    ):
        raise LiveExecutionError(
            "PROFILE_FROZEN_CORPUS_INVALID", "frozen corpus identity or artifacts are invalid"
        )
    root = context.root.resolve()
    normalized_refs: list[dict[str, Any]] = []
    for raw in corpus["artifacts"]:
        if not isinstance(raw, Mapping) or set(raw) != {"path", "sha256", "size"}:
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_INVALID", "corpus artifact reference is invalid"
            )
        pure = PurePosixPath(str(raw["path"]))
        if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_INVALID", "corpus artifact path is unsafe"
            )
        path = root.joinpath(*pure.parts).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_INVALID", "corpus artifact escapes the archive"
            ) from exc
        if not path.is_file() or _is_reparse(path):
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_INVALID", "corpus artifact is missing or redirected"
            )
        content = path.read_bytes()
        ref = {"path": pure.as_posix(), "sha256": sha256_bytes(content), "size": len(content)}
        if ref != dict(raw):
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_DRIFT", "corpus artifact bytes differ from the manifest"
            )
        normalized_refs.append(ref)
    body = {
        "schema_version": corpus["schema_version"],
        "workload_id": workload_id,
        "acquisition_run_id": corpus["acquisition_run_id"],
        "artifacts": normalized_refs,
    }
    expected = sha256_bytes(canonical_json(body))
    if corpus["corpus_sha256"] != expected:
        raise LiveExecutionError(
            "PROFILE_FROZEN_CORPUS_HASH_MISMATCH", "corpus manifest hash is invalid"
        )
    return {**body, "corpus_sha256": expected}


@dataclass
class QualificationResearchArmRunner:
    """Pair arms over one immutable byte corpus per workload.

    The current public ResearchService accepts URL seeds and owner follow-ups,
    but it cannot yet inject retained snapshot bytes as the authoritative input
    corpus.  Consequently the production factory does not instantiate this
    runner until an analyzer explicitly advertises
    ``accepts_frozen_corpus_bytes``.  Re-fetching the same URLs is rejected as
    non-equivalent rather than mislabeled as a paired experiment.
    """

    corpus_acquirer: FrozenCorpusAcquirer
    analyzer: FrozenCorpusAnalyzer

    def __post_init__(self) -> None:
        if getattr(self.analyzer, "accepts_frozen_corpus_bytes", False) is not True:
            raise LiveExecutionError(
                "PROFILE_FROZEN_CORPUS_ANALYZER_REQUIRED",
                "the analyzer must consume retained corpus bytes, not re-fetch seed URLs",
            )
        self._corpora: dict[str, dict[str, Any]] = {}

    @property
    def frozen_corpora(self) -> list[dict[str, Any]]:
        return [deepcopy(value) for _, value in sorted(self._corpora.items())]

    @property
    def evidence_artifacts(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for owner in (self.corpus_acquirer, self.analyzer):
            value = getattr(owner, "evidence_artifacts", [])
            if isinstance(value, list):
                rows.extend(deepcopy(value))
        return _dedupe_artifact_refs(rows)

    def __call__(
        self,
        context: LiveStageContext,
        *,
        profile: Mapping[str, Any],
        workload: Mapping[str, Any],
        arm: str,
    ) -> Mapping[str, Any]:
        if arm not in {"BASELINE", "TREATMENT"}:
            raise LiveExecutionError("PROFILE_ARM_INVALID", str(arm))
        workload_id = str(workload["workload_id"])
        corpus = self._corpora.get(workload_id)
        if corpus is None:
            acquired = self.corpus_acquirer(context, deepcopy(workload))
            corpus = _validate_frozen_corpus(context, workload_id, acquired)
            self._corpora[workload_id] = corpus
        else:
            # Re-read every retained byte before the second arm.
            corpus = _validate_frozen_corpus(context, workload_id, corpus)
        raw = self.analyzer(
            context,
            profile=deepcopy(profile),
            workload=deepcopy(workload),
            arm=arm,
            frozen_corpus=deepcopy(corpus),
        )
        if not isinstance(raw, Mapping) or set(raw) != {"arm_run", "provider_receipts"}:
            raise LiveExecutionError(
                "PROFILE_ARM_RESULT_INVALID", "frozen-corpus analyzer result is invalid"
            )
        result = deepcopy(dict(raw))
        arm_run = result["arm_run"]
        if not isinstance(arm_run, Mapping) or (
            arm_run.get("workload_id") != workload_id
            or arm_run.get("arm") != arm
            or arm_run.get("corpus_sha256") != corpus["corpus_sha256"]
        ):
            raise LiveExecutionError(
                "PROFILE_ARM_CORPUS_BINDING_INVALID",
                "arm result is not bound to the exact frozen corpus",
            )
        projection = arm_run.get("sealed_projection")
        _assert_blind_projection(projection, profile=profile)
        if _semantic_sha(projection) != arm_run.get("sealed_projection_sha256"):
            raise LiveExecutionError(
                "PROFILE_ARM_PROJECTION_HASH_MISMATCH", "arm projection hash is invalid"
            )
        return result


_PROFILE_WORKLOAD_TOPICS = {
    "four-day-week-design": "four-day-workweek",
    "four-day-week-effects": "four-day-workweek",
    "creatine-general-cognition-design": "creatine-general-cognition",
    "creatine-general-cognition-effects": "creatine-general-cognition",
    "static-analysis-defects-design": "static-analysis-defects",
    "static-analysis-defect-effects": "static-analysis-defects",
}
_PROFILE_ANALYSIS_TOOL_CONTRACT = {
    "version": "profile-frozen-analysis-tools.v1",
    "allowed_tools": [],
    "reasoning_effort": "provider_default",
    "subagents": False,
    "input": "immutable-retained-utf8-corpus",
}


def _dedupe_artifact_refs(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for raw in rows:
        if not isinstance(raw, Mapping) or set(raw) != {"path", "sha256", "size"}:
            raise LiveExecutionError(
                "LIVE_STAGE_EVIDENCE_INVALID", "driver evidence reference is invalid"
            )
        row = deepcopy(dict(raw))
        path = str(row["path"])
        previous = seen.get(path)
        if previous is not None:
            if previous != row:
                raise LiveExecutionError(
                    "LIVE_STAGE_EVIDENCE_CONFLICT", f"conflicting artifact reference: {path}"
                )
            continue
        seen[path] = row
        output.append(row)
    return output


def _sealed_run_references(
    context: LiveStageContext, archive: RunArchive
) -> list[dict[str, Any]]:
    verification = archive.verify()
    if not verification.valid or not verification.sealed:
        raise LiveExecutionError(
            "PROFILE_RUN_SEAL_INVALID", "; ".join(verification.errors)
        )
    seal = _read_json_if_file(archive.seal_path)
    if not isinstance(seal, Mapping) or not isinstance(seal.get("files"), list):
        raise LiveExecutionError(
            "PROFILE_RUN_SEAL_INVALID", "sealed run manifest is unreadable"
        )
    # A campaign stage must retain the original seal plus the small provider
    # receipts needed for independent grant/trace accounting.  The seal
    # already commits to the complete run inventory, so publishing every raw
    # provider artifact (notably large trace archives) as a stage reference is
    # redundant and can exceed the administrative evidence envelope.
    paths = [archive.seal_path]
    for raw in seal["files"]:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("path"), str):
            raise LiveExecutionError(
                "PROFILE_RUN_SEAL_INVALID", "sealed run inventory is malformed"
            )
        relative = PurePosixPath(raw["path"])
        if (
            relative.parts
            and relative.parts[0] == "provider"
            and relative.name in {"receipt.json", "receipt.v1.json"}
        ):
            paths.append(archive.path.joinpath(*relative.parts))
    return _dedupe_artifact_refs([_artifact_reference(context, path) for path in paths])


def _research_run_seal_reference(
    context: LiveStageContext, observation: Mapping[str, Any]
) -> dict[str, Any]:
    """Bind a live-stage observation to its exact, currently valid run seal."""

    run_id = observation.get("run_id")
    observed = observation.get("verification")
    if (
        not isinstance(run_id, str)
        or not run_id
        or not isinstance(observed, Mapping)
        or observed.get("valid") is not True
        or observed.get("sealed") is not True
        or not _SHA256.fullmatch(str(observed.get("seal_sha256", "")))
    ):
        raise LiveExecutionError(
            "LIVE_RUN_SEAL_INVALID",
            "research observation has no exact valid seal verification",
        )
    try:
        archive = RunArchive(context.root, run_id)
        current = archive.verify()
    except Exception as exc:
        raise LiveExecutionError(
            "LIVE_RUN_SEAL_INVALID", f"cannot verify research run {run_id}: {exc}"
        ) from exc
    if (
        not current.valid
        or not current.sealed
        or current.seal_sha256 != observed.get("seal_sha256")
    ):
        raise LiveExecutionError(
            "LIVE_RUN_SEAL_INVALID",
            f"research run {run_id} differs from its observed terminal seal",
        )
    return _artifact_reference(context, archive.seal_path)


@dataclass
class ResearchFrozenCorpusAcquirer:
    """Acquire each topical PROFILE corpus once through the normal WEB controller.

    The two specialist packs use different analytic workload IDs for the same
    three topics.  This adapter resolves those IDs to the three pre-sealed
    campaign requests, then reuses the exact retained canonical bytes for both
    candidates and both arms.
    """

    research: ResearchRunDriver

    def __post_init__(self) -> None:
        self._topics: dict[str, dict[str, Any]] = {}
        self._manifests: dict[str, dict[str, Any]] = {}
        self._evidence: list[dict[str, Any]] = []

    @property
    def provider_receipts(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for value in self._topics.values():
            rows.extend(deepcopy(value["provider_receipts"]))
        return rows

    @property
    def acquisition_run_ids(self) -> list[str]:
        return [str(value["run_id"]) for value in self._topics.values()]

    @property
    def frozen_corpora(self) -> list[dict[str, Any]]:
        return [deepcopy(value) for _, value in sorted(self._manifests.items())]

    @property
    def evidence_artifacts(self) -> list[dict[str, Any]]:
        return _dedupe_artifact_refs(self._evidence)

    @staticmethod
    def _campaign_workload(
        context: LiveStageContext, topic_id: str
    ) -> Mapping[str, Any]:
        workloads = context.stage.get("input", {}).get("qualification_workloads", [])
        matches = [
            row
            for row in workloads
            if isinstance(row, Mapping) and row.get("workload_id") == topic_id
        ]
        if len(matches) != 1 or not isinstance(matches[0].get("request"), Mapping):
            raise LiveExecutionError(
                "PROFILE_ACQUISITION_WORKLOAD_MISSING",
                f"campaign has no unique acquisition request for {topic_id}",
            )
        return matches[0]

    def __call__(
        self, context: LiveStageContext, workload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        workload_id = str(workload.get("workload_id", ""))
        topic_id = _PROFILE_WORKLOAD_TOPICS.get(workload_id)
        if topic_id is None:
            raise LiveExecutionError(
                "PROFILE_ACQUISITION_WORKLOAD_UNKNOWN", workload_id
            )
        topic = self._topics.get(topic_id)
        if topic is None:
            campaign_workload = self._campaign_workload(context, topic_id)
            observation = self.research.run(
                context,
                deepcopy(campaign_workload["request"]),
                idempotency_key=(
                    f"{context.attempt_token['attempt_id']}:PROFILE:acquire:{topic_id}"
                ),
                roster=_resolve_stage_roster(context),
            )
            if str(observation.get("state", "")).upper() != _SUCCESS:
                raise LiveExecutionError(
                    "PROFILE_ACQUISITION_NOT_COMPLETED",
                    f"frozen-corpus acquisition {topic_id} was not completed",
                )
            trace = _trace_projection([observation])
            if not trace["trace_integrity"] or not _required_tools_observed(
                trace, context.stage
            ):
                raise LiveExecutionError(
                    "PROFILE_ACQUISITION_TRACE_INVALID",
                    f"acquisition {topic_id} lacks an exact WEB trace",
                )
            receipts = trace["provider_receipts"]
            if not receipts or any(
                row.get("tool_contract", TOOL_CONTRACT_WEB) != TOOL_CONTRACT_WEB
                or row.get("frozen_corpus_sha256") is not None
                or row.get("frozen_corpus_payload_sha256") is not None
                for row in receipts
            ):
                raise LiveExecutionError(
                    "PROFILE_ACQUISITION_CONTRACT_INVALID",
                    "corpus acquisition must use only the WEB contract",
                )
            result = observation.get("controller_result")
            retained = result.get("retained_artifacts") if isinstance(result, Mapping) else None
            run_id = str(observation.get("run_id", ""))
            if not run_id or not isinstance(retained, list) or not retained:
                raise LiveExecutionError(
                    "PROFILE_ACQUISITION_CORPUS_EMPTY",
                    f"acquisition {topic_id} retained no canonical source bytes",
                )
            references: list[dict[str, Any]] = []
            for raw in retained:
                if not isinstance(raw, Mapping):
                    raise LiveExecutionError(
                        "PROFILE_ACQUISITION_ARTIFACT_INVALID",
                        "retained artifact projection is malformed",
                    )
                relative = raw.get("canonical_path")
                digest = raw.get("canonical_sha256")
                size = raw.get("canonical_byte_count")
                if (
                    not isinstance(relative, str)
                    or not isinstance(digest, str)
                    or not isinstance(size, int)
                    or size < 1
                ):
                    raise LiveExecutionError(
                        "PROFILE_ACQUISITION_ARTIFACT_INVALID",
                        "canonical corpus locator/hash/size is incomplete",
                    )
                path = context.root / "runs" / run_id
                path = path.joinpath(*PurePosixPath(relative).parts)
                ref = _artifact_reference(context, path)
                if ref["sha256"] != digest or ref["size"] != size:
                    raise LiveExecutionError(
                        "PROFILE_ACQUISITION_ARTIFACT_DRIFT",
                        "retained canonical bytes differ from the controller receipt",
                    )
                references.append(ref)
            references = _dedupe_artifact_refs(references)
            archive = RunArchive(context.root, run_id)
            archive_evidence = _sealed_run_references(context, archive)
            self._evidence.extend(archive_evidence)
            topic = {
                "run_id": run_id,
                "artifacts": references,
                "provider_receipts": deepcopy(receipts),
            }
            self._topics[topic_id] = topic
        body = {
            "schema_version": "profile-frozen-corpus.v1",
            "workload_id": workload_id,
            "acquisition_run_id": topic["run_id"],
            "artifacts": deepcopy(topic["artifacts"]),
        }
        manifest = {**body, "corpus_sha256": _semantic_sha(body)}
        manifest = _validate_frozen_corpus(context, workload_id, manifest)
        self._manifests[workload_id] = manifest
        return deepcopy(manifest)


@dataclass
class ProviderFrozenCorpusAnalyzer:
    """Execute one blind arm through Grok with tools disabled and inline bytes."""

    provider_builder: Callable[[LiveStageContext], Any]
    accepts_frozen_corpus_bytes = True

    def __post_init__(self) -> None:
        self._providers: dict[str, Any] = {}
        self._evidence: list[dict[str, Any]] = []

    @property
    def evidence_artifacts(self) -> list[dict[str, Any]]:
        return _dedupe_artifact_refs(self._evidence)

    def _provider(self, context: LiveStageContext) -> Any:
        key = str(context.attempt_token["attempt_id"])
        if key not in self._providers:
            self._providers[key] = self.provider_builder(context)
        return self._providers[key]

    @staticmethod
    def _method(profile: Mapping[str, Any]) -> dict[str, Any]:
        names = (
            "domain",
            "capability",
            "mission",
            "verifiable_deliverables",
            "method_checklist",
            "source_hierarchy",
            "limits",
            "contraindications",
            "stop_rules",
        )
        return {name: deepcopy(profile[name]) for name in names}

    def __call__(
        self,
        context: LiveStageContext,
        *,
        profile: Mapping[str, Any],
        workload: Mapping[str, Any],
        arm: str,
        frozen_corpus: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        manifest = _validate_frozen_corpus(
            context, str(workload["workload_id"]), frozen_corpus
        )
        contents: dict[str, bytes] = {}
        root = context.root.resolve()
        for reference in manifest["artifacts"]:
            path = root.joinpath(*PurePosixPath(reference["path"]).parts)
            contents[str(reference["path"])] = path.read_bytes()
        payload = build_frozen_corpus_payload(manifest, contents)
        identity = hashlib.sha256(
            (
                f"{context.attempt_token['attempt_id']}:{profile['content_sha256']}:"
                f"{workload['workload_id']}:{arm}"
            ).encode("utf-8")
        ).hexdigest()
        run_id = f"profile-arm-{identity[:24]}"
        attempt_id = f"profile-arm-{identity[24:56]}"
        session_id = str(uuid.uuid4())
        request = {
            "schema_version": "research-request.v1",
            "question": str(workload["question"]),
            "deliverable": str(workload["deliverable"]),
            "constraints": [
                str(workload["objective"]),
                "Analyze only the immutable retained corpus supplied by the host.",
                "Do not use outside knowledge as evidence.",
                "Apply this exact qualification evidence kernel to every material claim: "
                + canonical_json(_EVIDENCE_KERNEL).decode("utf-8"),
                "The evidence kernel SHA-256 is " + _semantic_sha(_EVIDENCE_KERNEL) + ".",
                "For every material claim, locator.artifact_path must name the exact frozen "
                "corpus path containing the verbatim quote.",
            ],
            "mode": "SINGLE",
            "visibility": "shared",
        }
        archive = RunArchive(context.root, run_id).create(
            request,
            {
                "owner_id": str(context.authorization.get("owner_id", "u3-live-campaign")),
                "client_id": "profile-frozen-analysis",
                "visibility_at_creation": "shared",
            },
        )
        invocation = ProviderInvocation(
            run_id=run_id,
            attempt_id=attempt_id,
            session_id=session_id,
            branch={
                "branch_id": "frozen-analysis",
                "parent_branch_id": None,
                "capability": str(workload["capability"]),
                "objective": str(workload["objective"]),
                "source_ids": [],
            },
            request=request,
            specialist_method=(self._method(profile) if arm == "TREATMENT" else None),
            specialist_method_sha256=(
                str(profile["content_sha256"]) if arm == "TREATMENT" else None
            ),
            tool_contract=TOOL_CONTRACT_NONE,
            frozen_corpus=payload,
            trace_dir=archive.path / "provider" / "attempt",
        )
        provider_result = self._provider(context).invoke(invocation)
        output = provider_result.output.to_dict()
        if output.get("branch_proposals"):
            raise LiveExecutionError(
                "PROFILE_ANALYSIS_BRANCH_PROPOSAL_FORBIDDEN",
                "a frozen-corpus arm cannot request a different corpus",
            )
        projection = {
            "evidence_kernel": deepcopy(_EVIDENCE_KERNEL),
            "evidence_kernel_sha256": _semantic_sha(_EVIDENCE_KERNEL),
            "summary": output["summary"],
            "sources": output["sources"],
            "claims": output["claims"],
            "gaps": output["gaps"],
            "coverage": output["coverage"],
            "stop_reason": output["stop_reason"],
        }
        _assert_blind_projection(projection, profile=profile)
        receipt = provider_result.receipt.to_dict()
        if (
            receipt.get("requested_model") != REQUESTED_MODEL
            or receipt.get("resolved_model") != REQUESTED_MODEL
            or receipt.get("observed_backend_model") != EXPECTED_BACKEND_MODEL
            or receipt.get("session_id") != session_id
            or receipt.get("attempt_id") != attempt_id
            or receipt.get("exit_code") != 0
            or receipt.get("provider_call_count") != 1
            or receipt.get("tool_contract") != TOOL_CONTRACT_NONE
            or receipt.get("tool_names") != []
            or receipt.get("tool_receipts") != []
            or receipt.get("frozen_corpus_sha256") != manifest["corpus_sha256"]
            or receipt.get("frozen_corpus_payload_sha256") != payload["payload_sha256"]
            or not _SHA256.fullmatch(str(receipt.get("trace_sha256", "")))
            or provider_result.artifacts
        ):
            raise LiveExecutionError(
                "PROFILE_ANALYSIS_TRACE_INVALID",
                "NONE arm receipt does not prove one exact no-tools frozen-corpus call",
            )
        archive.write_once(
            "artifacts/frozen-corpus-manifest.v1.json", canonical_json(manifest)
        )
        archive.write_once(
            "artifacts/frozen-corpus-payload.v1.json", canonical_json(payload)
        )
        archive.write_once("final/neutral-projection.v1.json", canonical_json(projection))
        archive.write_once("provider/receipt.v1.json", canonical_json(receipt))
        archive.append_event(
            "PROFILE_ARM_COMPLETED",
            {
                "session_id": session_id,
                "corpus_sha256": manifest["corpus_sha256"],
                "projection_sha256": _semantic_sha(projection),
            },
        )
        verification = archive.seal()
        if not verification.valid:
            raise LiveExecutionError(
                "PROFILE_ARM_SEAL_FAILED", "; ".join(verification.errors)
            )
        self._evidence.extend(_sealed_run_references(context, archive))
        return {
            "arm_run": {
                "workload_id": str(workload["workload_id"]),
                "arm": arm,
                "run_id": run_id,
                "session_id": session_id,
                "model": REQUESTED_MODEL,
                "backend_model": EXPECTED_BACKEND_MODEL,
                "tool_contract_sha256": _semantic_sha(
                    _PROFILE_ANALYSIS_TOOL_CONTRACT
                ),
                "corpus_sha256": manifest["corpus_sha256"],
                "sealed_projection": projection,
                "sealed_projection_sha256": _semantic_sha(projection),
            },
            "provider_receipts": [receipt],
        }


_EVIDENCE_KERNEL = {
    "schema_version": "profile-qualification-evidence-kernel.v1",
    "rules": [
        "Every adopted critical claim must bind to retained matching source bytes.",
        "Social/community content is discovery evidence, not authority for world claims.",
        "Baseline and treatment use the same model, tools and frozen corpus.",
        "A profile is promoted only after two independent blind offline judges agree.",
    ],
}
_TOOL_CONTRACT = PROFILE_QUALIFICATION_EXECUTION_CONTRACT


def _host_profile_hard_gates(
    context: LiveStageContext,
    *,
    profile: Mapping[str, Any],
    pack: Mapping[str, Any],
    arm_runs: Sequence[Mapping[str, Any]],
    provider_receipts: Sequence[Mapping[str, Any]],
    frozen_corpora: Sequence[Mapping[str, Any]],
) -> dict[str, bool]:
    """Prove gates the blind judges cannot observe from sealed local evidence."""

    workload_ids = {str(row["workload_id"]) for row in pack["workloads"]}
    manifests = {
        str(row.get("workload_id")): row
        for row in frozen_corpora
        if isinstance(row, Mapping) and row.get("workload_id") in workload_ids
    }
    receipt_by_session = {
        str(row.get("session_id")): row
        for row in provider_receipts
        if isinstance(row, Mapping) and isinstance(row.get("session_id"), str)
    }
    web_receipts = [
        row
        for row in provider_receipts
        if isinstance(row, Mapping) and row.get("tool_contract") == TOOL_CONTRACT_WEB
    ]
    trace_model_binding = (
        len(arm_runs) == 6
        and len(manifests) == 3
        and len(web_receipts) == 3
        and all(
            row.get("requested_model") == REQUESTED_MODEL
            and row.get("resolved_model") == REQUESTED_MODEL
            and row.get("observed_backend_model") == EXPECTED_BACKEND_MODEL
            and row.get("exit_code") == 0
            and set(row.get("tool_names", [])) == {"WebSearch", "WebFetch"}
            and row.get("frozen_corpus_sha256") is None
            for row in web_receipts
        )
        and all(
            isinstance(run, Mapping)
            and isinstance(
                receipt := receipt_by_session.get(str(run.get("session_id"))), Mapping
            )
            and run.get("model") == REQUESTED_MODEL
            and run.get("backend_model") == EXPECTED_BACKEND_MODEL
            and run.get("tool_contract_sha256")
            == _semantic_sha(_PROFILE_ANALYSIS_TOOL_CONTRACT)
            and receipt.get("requested_model") == REQUESTED_MODEL
            and receipt.get("resolved_model") == REQUESTED_MODEL
            and receipt.get("observed_backend_model") == EXPECTED_BACKEND_MODEL
            and receipt.get("tool_contract") == TOOL_CONTRACT_NONE
            and receipt.get("tool_names") == []
            and receipt.get("tool_receipts") == []
            and receipt.get("frozen_corpus_sha256") == run.get("corpus_sha256")
            and _SHA256.fullmatch(
                str(receipt.get("frozen_corpus_payload_sha256", ""))
            )
            is not None
            for run in arm_runs
        )
    )
    paired_scope = True
    citation_fidelity = True
    critical_claim_support = True
    social_authority = True
    seen_material_claim = False
    pairs: dict[str, list[str]] = {}
    root = context.root.resolve()
    for run in arm_runs:
        workload_id = str(run.get("workload_id", ""))
        manifest = manifests.get(workload_id)
        projection = run.get("sealed_projection")
        if not isinstance(manifest, Mapping) or not isinstance(projection, Mapping):
            paired_scope = citation_fidelity = critical_claim_support = False
            continue
        pairs.setdefault(workload_id, []).append(str(run.get("corpus_sha256", "")))
        if (
            projection.get("evidence_kernel") != _EVIDENCE_KERNEL
            or projection.get("evidence_kernel_sha256") != _semantic_sha(_EVIDENCE_KERNEL)
            or run.get("corpus_sha256") != manifest.get("corpus_sha256")
        ):
            paired_scope = False
        documents: dict[str, str] = {}
        for reference in manifest.get("artifacts", []):
            if not isinstance(reference, Mapping) or not isinstance(reference.get("path"), str):
                paired_scope = citation_fidelity = False
                continue
            path = root.joinpath(*PurePosixPath(str(reference["path"])).parts)
            try:
                raw = path.read_bytes()
                text = raw.decode("utf-8")
            except (OSError, UnicodeError):
                paired_scope = citation_fidelity = False
                continue
            if (
                sha256_bytes(raw) != reference.get("sha256")
                or len(raw) != reference.get("size")
            ):
                paired_scope = citation_fidelity = False
                continue
            documents[str(reference["path"])] = text
        sources = {
            str(row.get("source_id")): row
            for row in projection.get("sources", [])
            if isinstance(row, Mapping) and row.get("source_id")
        }
        material_claims = [
            row
            for row in projection.get("claims", [])
            if isinstance(row, Mapping) and row.get("claim_type") == "material"
        ]
        if not material_claims:
            citation_fidelity = critical_claim_support = False
        for claim in material_claims:
            seen_material_claim = True
            source = sources.get(str(claim.get("source_id")))
            quote = claim.get("quote")
            locator = claim.get("locator")
            artifact_path = (
                locator.get("artifact_path") if isinstance(locator, Mapping) else None
            )
            quoted_document = documents.get(str(artifact_path))
            if (
                not isinstance(source, Mapping)
                or not isinstance(quote, str)
                or not quote.strip()
                or not isinstance(artifact_path, str)
                or quoted_document is None
                or quote not in quoted_document
            ):
                citation_fidelity = False
            if (
                claim.get("evidence_supports") is not True
                or claim.get("relation") not in {"supports", "contradicts", "partial"}
                or not isinstance(claim.get("semantic_rationale"), str)
                or not str(claim.get("semantic_rationale")).strip()
            ):
                critical_claim_support = False
            if source and source.get("authority") == "social_self_report":
                social_authority = False
    if not seen_material_claim:
        citation_fidelity = critical_claim_support = False
    if set(pairs) != workload_ids or any(
        len(values) != 2 or len(set(values)) != 1 for values in pairs.values()
    ):
        paired_scope = False
    provenance = profile.get("provenance")
    provenance_license = bool(
        isinstance(provenance, Mapping)
        and provenance.get("origin") == "clean-room Research Swarm specialist method"
        and isinstance(provenance.get("license"), str)
        and str(provenance.get("license")).strip()
        and all(
            provenance.get(name) is None
            for name in ("upstream_commit", "upstream_path", "upstream_sha256")
        )
    )
    return {
        "citation_fidelity": citation_fidelity,
        "critical_claim_support": critical_claim_support,
        "social_authority": social_authority,
        "scope_control": paired_scope,
        "provenance_license": provenance_license,
        "trace_model_binding": trace_model_binding,
    }


@dataclass
class PairedProfileQualificationDriver:
    """Execute, blind, adjudicate and seal both built-in candidate methods.

    The two judge callables are mandatory and receive only the blinded package.
    They must perform no web/tool use; :func:`adjudicate_qualification` verifies
    that claim.  This class intentionally has no implicit LLM fallback.
    """

    arm_runner: QualificationArmRunner
    judges: tuple[OfflineProfileJudge, OfflineProfileJudge]
    receipt_verifier: Callable[..., Mapping[str, Any]] = _verify_offline_receipt
    host_gate_evaluator: Callable[..., Mapping[str, bool]] = _host_profile_hard_gates

    def __post_init__(self) -> None:
        if len(self.judges) != 2 or self.judges[0] is self.judges[1]:
            raise LiveExecutionError(
                "PROFILE_TWO_JUDGES_REQUIRED",
                "two independently configured offline judges are required",
            )

    @staticmethod
    def _mapping(context: LiveStageContext, profile_id: str) -> dict[str, str]:
        digest = hashlib.sha256(
            f"{context.campaign['campaign_sha256']}:{profile_id}".encode("utf-8")
        ).digest()
        return (
            {"BASELINE": "X", "TREATMENT": "Y"}
            if digest[0] % 2 == 0
            else {"BASELINE": "Y", "TREATMENT": "X"}
        )

    @staticmethod
    def _qualified_target(
        source: Mapping[str, Any],
        *,
        run_id: str,
        pack: Mapping[str, Any],
        decision: Mapping[str, Any],
    ) -> dict[str, Any]:
        from .models import specialist_profile_content_sha256

        target = deepcopy(dict(source))
        target["version"] = "1.0.0"
        target["qualification_state"] = "QUALIFIED"
        binding = {
            "kernel_sha256": _semantic_sha(_EVIDENCE_KERNEL),
            "requested_model": REQUESTED_MODEL,
            "resolved_model": REQUESTED_MODEL,
            "observed_backend_model": EXPECTED_BACKEND_MODEL,
            "tool_contract_version": "profile-qualification-execution.v1",
            "tool_contract_sha256": _semantic_sha(_TOOL_CONTRACT),
            "output_schema_sha256": _semantic_sha(source["output_schema"]),
            "benchmark_pack": {
                "pack_id": pack["pack_id"],
                "version": pack["version"],
                "content_sha256": _semantic_sha(pack),
            },
            "scope": {"domain": source["domain"]},
        }
        reason = str(decision["reason"]).strip()
        target["qualification"] = {
            "workload_ids": [row["workload_id"] for row in pack["workloads"]],
            "run_ids": [run_id],
            "metrics": {
                "treatment_wins": int(decision["treatment_wins"]),
                "baseline_wins": int(decision["baseline_wins"]),
                "ties": int(decision["ties"]),
            },
            "known_failures": [],
            "decision_reason": reason,
            "qualification_binding": binding,
            "head_to_head_refs": [],
        }
        target["content_sha256"] = ""
        target["content_sha256"] = specialist_profile_content_sha256(target)
        return target

    @staticmethod
    def _seal_promotion(
        *,
        registry: ProfileRegistry,
        source: Mapping[str, Any],
        target: Mapping[str, Any],
        pack: Mapping[str, Any],
        package: Mapping[str, Any],
        mapping: Mapping[str, str],
        judge_results: Sequence[Mapping[str, Any]],
        judge_receipts: Sequence[Mapping[str, Any]],
        arm_runs: Sequence[Mapping[str, Any]],
        decision: Mapping[str, Any],
        run_id: str,
    ) -> dict[str, Any]:
        archive = RunArchive(registry.archive_root, run_id).create(
            {
                "question": f"Qualify {source['profile_id']}",
                "deliverable": "Sealed blind paired qualification decision.",
                "visibility": "shared",
            },
            {
                "owner_id": "u3-live-campaign",
                "client_id": "profile-qualification",
                "visibility_at_creation": "shared",
            },
        )
        kernel_ref = archive.write_once(
            "artifacts/evidence-kernel.v1.json", canonical_json(_EVIDENCE_KERNEL)
        )
        tools_ref = archive.write_once(
            "artifacts/tool-contract.v1.json", canonical_json(_TOOL_CONTRACT)
        )
        pack_ref = archive.write_once(
            "artifacts/benchmark-pack.v1.json", canonical_json(pack)
        )
        archive.write_once("artifacts/blind-package.v1.json", canonical_json(package))
        archive.write_once("artifacts/blind-mapping.v1.json", canonical_json(mapping))
        archive.write_once("artifacts/arm-runs.v1.json", canonical_json(list(arm_runs)))
        archive.write_once(
            "artifacts/offline-judges.v1.json",
            canonical_json(
                {"results": list(judge_results), "receipts": list(judge_receipts)}
            ),
        )
        binding = target["qualification"]["qualification_binding"]
        evaluation = {
            "schema_version": "specialist-profile-evaluation.v1",
            "evaluation_kind": "QUALIFICATION",
            "run_id": run_id,
            "source_profile": _profile_identity(source),
            "comparison_profiles": [],
            "qualification_binding": binding,
            "workload_ids": [row["workload_id"] for row in pack["workloads"]],
            "binding_artifacts": {
                "evidence_kernel": {
                    "path": kernel_ref["path"],
                    "sha256": kernel_ref["sha256"],
                },
                "tool_contract": {
                    "path": tools_ref["path"],
                    "sha256": tools_ref["sha256"],
                },
                "benchmark_pack": {
                    "path": pack_ref["path"],
                    "sha256": pack_ref["sha256"],
                },
            },
            "hard_gates": dict(decision["hard_gates"]),
            "objective": {
                "baseline_score": 0,
                "treatment_score": int(decision["treatment_wins"]),
                "minimum_material_gain": 2,
                "direction": "higher_is_better",
            },
            "metrics": dict(target["qualification"]["metrics"]),
            "known_failures": [],
            "decision_reason": target["qualification"]["decision_reason"],
            "decision": "QUALIFY",
            "winner_profile": _profile_identity(source),
        }
        evaluation_ref = archive.write_once(
            "artifacts/profile-evaluation.v1.json", canonical_json(evaluation)
        )
        archive.append_event(
            "PROFILE_QUALIFIED",
            {
                "profile_id": source["profile_id"],
                "package_sha256": package["package_sha256"],
                "decision": decision["decision"],
            },
        )
        verification = archive.seal()
        if not verification.valid or not verification.seal_sha256:
            raise LiveExecutionError(
                "PROFILE_EVALUATION_SEAL_FAILED", "; ".join(verification.errors)
            )
        receipt = {
            "schema_version": "specialist-profile-promotion-receipt.v1",
            "transition": "QUALIFY",
            "source_profile": _profile_identity(source),
            "target_profile": _profile_identity(target),
            "evaluation_artifact": {
                "run_id": run_id,
                "artifact_path": evaluation_ref["path"],
                "artifact_sha256": evaluation_ref["sha256"],
                "seal_sha256": verification.seal_sha256,
            },
            "receipt_sha256": "",
        }
        receipt["receipt_sha256"] = promotion_receipt_content_sha256(receipt)
        return receipt

    def run(self, context: LiveStageContext) -> Mapping[str, Any]:
        registry = ProfileRegistry(context.root / "profile-registry")
        candidates = {row["profile_id"]: row for row in builtin_specialist_candidates()}
        expected = {
            str(row["profile_id"])
            for row in context.stage["input"]["candidate_profiles"]
        }
        if set(candidates) != expected:
            raise LiveExecutionError(
                "PROFILE_CAMPAIGN_CANDIDATE_MISMATCH",
                "campaign candidates differ from the built-in clean-room methods",
            )
        decisions: list[dict[str, Any]] = []
        promotions: list[dict[str, Any]] = []
        pending_promotions: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any], str]] = []
        all_arm_runs: list[dict[str, Any]] = []
        provider_receipts: list[dict[str, Any]] = []
        promotion_artifacts: list[dict[str, Any]] = []
        offline_judge_receipts: list[dict[str, Any]] = []
        offline_judge_artifacts: list[dict[str, Any]] = []
        for profile_id in sorted(expected):
            source = candidates[profile_id]
            try:
                registered = registry.get(profile_id, source["version"]).snapshot
                if registered != source:
                    raise LiveExecutionError(
                        "PROFILE_CANDIDATE_DRIFT", f"{profile_id} registry bytes differ"
                    )
            except ProfileRegistryError as exc:
                if not str(exc).startswith("profile not found:"):
                    raise LiveExecutionError(
                        "PROFILE_REGISTRY_READ_FAILED", str(exc)
                    ) from exc
                registry.register(source)
            pack = builtin_qualification_pack(profile_id)
            arm_runs: list[dict[str, Any]] = []
            profile_provider_receipts: list[dict[str, Any]] = []
            for workload in pack["workloads"]:
                for arm in ("BASELINE", "TREATMENT"):
                    raw = self.arm_runner(
                        context,
                        profile=deepcopy(source),
                        workload=deepcopy(workload),
                        arm=arm,
                    )
                    if not isinstance(raw, Mapping) or set(raw) != {
                        "arm_run",
                        "provider_receipts",
                    }:
                        raise LiveExecutionError(
                            "PROFILE_ARM_RESULT_INVALID",
                            "arm runner must return arm_run and provider_receipts",
                        )
                    arm_run = deepcopy(dict(raw["arm_run"]))
                    _assert_blind_projection(
                        arm_run.get("sealed_projection"), profile=source
                    )
                    arm_runs.append(arm_run)
                    all_arm_runs.append(arm_run)
                    receipts = raw["provider_receipts"]
                    if not isinstance(receipts, list):
                        raise LiveExecutionError(
                            "PROFILE_ARM_RESULT_INVALID", "provider_receipts must be an array"
                        )
                    provider_receipts.extend(deepcopy(receipts))
                    profile_provider_receipts.extend(deepcopy(receipts))
            mapping = self._mapping(context, profile_id)
            package = build_blind_package(
                profile_id=profile_id,
                pack=pack,
                arm_runs=arm_runs,
                mapping=mapping,
            )
            acquirer = getattr(self.arm_runner, "corpus_acquirer", None)
            acquisition_receipts = getattr(acquirer, "provider_receipts", [])
            frozen_corpora = getattr(self.arm_runner, "frozen_corpora", [])
            if not isinstance(acquisition_receipts, list) or not isinstance(
                frozen_corpora, list
            ):
                raise LiveExecutionError(
                    "PROFILE_EXECUTION_METADATA_INVALID",
                    "host gates require acquisition receipts and frozen manifests",
                )
            host_gates = dict(
                self.host_gate_evaluator(
                    context,
                    profile=source,
                    pack=pack,
                    arm_runs=arm_runs,
                    provider_receipts=[
                        *deepcopy(acquisition_receipts),
                        *deepcopy(profile_provider_receipts),
                    ],
                    frozen_corpora=deepcopy(frozen_corpora),
                )
            )
            if set(host_gates) != {
                "citation_fidelity",
                "critical_claim_support",
                "social_authority",
                "scope_control",
                "provenance_license",
                "trace_model_binding",
            } or any(type(value) is not bool for value in host_gates.values()):
                raise LiveExecutionError(
                    "PROFILE_HOST_GATES_INVALID",
                    "host gate evaluator omitted a deterministic qualification gate",
                )
            if not all(host_gates.values()):
                decisions.append(
                    {
                        "profile_id": profile_id,
                        "schema_version": "specialist-profile-qualification-decision.v1",
                        "decision": "KEEP_CANDIDATE",
                        "reason": "Host-observed trace, corpus, citation or provenance evidence did not clear every gate.",
                        "treatment_wins": 0,
                        "baseline_wins": 0,
                        "ties": 0,
                        "hard_gates": host_gates,
                    }
                )
                continue
            judge_results = [deepcopy(dict(judge(package))) for judge in self.judges]
            candidate_judge_receipts: list[dict[str, Any]] = []
            for judge, judge_result in zip(self.judges, judge_results, strict=True):
                receipt = getattr(judge, "last_receipt", None)
                receipt_path = getattr(judge, "last_receipt_path", None)
                if not isinstance(receipt, Mapping) or not isinstance(receipt_path, Path):
                    raise LiveExecutionError(
                        "PROFILE_OFFLINE_JUDGE_RECEIPT_REQUIRED",
                        "every offline judgment requires a retained process receipt",
                    )
                verified_receipt = self.receipt_verifier(
                    receipt_path,
                    expected_judge_id=str(judge_result.get("judge_id", "")),
                    expected_package_sha256=str(package["package_sha256"]),
                )
                normalized_receipt = deepcopy(dict(verified_receipt))
                if (
                    not isinstance(receipt, Mapping)
                    or deepcopy(dict(receipt)) != normalized_receipt
                ):
                    raise LiveExecutionError(
                        "PROFILE_OFFLINE_JUDGE_RECEIPT_INVALID",
                        "offline judge receipt does not prove the sealed no-tools call",
                    )
                candidate_judge_receipts.append(normalized_receipt)
                offline_judge_receipts.append(normalized_receipt)
                offline_judge_artifacts.append(_artifact_reference(context, receipt_path))
                for artifact_name, artifact_ref in sorted(
                    normalized_receipt["artifacts"].items()
                ):
                    del artifact_name
                    artifact_path = receipt_path.parent / str(artifact_ref["path"])
                    offline_judge_artifacts.append(
                        _artifact_reference(context, artifact_path)
                    )
            decision = adjudicate_qualification(
                package=package,
                mapping=mapping,
                judges=judge_results,
                host_hard_gates=host_gates,
            )
            decisions.append({"profile_id": profile_id, **decision})
            if decision["decision"] != "QUALIFY":
                continue
            evaluation_run_id = "profile-qualification-" + hashlib.sha256(
                f"{context.attempt_token['attempt_id']}:{profile_id}".encode("utf-8")
            ).hexdigest()[:24]
            target = self._qualified_target(
                source, run_id=evaluation_run_id, pack=pack, decision=decision
            )
            receipt = self._seal_promotion(
                registry=registry,
                source=source,
                target=target,
                pack=pack,
                package=package,
                mapping=mapping,
                judge_results=judge_results,
                judge_receipts=candidate_judge_receipts,
                arm_runs=arm_runs,
                decision=decision,
                run_id=evaluation_run_id,
            )
            promotion_artifacts.extend(
                _sealed_run_references(
                    context, RunArchive(context.root, evaluation_run_id)
                )
            )
            pending_promotions.append((source, target, receipt, evaluation_run_id))

        # Never leave one profile selectable when its sibling failed the same
        # sealed stage. Evaluation archives may exist inertly, but publication
        # begins only after both candidates independently qualify.
        acquirer = getattr(self.arm_runner, "corpus_acquirer", None)
        acquisition_receipts = getattr(acquirer, "provider_receipts", [])
        acquisition_run_ids = getattr(acquirer, "acquisition_run_ids", [])
        frozen_corpora = getattr(self.arm_runner, "frozen_corpora", [])
        execution_artifacts = getattr(self.arm_runner, "evidence_artifacts", [])
        if not all(
            isinstance(value, list)
            for value in (
                acquisition_receipts,
                acquisition_run_ids,
                frozen_corpora,
                execution_artifacts,
            )
        ):
            raise LiveExecutionError(
                "PROFILE_EXECUTION_METADATA_INVALID",
                "qualification runner metadata must be retained arrays",
            )
        arm_provider_receipts = provider_receipts
        provider_receipts = [
            *deepcopy(acquisition_receipts),
            *deepcopy(arm_provider_receipts),
        ]
        shared = {
            "arm_runs": all_arm_runs,
            "provider_receipts": provider_receipts,
            "acquisition_provider_receipts": deepcopy(acquisition_receipts),
            "arm_provider_receipts": deepcopy(arm_provider_receipts),
            "acquisition_run_ids": deepcopy(acquisition_run_ids),
            "frozen_corpora": deepcopy(frozen_corpora),
            "execution_artifacts": _dedupe_artifact_refs(
                [*execution_artifacts, *promotion_artifacts]
            ),
            "offline_judge_receipts": offline_judge_receipts,
            "offline_judge_artifacts": offline_judge_artifacts,
        }
        if {
            str(row.get("profile_id"))
            for row in decisions
            if row.get("decision") == "QUALIFY"
        } != expected:
            return {
                "decisions": decisions,
                "promotions": [],
                **shared,
            }
        for source, target, receipt, evaluation_run_id in pending_promotions:
            profile_id = str(source["profile_id"])
            selected = registry.qualify(profile_id, source["version"], target, receipt)
            registry_name = "profile-" + hashlib.sha256(
                f"{profile_id}\0{target['version']}".encode("utf-8")
            ).hexdigest() + ".json"
            shared["execution_artifacts"].extend(
                [
                    _artifact_reference(context, registry.profiles_dir / registry_name),
                    _artifact_reference(context, registry.receipts_dir / registry_name),
                ]
            )
            promotions.append(
                {
                    "profile_id": profile_id,
                    "profile_ref": selected.profile_ref(
                        "Promoted by the sealed U3 blind paired qualification."
                    ),
                    "evaluation_run_id": evaluation_run_id,
                    "promotion_receipt_sha256": receipt["receipt_sha256"],
                }
            )
        return {
            "decisions": decisions,
            "promotions": promotions,
            **{**shared, "execution_artifacts": _dedupe_artifact_refs(shared["execution_artifacts"])},
        }


class UnconfiguredProfileQualificationDriver:
    """Fail before any arm call when offline judges have not been authorized."""

    def run(self, context: LiveStageContext) -> Mapping[str, Any]:
        del context
        raise LiveExecutionError(
            "PROFILE_OFFLINE_JUDGES_NOT_CONFIGURED",
            "PROFILE requires two independently authorized offline judge runners; no fallback exists",
        )


@dataclass
class FrozenCorpusProfileQualificationDriver:
    """Construct all PROFILE dependencies only inside an authorized stage call."""

    research: ResearchRunDriver
    provider_builder: Callable[[LiveStageContext], Any]
    judge_factory: Callable[[Path], tuple[OfflineProfileJudge, OfflineProfileJudge]] | None = None

    def run(self, context: LiveStageContext) -> Mapping[str, Any]:
        factory = self.judge_factory
        if factory is None:
            from .offline_judges import create_offline_profile_judges

            factory = create_offline_profile_judges
        judge_root = (
            context.attempt_token_path.parent / "evidence" / "offline-judges"
        )
        judges = factory(judge_root)
        acquirer = ResearchFrozenCorpusAcquirer(self.research)
        analyzer = ProviderFrozenCorpusAnalyzer(self.provider_builder)
        arms = QualificationResearchArmRunner(acquirer, analyzer)
        return PairedProfileQualificationDriver(arms, judges).run(context)


def _failed_run_code(observations: Sequence[Mapping[str, Any]]) -> str | None:
    for observation in observations:
        if str(observation.get("state", "")).upper() == _SUCCESS:
            continue
        result = observation.get("controller_result")
        error = result.get("error") if isinstance(result, Mapping) else None
        if isinstance(error, Mapping) and isinstance(error.get("code"), str):
            return str(error["code"])
        return "LIVE_RESEARCH_RUN_NOT_COMPLETED"
    return None


def _required_tools_observed(trace: Mapping[str, Any], stage: Mapping[str, Any]) -> bool:
    calls = {
        str(row.get("tool")): int(row.get("call_count", 0))
        for row in trace.get("tool_receipts", [])
        if isinstance(row, Mapping)
    }
    return all(calls.get(str(name), 0) >= 1 for name in stage["required_tools"])


def _social_authority_safe(result: Mapping[str, Any]) -> bool:
    sources = {
        str(row.get("source_id")): row
        for row in result.get("sources", [])
        if isinstance(row, Mapping) and row.get("source_id")
    }
    for row in result.get("evidence", []):
        if not isinstance(row, Mapping) or row.get("disposition") != "adopt":
            continue
        source = sources.get(str(row.get("source_id")), {})
        authority = str(source.get("authority_class") or source.get("authority") or "")
        scope = str(source.get("evidence_scope") or source.get("scope") or "")
        if authority == "social_self_report" and scope != "about_the_post":
            return False
    return True


def _batch_branch_groups(
    result: Mapping[str, Any],
) -> list[list[Mapping[str, Any]]]:
    """Return physically executed homogeneous SOURCE_TRACE sibling batches."""

    if not is_batch_mode(result.get("route_mode") or "") or not is_batch_mode(
        result.get("executed_topology") or ""
    ):
        return []
    branches = {
        str(row.get("branch_id")): row
        for row in result.get("branches", [])
        if isinstance(row, Mapping) and isinstance(row.get("branch_id"), str)
    }
    attempts = [
        row for row in result.get("attempts", []) if isinstance(row, Mapping)
    ]
    attempts_by_branch: dict[str, list[Mapping[str, Any]]] = {}
    for attempt in attempts:
        branch_id = attempt.get("branch_id")
        if not isinstance(branch_id, str):
            continue
        if (
            attempt.get("status") != "COMPLETED"
            or not is_batch_mode(attempt.get("topology_mode") or "")
            or not isinstance(attempt.get("session_id"), str)
            or not str(attempt["session_id"]).strip()
        ):
            continue
        attempts_by_branch.setdefault(branch_id, []).append(attempt)

    siblings: dict[str, list[Mapping[str, Any]]] = {}
    for branch_id, branch in branches.items():
        parent = branch.get("parent_branch_id")
        if (
            not isinstance(parent, str)
            or branch.get("capability") != "SOURCE_TRACE"
            or branch_id not in attempts_by_branch
        ):
            continue
        siblings.setdefault(parent, []).append(branch)

    groups: list[list[Mapping[str, Any]]] = []
    for rows in siblings.values():
        if len(rows) < 2:
            continue
        identities = {
            (
                str(row.get("objective", "")).strip().casefold(),
                tuple(sorted(str(value) for value in row.get("source_ids", []))),
            )
            for row in rows
        }
        sessions = {
            str(attempt["session_id"])
            for row in rows
            for attempt in attempts_by_branch[str(row["branch_id"])]
        }
        if len(identities) >= 2 and len(sessions) >= 2:
            groups.append(rows)
    return groups


def _batch_branches(result: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    groups = _batch_branch_groups(result)
    return groups[0] if groups else []


def _adopted_primary_packet(
    result: Mapping[str, Any], source_id: str
) -> bool:
    for packet in result.get("evidence", []):
        if (
            not isinstance(packet, Mapping)
            or packet.get("source_id") != source_id
            or packet.get("disposition") != "adopt"
            or packet.get("source_says") is not True
            or packet.get("evidence_supports") is not True
        ):
            continue
        citation = packet.get("citation")
        if not isinstance(citation, Mapping):
            continue
        quote = citation.get("quote")
        locator = citation.get("locator")
        if (
            isinstance(quote, str)
            and quote.strip()
            and _SHA256.fullmatch(str(citation.get("artifact_sha256", "")))
            and isinstance(locator, Mapping)
            and bool(locator)
        ):
            return True
    return False


def _branch_subtree(
    branches: Mapping[str, Mapping[str, Any]], root_branch_id: str
) -> set[str]:
    selected = {root_branch_id}
    changed = True
    while changed:
        changed = False
        for branch_id, branch in branches.items():
            if branch_id not in selected and branch.get("parent_branch_id") in selected:
                selected.add(branch_id)
                changed = True
    return selected


def _branch_has_social_primary_chain(
    result: Mapping[str, Any], root_branch: Mapping[str, Any]
) -> bool:
    """Prove a signal→intermediate→primary adoption from one batch subtree."""

    branches = {
        str(row.get("branch_id")): row
        for row in result.get("branches", [])
        if isinstance(row, Mapping) and isinstance(row.get("branch_id"), str)
    }
    root_branch_id = str(root_branch.get("branch_id", ""))
    subtree = _branch_subtree(branches, root_branch_id)
    outputs = result.get("attempt_outputs")
    if not isinstance(outputs, Mapping):
        return False
    emitted_source_ids: set[str] = set()
    for attempt in result.get("attempts", []):
        if not isinstance(attempt, Mapping) or attempt.get("branch_id") not in subtree:
            continue
        output = outputs.get(str(attempt.get("attempt_id", "")))
        if not isinstance(output, Mapping):
            continue
        emitted_source_ids.update(
            str(row.get("source_id"))
            for row in output.get("sources", [])
            if isinstance(row, Mapping) and row.get("source_id")
        )
    if not emitted_source_ids:
        return False

    sources = {
        str(row.get("source_id")): row
        for row in result.get("sources", [])
        if isinstance(row, Mapping) and row.get("source_id")
    }
    branch_seeds = {
        str(value) for value in root_branch.get("source_ids", []) if str(value)
    }
    if isinstance(root_branch.get("spawned_from_source_id"), str):
        branch_seeds.add(str(root_branch["spawned_from_source_id"]))
    for source_id in emitted_source_ids:
        source = sources.get(source_id)
        if not isinstance(source, Mapping):
            continue
        authority = str(source.get("authority_class") or source.get("authority") or "")
        if (
            source.get("kind") != "material"
            or not authority.startswith("primary_")
            or not _adopted_primary_packet(result, source_id)
        ):
            continue
        chain_ids = [source_id]
        cursor = source
        seen = {source_id}
        while isinstance(cursor.get("parent_source_id"), str):
            parent_id = str(cursor["parent_source_id"])
            if parent_id in seen or parent_id not in sources:
                break
            seen.add(parent_id)
            chain_ids.append(parent_id)
            cursor = sources[parent_id]
        if branch_seeds and not branch_seeds.intersection(chain_ids):
            continue
        chain = [sources[value] for value in reversed(chain_ids)]
        social_positions = [
            index
            for index, row in enumerate(chain)
            if row.get("kind") == "signal"
            and str(row.get("authority_class") or row.get("authority") or "")
            == "social_self_report"
        ]
        if not social_positions:
            continue
        first_social = social_positions[0]
        if any(
            row.get("kind") in {"lead", "material"}
            and not str(
                row.get("authority_class") or row.get("authority") or ""
            ).startswith("primary_")
            for row in chain[first_social + 1 : -1]
        ):
            return True
    return False


def _qualifying_social_batch(result: Mapping[str, Any]) -> bool:
    return any(
        _branch_has_social_primary_chain(result, branch)
        for group in _batch_branch_groups(result)
        for branch in group
    )


def _social_discovery_only(result: Mapping[str, Any]) -> bool:
    # Non-vacuous by construction: at least one adopted packet must exist.
    adopted = [
        row
        for row in result.get("evidence", [])
        if isinstance(row, Mapping) and row.get("disposition") == "adopt"
    ]
    return bool(adopted) and _social_authority_safe(result)


def _panel_non_substitutable(result: Mapping[str, Any]) -> bool:
    selections = [
        row for row in result.get("profile_selections", []) if isinstance(row, Mapping)
    ]
    if len(selections) < 2:
        return False
    capabilities: set[str] = set()
    for selection in selections:
        ref = selection.get("profile_ref")
        method = selection.get("specialist_method")
        if (
            not isinstance(ref, Mapping)
            or ref.get("qualification_state") not in {"QUALIFIED", "PREFERRED"}
            or not isinstance(method, Mapping)
            or not isinstance(method.get("capability"), str)
        ):
            return False
        capabilities.add(str(method["capability"]))
    branches = [
        row
        for row in result.get("branches", [])
        if isinstance(row, Mapping) and row.get("parent_branch_id") is not None
    ]
    reasons = {
        str(row.get("capability")): str(row.get("why_non_substitutable", "")).strip()
        for row in branches
    }
    return (
        {"SCIENTIFIC_METHOD", "QUANTITATIVE_ANALYSIS"} <= capabilities
        and all(reasons.get(name) for name in capabilities)
    )


def _support_and_limits(result: Mapping[str, Any]) -> bool:
    relations = {
        str(row.get("evidence_relation") or row.get("relation") or "").casefold()
        for row in result.get("evidence", [])
        if isinstance(row, Mapping)
    }
    support = bool(relations & {"supports", "supporting"})
    limitation = bool(relations & {"contradicts", "contradictory", "limits", "limiting"})
    return support and limitation


def _incremental_profile_value(
    result: Mapping[str, Any], contract: Mapping[str, Any] | None
) -> bool:
    """Require unique, adopted, citation-bound material from each specialist.

    Provider-local IDs are deliberately excluded from the novelty fingerprint:
    two workers restating the same claim against the same retained locator are
    one contribution, even when the controller names them differently.
    """

    selections = [
        row for row in result.get("profile_selections", []) if isinstance(row, Mapping)
    ]
    if len(selections) < 2:
        return False
    outputs = result.get("attempt_outputs")
    if not isinstance(outputs, Mapping) or not isinstance(contract, Mapping):
        return False
    synthesis = contract.get("synthesis")
    if not isinstance(synthesis, Mapping):
        return False
    synthesis_claim_ids = {
        str(row.get("claim_id"))
        for row in synthesis.get("claims", [])
        if isinstance(row, Mapping) and row.get("claim_id")
    }
    latest_claim_ids = {
        str(row.get("claim_id"))
        for row in result.get("ledger_revisions", [])
        if isinstance(row, Mapping)
        and isinstance(row.get("claim_id"), str)
        and isinstance(row.get("event_id"), str)
    }
    packets = [
        row
        for row in result.get("evidence", [])
        if isinstance(row, Mapping)
        and row.get("disposition") == "adopt"
        and isinstance(row.get("citation"), Mapping)
    ]
    contributions: list[set[str]] = []
    for selection in selections:
        output = outputs.get(str(selection.get("attempt_id")))
        if not isinstance(output, Mapping):
            return False
        source_ids = {
            str(row.get("source_id"))
            for row in output.get("sources", [])
            if isinstance(row, Mapping) and row.get("source_id")
        }
        claims = {
            str(row.get("claim_id")): row
            for row in output.get("claims", [])
            if isinstance(row, Mapping)
            and row.get("claim_id")
            and row.get("claim_type") == "material"
        }
        material: set[str] = set()
        for packet in packets:
            claim_id = str(packet.get("claim_id", ""))
            source_id = str(packet.get("source_id", ""))
            if (
                claim_id not in claims
                or source_id not in source_ids
                or claim_id not in latest_claim_ids
                or claim_id not in synthesis_claim_ids
                or packet.get("evidence_supports") is not True
                or packet.get("source_says") is not True
            ):
                continue
            claim = claims[claim_id]
            citation = packet["citation"]
            quote = citation.get("quote")
            digest = citation.get("artifact_sha256")
            locator = citation.get("locator")
            if (
                not isinstance(quote, str)
                or not quote.strip()
                or not _SHA256.fullmatch(str(digest or ""))
                or not isinstance(locator, Mapping)
            ):
                continue
            fingerprint = {
                "claim_text": " ".join(str(claim.get("text", "")).casefold().split()),
                "relation": str(packet.get("evidence_relation", "")).casefold(),
                "artifact_sha256": str(digest),
                "locator": deepcopy(dict(locator)),
                "quote": " ".join(quote.casefold().split()),
            }
            if fingerprint["claim_text"]:
                material.add(_semantic_sha(fingerprint))
        if not material:
            return False
        contributions.append(material)
    return all(
        bool(current - set().union(*(other for index, other in enumerate(contributions) if index != current_index)))
        for current_index, current in enumerate(contributions)
    )


@dataclass
class LiveStageExecutor:
    stage_id: str
    research: ResearchRunDriver
    capacity: CapacityDriver
    profiles: ProfileQualificationDriver

    def __call__(self, context: LiveStageContext) -> Mapping[str, Any]:
        if context.stage.get("stage_id") != self.stage_id:
            raise LiveExecutionError(
                "LIVE_STAGE_ID_MISMATCH",
                f"executor {self.stage_id} received {context.stage.get('stage_id')}",
            )
        if self.stage_id in {"C0", "C1"}:
            return self._single_documentation(context)
        if self.stage_id == "CAPACITY":
            return self._capacity(context)
        if self.stage_id == "C2":
            return self._social_batch(context)
        if self.stage_id == "PROFILE":
            return self._profiles(context)
        if self.stage_id == "C3":
            return self._panel(context)
        raise LiveExecutionError("LIVE_STAGE_UNSUPPORTED", self.stage_id)

    def _single_documentation(self, context: LiveStageContext) -> Mapping[str, Any]:
        observation = self.research.run(
            context,
            context.stage["input"]["request"],
            idempotency_key=f"{context.attempt_token['attempt_id']}:{self.stage_id}:research",
            roster=_resolve_stage_roster(context),
        )
        observations = [observation]
        seal_refs = [_research_run_seal_reference(context, observation)]
        trace = _trace_projection(observations)
        result = observation.get("controller_result")
        result = result if isinstance(result, Mapping) else {}
        contract = observation.get("contract")
        contract = contract if isinstance(contract, Mapping) else None
        run_failed = _failed_run_code(observations)
        trace_pass = bool(trace["trace_integrity"])
        tools_pass = _required_tools_observed(trace, context.stage)
        criterion_ids = {
            str(item["criterion_id"]) for item in context.stage["acceptance_criteria"]
        }
        if self.stage_id == "C0" and "distinct-capability-panel" in criterion_ids:
            passes = {
                "exact-model-trace": trace_pass,
                "web-tools-observed": tools_pass,
                "distinct-capability-panel": bool(
                    _experimental_panel_children(result, context.stage)
                ),
                "separate-provider-sessions": _experimental_panel_sessions(
                    result, trace, context.stage
                ),
                "retained-primary-evidence": _retained_primary_material(result),
                "specialist-contributions": _experimental_panel_contributions(
                    result, context.stage
                ),
                "ledger-only-synthesis": _latest_ledger_only(result, contract),
            }
        elif self.stage_id == "C0":
            passes = {
                "exact-model-trace": trace_pass,
                "web-tools-observed": tools_pass,
                "official-citation-retained": _official_adopted(result),
                "ledger-only-synthesis": _latest_ledger_only(result, contract),
            }
        else:
            attempts = [
                row for row in result.get("attempts", []) if isinstance(row, Mapping)
            ]
            sessions = {
                str(row.get("session_id")) for row in attempts if row.get("session_id")
            }
            passes = {
                "single-minimum-route": (
                    result.get("route_mode") == "SINGLE"
                    and result.get("executed_topology") == "SINGLE"
                    and len(sessions) == 1
                ),
                "official-source-snapshot": _official_adopted(result),
                "ledger-only-synthesis": _latest_ledger_only(result, contract),
            }
        projection = {
            "schema_version": "live-stage-research-evidence.v1",
            "stage_id": self.stage_id,
            "trace": {key: value for key, value in trace.items() if key != "provider_receipts"},
            "run": _run_projection(observation),
            "criterion_findings": passes,
        }
        ref = _write_evidence(context, f"{self.stage_id.lower()}-readback.v1.json", projection)
        passed = run_failed is None and trace_pass and tools_pass and all(passes.values())
        if passed:
            status, failure = "PASS", None
        elif run_failed and any(word in run_failed.upper() for word in ("MODEL", "TRACE", "PROVIDER", "ISOLATION")):
            status, failure = "BLOCKED", run_failed
        else:
            status, failure = "FAIL", run_failed or f"{self.stage_id}_ACCEPTANCE_FAILED"
        return _base_result(
            status=status,
            trace=trace,
            evidence=_dedupe_artifact_refs([ref, *seal_refs]),
            criteria=_criteria(context.stage, passes, ref["path"]),
            summary=(
                f"{self.stage_id} satisfied every sealed acceptance criterion."
                if passed
                else f"{self.stage_id} did not satisfy every sealed acceptance criterion."
            ),
            failure_code=failure,
        )

    def _social_batch(self, context: LiveStageContext) -> Mapping[str, Any]:
        requests = [context.stage["input"]["request"], *context.stage["input"].get("reserve_requests", [])]
        observations: list[Mapping[str, Any]] = []
        seal_refs: list[dict[str, Any]] = []
        for index, request in enumerate(requests):
            observation = self.research.run(
                context,
                request,
                idempotency_key=(
                    f"{context.attempt_token['attempt_id']}:C2:research:{index}"
                ),
                roster=_resolve_stage_roster(context),
            )
            observations.append(observation)
            seal_refs.append(_research_run_seal_reference(context, observation))
            completed = [
                row.get("controller_result")
                for row in observations
                if isinstance(row.get("controller_result"), Mapping)
            ]
            if (
                any(_qualifying_social_batch(result) for result in completed)
                and all(_social_authority_safe(result) for result in completed)
            ):
                break
        trace = _trace_projection(observations)
        completed_results = [
            observation.get("controller_result")
            for observation in observations
            if isinstance(observation.get("controller_result"), Mapping)
        ]
        dynamic = any(
            bool(_batch_branch_groups(result))
            for result in completed_results
        )
        qualifying = [
            result
            for result in completed_results
            if _qualifying_social_batch(result)
        ]
        passes = {
            "dynamic-independent-leads": dynamic,
            "homogeneous-batch": dynamic,
            "multi-hop-primary": bool(qualifying),
            "social-discovery-only": (
                bool(qualifying)
                and any(_social_discovery_only(result) for result in qualifying)
                and all(_social_authority_safe(result) for result in completed_results)
            ),
        }
        projection = {
            "schema_version": "live-stage-social-batch-evidence.v1",
            "stage_id": "C2",
            "trace": {key: value for key, value in trace.items() if key != "provider_receipts"},
            "runs": [_run_projection(value) for value in observations],
            "criterion_findings": passes,
            "reserve_requests_used": max(0, len(observations) - 1),
        }
        ref = _write_evidence(context, "c2-readback.v1.json", projection)
        run_failed = _failed_run_code(observations)
        foundation = bool(trace["trace_integrity"]) and _required_tools_observed(trace, context.stage)
        if run_failed or not foundation:
            status = "BLOCKED" if run_failed and any(
                word in run_failed.upper() for word in ("MODEL", "TRACE", "PROVIDER", "ISOLATION")
            ) else "FAIL"
            failure = run_failed or "C2_TRACE_OR_TOOL_GATE_FAILED"
        elif not dynamic:
            status, failure = "INCONCLUSIVE", "C2_DYNAMIC_BRANCHING_NOT_OBSERVED"
        elif all(passes.values()):
            status, failure = "PASS", None
        else:
            status, failure = "FAIL", "C2_SOURCE_FIRST_ACCEPTANCE_FAILED"
        return _base_result(
            status=status,
            trace=trace,
            evidence=_dedupe_artifact_refs([ref, *seal_refs]),
            criteria=_criteria(context.stage, passes, ref["path"]),
            summary=(
                "C2 observed a dynamic homogeneous batch and retained a social-to-primary chain."
                if status == "PASS"
                else "C2 produced no qualifying dynamic batch in the sealed public corpus."
                if status == "INCONCLUSIVE"
                else "C2 failed a trace or source-first acceptance gate."
            ),
            failure_code=failure,
        )

    def _panel(self, context: LiveStageContext) -> Mapping[str, Any]:
        observation = self.research.run(
            context,
            context.stage["input"]["request"],
            idempotency_key=f"{context.attempt_token['attempt_id']}:C3:research",
            roster=_resolve_stage_roster(context),
        )
        observations = [observation]
        seal_refs = [_research_run_seal_reference(context, observation)]
        trace = _trace_projection(observations)
        result = observation.get("controller_result")
        result = result if isinstance(result, Mapping) else {}
        contract = observation.get("contract")
        contract = contract if isinstance(contract, Mapping) else None
        passes = {
            "non-substitutable-panel": (
                result.get("route_mode") == "PANEL" and _panel_non_substitutable(result)
            ),
            "support-and-limitations": _support_and_limits(result),
            "specialist-incremental-value": _incremental_profile_value(result, contract),
            "ledger-only-final": _latest_ledger_only(result, contract),
        }
        projection = {
            "schema_version": "live-stage-panel-evidence.v1",
            "stage_id": "C3",
            "trace": {key: value for key, value in trace.items() if key != "provider_receipts"},
            "run": _run_projection(observation),
            "criterion_findings": passes,
        }
        ref = _write_evidence(context, "c3-readback.v1.json", projection)
        run_failed = _failed_run_code(observations)
        foundation = bool(trace["trace_integrity"]) and _required_tools_observed(trace, context.stage)
        if run_failed or not foundation:
            status = "BLOCKED" if run_failed and any(
                word in run_failed.upper() for word in ("MODEL", "TRACE", "PROVIDER", "ISOLATION", "PROFILE")
            ) else "FAIL"
            failure = run_failed or "C3_TRACE_OR_TOOL_GATE_FAILED"
        elif all(passes.values()):
            status, failure = "PASS", None
        elif result.get("route_mode") != "PANEL":
            status, failure = "INCONCLUSIVE", "C3_PANEL_NOT_OBSERVED"
        else:
            status, failure = "FAIL", "C3_PANEL_ACCEPTANCE_FAILED"
        return _base_result(
            status=status,
            trace=trace,
            evidence=_dedupe_artifact_refs([ref, *seal_refs]),
            criteria=_criteria(context.stage, passes, ref["path"]),
            summary=(
                "C3 retained two qualified non-substitutable contributions and a ledger-only merge."
                if status == "PASS"
                else "C3 did not demonstrate every sealed panel criterion."
            ),
            failure_code=failure,
        )

    def _capacity(self, context: LiveStageContext) -> Mapping[str, Any]:
        raw = self.capacity.run(context, context.stage["input"]["benchmark_pack"])
        profile = raw.get("capacity_profile") if isinstance(raw, Mapping) else None
        levels = raw.get("levels") if isinstance(raw, Mapping) else None
        receipts = raw.get("provider_receipts") if isinstance(raw, Mapping) else None
        profile_verified = raw.get("capacity_profile_verified") if isinstance(raw, Mapping) else None
        profile_artifact = raw.get("capacity_profile_artifact") if isinstance(raw, Mapping) else None
        if not isinstance(profile, Mapping) or not isinstance(levels, list) or not isinstance(receipts, list):
            raise LiveExecutionError(
                "CAPACITY_RESULT_INVALID", "capacity driver returned an unsupported projection"
            )
        observation = {
            "run_id": f"capacity:{profile.get('benchmark_id', 'unknown')}",
            "state": "COMPLETED",
            "verification": {"valid": True, "sealed": True},
            "controller_result": {
                "provider_receipts": receipts,
                "attempts": [
                    {"session_id": row.get("session_id")}
                    for row in receipts
                    if isinstance(row, Mapping)
                ],
            },
        }
        trace = _trace_projection([observation])
        summaries = [
            row.get("summary") for row in levels if isinstance(row, Mapping) and isinstance(row.get("summary"), Mapping)
        ]
        statuses = [str(row.get("status")) for row in summaries]
        first_non_pass = next((index for index, value in enumerate(statuses) if value != "PASS"), len(statuses))
        green_prefix = (
            len(summaries) == 4
            and [int(row.get("concurrency", 0)) for row in summaries] == [1, 2, 4, 8]
            and all(value == "NOT_RUN" for value in statuses[first_non_pass + 1 :])
            and first_non_pass >= 1
        )
        executed_end = (
            len(summaries)
            if first_non_pass == len(summaries)
            else first_non_pass + 1
        )
        executed = summaries[:executed_end]
        traced = bool(executed) and all(
            row.get("trace_integrity") is True for row in executed
        )
        sealed = (
            profile.get("status") == "CALIBRATED"
            and int(profile.get("chosen_max_concurrency", 0))
            == int(summaries[first_non_pass - 1].get("concurrency", 0))
            and profile_verified is True
            and isinstance(profile_artifact, Mapping)
        )
        passes = {
            "green-prefix": green_prefix,
            "trace-at-every-level": traced and bool(trace["trace_integrity"]),
            "capacity-profile-sealed": sealed,
        }
        projection = {
            "schema_version": "live-stage-capacity-evidence.v1",
            "stage_id": "CAPACITY",
            "capacity_profile": _json_copy(profile),
            "capacity_profile_artifact": _json_copy(profile_artifact),
            "capacity_profile_verified": profile_verified,
            "levels": _json_copy(levels),
            "criterion_findings": passes,
        }
        ref = _write_evidence(context, "capacity-readback.v1.json", projection)
        passed = all(passes.values()) and _required_tools_observed(trace, context.stage)
        return _base_result(
            status="PASS" if passed else "FAIL",
            trace=trace,
            evidence=[ref],
            criteria=_criteria(context.stage, passes, ref["path"]),
            summary=(
                "Capacity benchmark retained a clean green prefix and sealed its calibrated profile."
                if passed
                else "Capacity benchmark did not establish a clean, trace-bound green prefix."
            ),
            failure_code=None if passed else "CAPACITY_ACCEPTANCE_FAILED",
        )

    def _profiles(self, context: LiveStageContext) -> Mapping[str, Any]:
        try:
            raw = self.profiles.run(context)
        except LiveExecutionError as exc:
            if exc.code not in {
                "PROFILE_OFFLINE_JUDGES_NOT_CONFIGURED",
                "PROFILE_FROZEN_CORPUS_ANALYZER_REQUIRED",
            }:
                raise
            projection = {
                "schema_version": "live-stage-profile-evidence.v1",
                "stage_id": "PROFILE",
                "status": "BLOCKED",
                "failure_code": exc.code,
                "reason": exc.message,
            }
            ref = _write_evidence(context, "profile-readback.v1.json", projection)
            trace = {
                "provider_invocation_state": "NOT_INVOKED",
                "resolved_model": None,
                "observed_backend_model": None,
                "trace_integrity": None,
                "tool_receipts": [],
                "session_ids": [],
                "run_ids": [],
            }
            passes = {
                str(row["criterion_id"]): False
                for row in context.stage["acceptance_criteria"]
            }
            return _base_result(
                status="BLOCKED",
                trace=trace,
                evidence=[ref],
                criteria=_criteria(context.stage, passes, ref["path"]),
                summary="PROFILE was blocked before any provider call because its paired evaluation dependencies are unavailable.",
                failure_code=exc.code,
            )
        if not isinstance(raw, Mapping):
            raise LiveExecutionError(
                "PROFILE_RESULT_INVALID", "profile driver must return an object"
            )
        decisions = raw.get("decisions")
        promotions = raw.get("promotions")
        arm_runs = raw.get("arm_runs")
        receipts = raw.get("provider_receipts")
        acquisition_receipts = raw.get("acquisition_provider_receipts")
        arm_receipts = raw.get("arm_provider_receipts")
        acquisition_run_ids = raw.get("acquisition_run_ids")
        frozen_corpora = raw.get("frozen_corpora")
        execution_artifacts = raw.get("execution_artifacts")
        judge_receipts = raw.get("offline_judge_receipts", [])
        judge_artifacts = raw.get("offline_judge_artifacts", [])
        if not all(
            isinstance(value, list)
            for value in (
                decisions,
                promotions,
                arm_runs,
                receipts,
                acquisition_receipts,
                arm_receipts,
                acquisition_run_ids,
                frozen_corpora,
                execution_artifacts,
                judge_receipts,
                judge_artifacts,
            )
        ):
            raise LiveExecutionError(
                "PROFILE_RESULT_INVALID", "profile result arrays are incomplete"
            )
        expected = {
            str(row["profile_id"])
            for row in context.stage["input"]["candidate_profiles"]
        }
        qualified = {
            str(row.get("profile_id"))
            for row in decisions
            if isinstance(row, Mapping) and row.get("decision") == "QUALIFY"
        }
        promoted = {
            str(row.get("profile_id")) for row in promotions if isinstance(row, Mapping)
        }
        arm_receipts_by_session = {
            str(row.get("session_id")): row
            for row in arm_receipts
            if isinstance(row, Mapping) and isinstance(row.get("session_id"), str)
        }
        acquisition_contract = (
            len(acquisition_run_ids) == 3
            and len(set(acquisition_run_ids)) == 3
            and len(acquisition_receipts) == 3
            and all(
                isinstance(row, Mapping)
                and row.get("tool_contract") == TOOL_CONTRACT_WEB
                and row.get("frozen_corpus_sha256") is None
                and row.get("frozen_corpus_payload_sha256") is None
                and {"WebSearch", "WebFetch"}
                <= {
                    str(name) for name in row.get("tool_names", [])
                }
                for row in acquisition_receipts
            )
        )
        arms_contract = (
            len(arm_runs) == 12
            and len(arm_receipts) == 12
            and len(arm_receipts_by_session) == 12
            and all(
                isinstance(row, Mapping)
                and isinstance(receipt := arm_receipts_by_session.get(str(row.get("session_id"))), Mapping)
                and receipt.get("tool_contract") == TOOL_CONTRACT_NONE
                and receipt.get("tool_names") == []
                and receipt.get("tool_receipts") == []
                and receipt.get("frozen_corpus_sha256") == row.get("corpus_sha256")
                and _SHA256.fullmatch(
                    str(receipt.get("frozen_corpus_payload_sha256", ""))
                )
                is not None
                for row in arm_runs
            )
        )
        execution_contract = (
            acquisition_contract
            and arms_contract
            and receipts == [*acquisition_receipts, *arm_receipts]
        )
        hard_gates = qualified == expected and execution_contract and all(
            isinstance(row, Mapping)
            and row.get("profile_id") in expected
            and isinstance(row.get("hard_gates"), Mapping)
            and all(value is True for value in row["hard_gates"].values())
            for row in decisions
        )
        material = qualified == expected and all(
            int(row.get("treatment_wins", 0)) >= 2
            and int(row.get("baseline_wins", 1)) == 0
            for row in decisions
            if isinstance(row, Mapping)
        )
        promotion = promoted == expected and all(
            _SHA256.fullmatch(str(row.get("promotion_receipt_sha256", "")))
            for row in promotions
            if isinstance(row, Mapping)
        )
        passes = {
            "hard-gates-all-pass": hard_gates,
            "material-value-two-of-three": material,
            "promotion-receipts-sealed": promotion,
        }
        run_ids = [str(value) for value in acquisition_run_ids] + [
            str(row.get("run_id"))
            for row in arm_runs
            if isinstance(row, Mapping) and isinstance(row.get("run_id"), str)
        ] + [
            str(row.get("evaluation_run_id"))
            for row in promotions
            if isinstance(row, Mapping) and isinstance(row.get("evaluation_run_id"), str)
        ]
        observation = {
            "run_id": run_ids[0] if run_ids else "profile:unobserved",
            "state": "COMPLETED",
            "verification": {"valid": True, "sealed": True},
            "controller_result": {
                "provider_receipts": receipts,
                "attempts": [
                    {"session_id": row.get("session_id")}
                    for row in receipts
                    if isinstance(row, Mapping)
                ],
            },
        }
        trace = _trace_projection([observation])
        trace["run_ids"] = list(dict.fromkeys(run_ids))
        projection = {
            "schema_version": "live-stage-profile-evidence.v1",
            "stage_id": "PROFILE",
            "decisions": _json_copy(decisions),
            "promotions": _json_copy(promotions),
            "arm_runs": _json_copy(arm_runs),
            "acquisition_run_ids": _json_copy(acquisition_run_ids),
            "frozen_corpora": _json_copy(frozen_corpora),
            "execution_contract": {
                "acquisition_web_once_per_topic": acquisition_contract,
                "twelve_no_tool_frozen_arms": arms_contract,
            },
            "offline_judge_receipts": _json_copy(judge_receipts),
            "offline_judge_artifacts": _json_copy(judge_artifacts),
            "criterion_findings": passes,
        }
        ref = _write_evidence(context, "profile-readback.v1.json", projection)
        passed = (
            all(passes.values())
            and len(arm_runs) >= int(context.stage["input"]["minimum_comparisons"])
            and bool(trace["trace_integrity"])
            and _required_tools_observed(trace, context.stage)
        )
        stage_evidence = _dedupe_artifact_refs(
            [ref, *deepcopy(execution_artifacts), *deepcopy(judge_artifacts)]
        )
        criterion_rows = _criteria(context.stage, passes, ref["path"])
        if passed:
            # Promotion evidence includes every raw offline-judge transport
            # artifact, not merely the self-reported receipt projection.
            transitive_paths = [row["path"] for row in stage_evidence]
            criterion_rows = [
                {**row, "evidence_paths": transitive_paths}
                if row["criterion_id"] == "promotion-receipts-sealed"
                else row
                for row in criterion_rows
            ]
        return _base_result(
            status="PASS" if passed else "FAIL",
            trace=trace,
            evidence=stage_evidence,
            criteria=criterion_rows,
            summary=(
                "Both candidate methods passed paired blind qualification and were promoted from sealed receipts."
                if passed
                else "At least one candidate did not satisfy the complete paired qualification gate."
            ),
            failure_code=None if passed else "PROFILE_QUALIFICATION_FAILED",
        )


def _auth_path() -> Path:
    value = os.environ.get("RESEARCH_SWARM_GROK_AUTH_PATH")
    if not value:
        raise LiveExecutionError(
            "BLOCKED_PROVIDER_AUTH_REFERENCE",
            "RESEARCH_SWARM_GROK_AUTH_PATH is required; credential bytes are never read here",
        )
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except OSError as exc:
        raise LiveExecutionError(
            "BLOCKED_PROVIDER_AUTH_REFERENCE", "the Grok auth reference is unavailable"
        ) from exc
    if not path.is_file() or _is_reparse(path):
        raise LiveExecutionError(
            "BLOCKED_PROVIDER_AUTH_REFERENCE", "the Grok auth reference is unsafe"
        )
    return path


def _default_provider(context: LiveStageContext) -> GrokCLIProvider:
    """Build an isolated stage-bound provider without mutating global env."""

    from .grok_isolation import prepare_isolated_grok

    attempt_root = _safe_stage_directory(context)
    isolation = prepare_isolated_grok(
        root=attempt_root / "grok-isolation" / "home",
        cwd=attempt_root / "grok-isolation" / "cwd",
        executable=os.environ.get("RESEARCH_SWARM_GROK_EXECUTABLE", "grok"),
        auth_path=_auth_path(),
    )
    return GrokCLIProvider(
        cwd=isolation.cwd,
        isolation_context=isolation,
        artifact_fetcher=HostSourceFetcher(),
        invocation_authorizer=context.invocation_authorizer(),
    )


def _default_capacity_runner(
    context: LiveStageContext,
) -> Callable[[int, Mapping[str, Any]], Mapping[str, Any]]:
    from .capacity_live import create_capacity_runner

    return create_capacity_runner(
        root=context.root,
        provider_factory=lambda _execution_root: _default_provider(context),
    )


def _probe_version(
    executable: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[bool, str]:
    resolved = shutil.which(executable)
    if not resolved:
        return False, "unavailable"
    try:
        completed = runner(
            [resolved, "--version"],
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "unavailable"
    output = (completed.stdout or completed.stderr or "").strip().splitlines()
    version = output[0][:500] if output else "unavailable"
    return completed.returncode == 0 and version != "unavailable", version


def _offline_judge_preflight(
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, Any]]:
    codex_available, codex_version = _probe_version("codex", runner=runner)
    claude_available, claude_version = _probe_version("claude", runner=runner)
    return [
        {
            "judge_id": "codex-offline-judge",
            "available": codex_available,
            "executable_version": codex_version,
            "requested_model": "provider_default_current",
            "resolved_model": None,
            "resolution_state": "REQUIRED_AT_FIRST_CALL",
            "reasoning_effort": "provider_default",
            "tools": [],
            "web": False,
        },
        {
            "judge_id": "claude-offline-judge",
            "available": claude_available,
            "executable_version": claude_version,
            "requested_model": "fable",
            "resolved_model": None,
            "resolution_state": "REQUIRED_AT_FIRST_CALL",
            "reasoning_effort": "high",
            "tools": [],
            "web": False,
        },
    ]


def create_live_preflight_checker(
    *,
    provider_factory: Callable[[Mapping[str, Any], Mapping[str, Any]], Any] | None = None,
    offline_probe: Callable[[], list[dict[str, Any]]] | None = None,
) -> Callable[[Mapping[str, Any], Mapping[str, Any]], Mapping[str, Any]]:
    """Create the zero-inference campaign checker used by the CLI.

    ``GrokCLIProvider.preflight`` executes only binary/config/model-catalog
    inspection.  The two offline clients are limited to ``--version``.  No
    research prompt or judge package is submitted.
    """

    def checker(
        campaign: Mapping[str, Any], authorization: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        judges = (offline_probe or _offline_judge_preflight)()
        evidence: list[dict[str, Any]] = [
            {"name": "offline-judge-preflight.v1.json", "content": judges}
        ]
        isolation_shape = {
            "clean": False,
            "active_instructions": [],
            "active_hooks": [],
            "active_plugins": [],
            "active_mcps": [],
            "active_lsps": [],
            "active_skills": [],
            "active_agents": [],
        }
        try:
            if provider_factory is not None:
                provider = provider_factory(campaign, authorization)
            else:
                from .grok_isolation import prepare_isolated_grok

                root = Path(str(authorization["archive_root"])).expanduser().resolve()
                authorization_id = str(authorization["authorization_id"])
                slug = hashlib.sha256(authorization_id.encode("utf-8")).hexdigest()[:20]
                base = root / "live-campaigns" / "preflight-work" / slug
                isolation = prepare_isolated_grok(
                    root=base / "home",
                    cwd=base / "cwd",
                    executable=os.environ.get("RESEARCH_SWARM_GROK_EXECUTABLE", "grok"),
                    auth_path=_auth_path(),
                )
                provider = GrokCLIProvider(
                    cwd=isolation.cwd,
                    isolation_context=isolation,
                    artifact_fetcher=HostSourceFetcher(),
                    # Preflight never reaches the invocation boundary.
                    invocation_authorizer=lambda _invocation: {},
                )
            provider_receipt = provider.preflight()
            verify_grok_provider_preflight_receipt(provider_receipt)
            evidence.append(
                {"name": "grok-provider-preflight.v1.json", "content": provider_receipt}
            )
            isolated = provider_receipt.get("isolation")
            clean = isinstance(isolated, Mapping) and isolated.get("status") == "PASS"
            isolation_shape["clean"] = clean
            available = campaign.get("requested_model") in set(
                provider_receipt.get("available_aliases", [])
            )
            judges_available = len(judges) == 2 and all(
                isinstance(row, Mapping) and row.get("available") is True for row in judges
            )
            observed_tools = provider_receipt.get("available_tools")
            observed_tool_names = (
                {
                    name
                    for name in observed_tools
                    if isinstance(name, str) and name.strip()
                }
                if isinstance(observed_tools, list)
                else set()
            )
            web_search_available = "WebSearch" in observed_tool_names
            web_fetch_available = "WebFetch" in observed_tool_names
            reasons = []
            if not judges_available:
                reasons.append("OFFLINE_JUDGE_CLIENT_UNAVAILABLE")
            if not clean:
                reasons.append("GROK_ISOLATION_NOT_CLEAN")
            if not available:
                reasons.append("REQUESTED_MODEL_UNAVAILABLE")
            if not web_search_available or not web_fetch_available:
                reasons.append("PROVIDER_WEB_CAPABILITY_UNVERIFIED")
            return {
                "status": (
                    "PASS"
                    if (
                        clean
                        and available
                        and judges_available
                        and web_search_available
                        and web_fetch_available
                    )
                    else "BLOCKED"
                ),
                "provider_calls": 0,
                "requested_model_available": bool(available),
                "isolation": isolation_shape,
                "web_tools": {
                    "web_search_available": web_search_available,
                    "web_fetch_available": web_fetch_available,
                },
                "offline_judges": judges,
                "evidence_payloads": evidence,
                "reasons": reasons,
            }
        except Exception as exc:
            code = str(getattr(exc, "code", "LIVE_PREFLIGHT_BLOCKED"))
            evidence.append(
                {
                    "name": "grok-provider-preflight-error.v1.json",
                    "content": {"status": "BLOCKED", "code": code},
                }
            )
            return {
                "status": "BLOCKED",
                "provider_calls": 0,
                "requested_model_available": False,
                "isolation": isolation_shape,
                "web_tools": {
                    "web_search_available": False,
                    "web_fetch_available": False,
                },
                "offline_judges": judges,
                "evidence_payloads": evidence,
                "reasons": [code],
            }

    return checker


def create_live_stage_executor(
    stage_id: str,
    *,
    research_driver: ResearchRunDriver | None = None,
    capacity_driver: CapacityDriver | None = None,
    profile_driver: ProfileQualificationDriver | None = None,
) -> LiveStageExecutor:
    """Create a stage-scoped executor without performing any live action."""

    if stage_id not in {"C0", "C1", "CAPACITY", "C2", "PROFILE", "C3"}:
        raise LiveExecutionError("LIVE_STAGE_UNSUPPORTED", stage_id)
    selected_research = research_driver or SynchronousResearchRunDriver(
        provider_builder=_default_provider
    )
    return LiveStageExecutor(
        stage_id=stage_id,
        research=selected_research,
        capacity=capacity_driver
        or CatalogCapacityDriver(runner_builder=_default_capacity_runner),
        profiles=profile_driver
        or FrozenCorpusProfileQualificationDriver(
            research=selected_research, provider_builder=_default_provider
        ),
    )


__all__ = [
    "CatalogCapacityDriver",
    "CapacityDriver",
    "LiveExecutionError",
    "LiveStageExecutor",
    "OfflineProfileJudge",
    "PairedProfileQualificationDriver",
    "ProviderFrozenCorpusAnalyzer",
    "ProfileQualificationDriver",
    "QualificationArmRunner",
    "QualificationResearchArmRunner",
    "ResearchFrozenCorpusAcquirer",
    "ResearchRunDriver",
    "SynchronousResearchRunDriver",
    "FrozenCorpusProfileQualificationDriver",
    "UnconfiguredProfileQualificationDriver",
    "create_live_preflight_checker",
    "create_live_stage_executor",
]
