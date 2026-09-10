"""Execution bridge for the sealed U3 live campaign.

The campaign store owns authorization, ordering, idempotency and the terminal
stage receipt.  This module owns only execution and deterministic read-back of
the resulting archives.  All expensive boundaries are injectable so the
complete campaign can be rehearsed without a provider or a network.

Live Grok processes receive :class:`LiveCampaignAttemptAuthorizer` directly;
the process-wide environment is never used as an authorization transport.
This matters for capacity work, which can use multiple threads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Protocol

from .archive import RunArchive, atomic_write, canonical_json, sha256_bytes
from .catalog import Catalog
from .host_fetch import HostSourceFetcher
from .live_campaign import LiveStageContext
from .provider import (
    EXPECTED_BACKEND_MODEL,
    REQUESTED_MODEL,
    WEB_TOOLS,
    GrokCLIProvider,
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
            "decision_reason": "Fixture-only method for legacy stages without roster pins.",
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
                "mission": snapshot["mission"],
                "focus": f"Execute sealed stage {stage_id}.",
                "starter_queries": [f"controlled {stage_id} query"],
                "lens_origin": "registry",
                "sharpened": True,
            }
        ],
        selection_reason=(
            "Legacy sealed campaign stage omitted roster; controlled CLIENT_SELECTED "
            "fixture preserves ROSTER_REQUIRED at public start_research."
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


def _semantic_sha(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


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
) -> LiveStageExecutor:
    """Create a stage-scoped executor without performing any live action."""

    if stage_id not in {"C0", "C1", "CAPACITY", "C2", "C3"}:
        raise LiveExecutionError("LIVE_STAGE_UNSUPPORTED", stage_id)
    selected_research = research_driver or SynchronousResearchRunDriver(
        provider_builder=_default_provider
    )
    return LiveStageExecutor(
        stage_id=stage_id,
        research=selected_research,
        capacity=capacity_driver
        or CatalogCapacityDriver(runner_builder=_default_capacity_runner),
    )


__all__ = [
    "CatalogCapacityDriver",
    "CapacityDriver",
    "LiveExecutionError",
    "LiveStageExecutor",
    "ResearchRunDriver",
    "SynchronousResearchRunDriver",
    "create_live_preflight_checker",
    "create_live_stage_executor",
]
