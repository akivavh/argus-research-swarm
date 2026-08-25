"""Fail-closed adjudication for live specialist qualification campaigns.

The evaluator is deliberately separate from the profile registry.  The
registry proves that a promotion references a sealed artifact; this module
proves that the artifact represents paired, same-contract runs and two
independent blinded judgments.  It performs no provider calls itself.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Mapping, Sequence

from .archive import canonical_json
from .provider import EXPECTED_BACKEND_MODEL, REQUESTED_MODEL


class ProfileEvaluationError(RuntimeError):
    """Qualification evidence is incomplete, incomparable or self-asserted."""


_HARD_GATES = (
    "citation_fidelity",
    "critical_claim_support",
    "social_authority",
    "scope_control",
    "provenance_license",
    "trace_model_binding",
)
_ARMS = frozenset({"X", "Y"})
_WINNERS = frozenset({"X", "Y", "TIE"})
PROFILE_QUALIFICATION_EXECUTION_CONTRACT = {
    "version": "profile-qualification-execution.v1",
    "reasoning_effort": "provider_default",
    "subagents": False,
    "acquisition": {
        "tool_contract": "WEB",
        "allowed_tools": ["WebSearch", "WebFetch"],
        "topic_count": 3,
        "calls_per_topic": 1,
        "retained_utf8_corpus_required": True,
    },
    "analysis": {
        "tool_contract": "NONE",
        "allowed_tools": [],
        "arm_count": 12,
        "calls_per_arm": 1,
        "frozen_corpus_required": True,
        "same_bytes_within_pair": True,
    },
}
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


def _sha(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _require_sha(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(
        char not in "0123456789abcdef" for char in value
    ):
        raise ProfileEvaluationError(f"{label} must be lowercase SHA-256")
    return value


def _validate_blind_projection(value: Any, *, profile_id: str) -> None:
    """Reject arm/profile identity while preserving ordinary scientific prose."""

    identity = profile_id.casefold()

    def visit(node: Any) -> None:
        if isinstance(node, Mapping):
            for raw_key, child in node.items():
                key = str(raw_key).casefold()
                if key in _BLIND_FORBIDDEN_KEYS or key.startswith("baseline_") or key.startswith(
                    "treatment_"
                ):
                    raise ProfileEvaluationError(
                        f"blind projection exposes forbidden identity field {raw_key!r}"
                    )
                visit(child)
            return
        if isinstance(node, list):
            for child in node:
                visit(child)
            return
        if isinstance(node, str):
            normalized = node.casefold().strip()
            if normalized in {"baseline", "treatment", "baseline_arm", "treatment_arm"}:
                raise ProfileEvaluationError("blind projection exposes an exact arm label")
            if identity in normalized:
                raise ProfileEvaluationError("blind projection exposes profile identity")

    visit(value)


def validate_qualification_pack(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the three-workload held-out pack used for one candidate."""

    required = {"schema_version", "pack_id", "version", "workloads"}
    if not isinstance(value, Mapping) or set(value) != required:
        raise ProfileEvaluationError("qualification pack has an invalid shape")
    pack = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    if pack["schema_version"] != "specialist-profile-benchmark-pack.v1":
        raise ProfileEvaluationError("qualification pack schema_version is invalid")
    if not all(isinstance(pack[name], str) and pack[name].strip() for name in ("pack_id", "version")):
        raise ProfileEvaluationError("qualification pack identity is required")
    workloads = pack["workloads"]
    fields = {"workload_id", "question", "deliverable", "capability", "objective"}
    if not isinstance(workloads, list) or len(workloads) != 3:
        raise ProfileEvaluationError("qualification requires exactly three held-out workloads")
    if any(
        not isinstance(row, dict)
        or set(row) != fields
        or any(not isinstance(row[name], str) or not row[name].strip() for name in fields)
        for row in workloads
    ):
        raise ProfileEvaluationError("qualification workload has an invalid shape")
    ids = [row["workload_id"] for row in workloads]
    if len(set(ids)) != 3:
        raise ProfileEvaluationError("qualification workload_ids must be unique")
    capabilities = {row["capability"] for row in workloads}
    if len(capabilities) != 1:
        raise ProfileEvaluationError("one qualification pack must test one capability")
    return pack


def build_blind_package(
    *,
    profile_id: str,
    pack: Mapping[str, Any],
    arm_runs: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, str],
) -> dict[str, Any]:
    """Bind six sealed arm projections into a neutral X/Y judge package.

    ``mapping`` is supplied by the campaign coordinator and must be kept in a
    separately sealed artifact.  It maps ``BASELINE`` and ``TREATMENT`` to X/Y.
    """

    normalized_pack = validate_qualification_pack(pack)
    if not isinstance(profile_id, str) or not profile_id.strip():
        raise ProfileEvaluationError("profile_id is required")
    if set(mapping) != {"BASELINE", "TREATMENT"} or set(mapping.values()) != _ARMS:
        raise ProfileEvaluationError("blind mapping must be a BASELINE/TREATMENT bijection")
    expected_workloads = [row["workload_id"] for row in normalized_pack["workloads"]]
    if len(arm_runs) != 6:
        raise ProfileEvaluationError("qualification requires exactly six arm runs")

    indexed: dict[tuple[str, str], dict[str, Any]] = {}
    sessions: set[str] = set()
    for raw in arm_runs:
        required = {
            "workload_id",
            "arm",
            "run_id",
            "session_id",
            "model",
            "backend_model",
            "tool_contract_sha256",
            "corpus_sha256",
            "sealed_projection",
            "sealed_projection_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != required:
            raise ProfileEvaluationError("qualification arm run has an invalid shape")
        row = deepcopy(dict(raw))
        workload_id, arm = row["workload_id"], row["arm"]
        if workload_id not in expected_workloads or arm not in {"BASELINE", "TREATMENT"}:
            raise ProfileEvaluationError("qualification arm identity is invalid")
        key = (workload_id, arm)
        if key in indexed:
            raise ProfileEvaluationError("duplicate qualification arm run")
        if row["model"] != REQUESTED_MODEL or row["backend_model"] != EXPECTED_BACKEND_MODEL:
            raise ProfileEvaluationError("qualification arm model binding is invalid")
        for name in ("tool_contract_sha256", "corpus_sha256", "sealed_projection_sha256"):
            _require_sha(row[name], f"arm.{name}")
        if _sha(row["sealed_projection"]) != row["sealed_projection_sha256"]:
            raise ProfileEvaluationError("qualification arm projection hash mismatch")
        _validate_blind_projection(row["sealed_projection"], profile_id=profile_id)
        if not isinstance(row["run_id"], str) or not row["run_id"].strip():
            raise ProfileEvaluationError("qualification arm run_id is required")
        if not isinstance(row["session_id"], str) or not row["session_id"].strip():
            raise ProfileEvaluationError("qualification arm session_id is required")
        if row["session_id"] in sessions:
            raise ProfileEvaluationError("qualification physical sessions must be distinct")
        sessions.add(row["session_id"])
        indexed[key] = row

    entries: list[dict[str, Any]] = []
    for workload in normalized_pack["workloads"]:
        workload_id = workload["workload_id"]
        baseline = indexed.get((workload_id, "BASELINE"))
        treatment = indexed.get((workload_id, "TREATMENT"))
        if baseline is None or treatment is None:
            raise ProfileEvaluationError(f"qualification pair is incomplete: {workload_id}")
        for field in ("tool_contract_sha256", "corpus_sha256"):
            if baseline[field] != treatment[field]:
                raise ProfileEvaluationError(
                    f"qualification pair {workload_id} changed {field}"
                )
        for logical, row in (("BASELINE", baseline), ("TREATMENT", treatment)):
            entries.append(
                {
                    "workload_id": workload_id,
                    "blind_arm": mapping[logical],
                    "projection": deepcopy(row["sealed_projection"]),
                    "projection_sha256": row["sealed_projection_sha256"],
                }
            )
    package = {
        "schema_version": "specialist-profile-blind-package.v1",
        "profile_id_sha256": hashlib.sha256(profile_id.encode("utf-8")).hexdigest(),
        "benchmark_pack_sha256": _sha(normalized_pack),
        "workload_ids": expected_workloads,
        "entries": entries,
    }
    package["package_sha256"] = _sha(package)
    return package


def _validate_judge(
    value: Mapping[str, Any], *, package: Mapping[str, Any]
) -> dict[str, Any]:
    required = {
        "schema_version",
        "judge_id",
        "package_sha256",
        "tools_used",
        "web_used",
        "rows",
    }
    if not isinstance(value, Mapping) or set(value) != required:
        raise ProfileEvaluationError("qualification judge result has an invalid shape")
    result = deepcopy(dict(value))
    if result["schema_version"] != "specialist-profile-blind-judge.v1":
        raise ProfileEvaluationError("qualification judge schema_version is invalid")
    if not isinstance(result["judge_id"], str) or not result["judge_id"].strip():
        raise ProfileEvaluationError("qualification judge_id is required")
    if result["package_sha256"] != package["package_sha256"]:
        raise ProfileEvaluationError("qualification judge package binding mismatch")
    if result["tools_used"] != [] or result["web_used"] is not False:
        raise ProfileEvaluationError("qualification judges must be blind and offline")
    rows = result["rows"]
    if not isinstance(rows, list) or len(rows) != 3:
        raise ProfileEvaluationError("qualification judge must score exactly three workloads")
    workload_ids = package["workload_ids"]
    seen: set[str] = set()
    for row in rows:
        expected = {
            "workload_id",
            "winner",
            "material_contributions",
            "critical_unsupported_claims",
            "reason",
        }
        if not isinstance(row, Mapping) or set(row) != expected:
            raise ProfileEvaluationError("qualification judge row has an invalid shape")
        workload_id = row["workload_id"]
        if workload_id not in workload_ids or workload_id in seen:
            raise ProfileEvaluationError("qualification judge workload identity is invalid")
        seen.add(workload_id)
        if row["winner"] not in _WINNERS:
            raise ProfileEvaluationError("qualification judge winner is invalid")
        for name in ("material_contributions", "critical_unsupported_claims"):
            values = row[name]
            if not isinstance(values, list) or any(
                not isinstance(item, str) or not item.strip() for item in values
            ):
                raise ProfileEvaluationError(f"qualification judge {name} is invalid")
        if not isinstance(row["reason"], str) or not row["reason"].strip():
            raise ProfileEvaluationError("qualification judge reason is required")
    if seen != set(workload_ids):
        raise ProfileEvaluationError("qualification judge omitted a workload")
    result["rows"] = sorted(rows, key=lambda row: workload_ids.index(row["workload_id"]))
    return result


def adjudicate_qualification(
    *,
    package: Mapping[str, Any],
    mapping: Mapping[str, str],
    judges: Sequence[Mapping[str, Any]],
    host_hard_gates: Mapping[str, bool],
) -> dict[str, Any]:
    """Combine blind semantic ranking with independently proven host gates.

    Judges cannot observe process traces, retained bytes, profile provenance or
    tool isolation.  They therefore rank only the neutral X/Y projections.  A
    caller must separately supply every deterministic gate; missing or malformed
    host evidence fails closed before consensus is considered.
    """

    if package.get("package_sha256") != _sha(
        {key: value for key, value in package.items() if key != "package_sha256"}
    ):
        raise ProfileEvaluationError("blind package hash mismatch")
    if set(mapping) != {"BASELINE", "TREATMENT"} or set(mapping.values()) != _ARMS:
        raise ProfileEvaluationError("blind mapping is invalid")
    if len(judges) != 2:
        raise ProfileEvaluationError("qualification requires exactly two blind judges")
    if (
        not isinstance(host_hard_gates, Mapping)
        or set(host_hard_gates) != set(_HARD_GATES)
        or any(type(host_hard_gates[name]) is not bool for name in _HARD_GATES)
    ):
        raise ProfileEvaluationError(
            "qualification requires every independently computed host hard gate"
        )
    normalized = [_validate_judge(value, package=package) for value in judges]
    if normalized[0]["judge_id"] == normalized[1]["judge_id"]:
        raise ProfileEvaluationError("qualification judges must have distinct identities")
    # Independent judges are not expected to emit byte-identical prose.  The
    # consensus boundary is the semantic decision only: workload and blind
    # winner.  Reasons and the wording of material
    # contributions remain independently archived; unsupported-claim and
    # materiality checks below use the conservative union across both judges.
    decision_projections = [
        [
            {
                "workload_id": row["workload_id"],
                "winner": row["winner"],
            }
            for row in result["rows"]
        ]
        for result in normalized
    ]
    if decision_projections[0] != decision_projections[1]:
        return {
            "schema_version": "specialist-profile-qualification-decision.v1",
            "decision": "NO_DECISION",
            "reason": "The two blind judges disagreed; no promotion is allowed.",
            "treatment_wins": 0,
            "baseline_wins": 0,
            "ties": 0,
            "hard_gates": {name: False for name in _HARD_GATES},
        }

    inverse = {blind: logical for logical, blind in mapping.items()}
    rows = normalized[0]["rows"]
    logical_winners = [
        "TIE" if row["winner"] == "TIE" else inverse[row["winner"]] for row in rows
    ]
    treatment_wins = logical_winners.count("TREATMENT")
    baseline_wins = logical_winners.count("BASELINE")
    ties = logical_winners.count("TIE")
    gates = {name: bool(host_hard_gates[name]) for name in _HARD_GATES}
    no_critical = all(
        not row["critical_unsupported_claims"]
        for result in normalized
        for row in result["rows"]
    )
    material_treatment = all(
        bool(result["rows"][index]["material_contributions"])
        for result in normalized
        for index, winner in enumerate(logical_winners)
        if winner == "TREATMENT"
    )
    qualify = (
        treatment_wins >= 2
        and baseline_wins == 0
        and all(gates.values())
        and no_critical
        and material_treatment
    )
    return {
        "schema_version": "specialist-profile-qualification-decision.v1",
        "decision": "QUALIFY" if qualify else "KEEP_CANDIDATE",
        "reason": (
            "Treatment won at least two workloads, regressed on none, cleared every hard gate "
            "and contributed material decision-changing evidence."
            if qualify
            else "The candidate did not satisfy the complete professional qualification gate."
        ),
        "treatment_wins": treatment_wins,
        "baseline_wins": baseline_wins,
        "ties": ties,
        "hard_gates": gates,
    }


__all__ = [
    "ProfileEvaluationError",
    "PROFILE_QUALIFICATION_EXECUTION_CONTRACT",
    "adjudicate_qualification",
    "build_blind_package",
    "validate_qualification_pack",
]
