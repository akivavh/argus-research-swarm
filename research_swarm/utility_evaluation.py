"""Held-out AUTO_ADAPTIVE versus SINGLE_DIRECT rollout gate."""

from __future__ import annotations

import math
from copy import deepcopy
from typing import Any, Mapping, Sequence


class UtilityEvaluationError(RuntimeError):
    """A utility comparison is incomplete or not causally comparable."""


_CLASSES = ("SIMPLE", "SOCIAL_BATCH", "PANEL_SCIENCE")
_PARITY_FIELDS = (
    "question_sha256",
    "corpus_sha256",
    "tool_contract_sha256",
    "envelope_sha256",
    "requested_model",
    "resolved_model",
    "observed_backend_model",
)


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UtilityEvaluationError(f"{label} must be a number")
    result = float(value)
    if not math.isfinite(result):
        raise UtilityEvaluationError(f"{label} must be finite")
    return result


def evaluate_adaptive_utility(
    comparisons: Sequence[Mapping[str, Any]],
    judge_results: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Apply the owner-approved U4 rollout rule without averaging away failures."""

    if len(comparisons) != 6:
        raise UtilityEvaluationError("utility gate requires exactly six paired workloads")
    normalized = [deepcopy(dict(row)) for row in comparisons]
    expected_pair_fields = {"workload_id", "workload_class", "baseline", "treatment"}
    class_counts = {name: 0 for name in _CLASSES}
    ids: set[str] = set()
    pair_index: dict[str, dict[str, Any]] = {}
    for pair in normalized:
        if set(pair) != expected_pair_fields:
            raise UtilityEvaluationError("utility pair has an invalid shape")
        workload_id = pair["workload_id"]
        workload_class = pair["workload_class"]
        if not isinstance(workload_id, str) or not workload_id.strip() or workload_id in ids:
            raise UtilityEvaluationError("utility workload_id is invalid or duplicated")
        ids.add(workload_id)
        if workload_class not in class_counts:
            raise UtilityEvaluationError("utility workload_class is invalid")
        class_counts[workload_class] += 1
        for arm_name in ("baseline", "treatment"):
            arm = pair[arm_name]
            required = {
                *_PARITY_FIELDS,
                "route",
                "attempt_count",
                "critical_unsupported_count",
                "coverage_score",
                "evidence_fidelity_score",
                "sealed",
                "trace_valid",
                "web_observability_comparable",
            }
            if not isinstance(arm, Mapping) or set(arm) != required:
                raise UtilityEvaluationError(f"utility {arm_name} arm has an invalid shape")
            if arm["requested_model"] != "grok-4.6" or arm["resolved_model"] != "grok-4.6":
                raise UtilityEvaluationError("utility comparison requires exact grok-4.6")
            if arm["observed_backend_model"] != "grok-4.6-build":
                raise UtilityEvaluationError("utility backend model binding is invalid")
            if arm["sealed"] is not True or arm["trace_valid"] is not True:
                raise UtilityEvaluationError("utility arm is not sealed and trace-valid")
            if arm["web_observability_comparable"] is not True:
                raise UtilityEvaluationError("utility pair has material web-observability drift")
            for count_name in ("attempt_count", "critical_unsupported_count"):
                if (
                    isinstance(arm[count_name], bool)
                    or not isinstance(arm[count_name], int)
                    or arm[count_name] < 0
                ):
                    raise UtilityEvaluationError(f"utility {count_name} is invalid")
            for score_name in ("coverage_score", "evidence_fidelity_score"):
                score = _finite_number(arm[score_name], f"utility {score_name}")
                if not 0 <= score <= 1:
                    raise UtilityEvaluationError(f"utility {score_name} must be in [0,1]")
        baseline, treatment = pair["baseline"], pair["treatment"]
        if any(baseline[field] != treatment[field] for field in _PARITY_FIELDS):
            raise UtilityEvaluationError(f"utility pair {workload_id} violates parity")
        if baseline["route"] != "SINGLE":
            raise UtilityEvaluationError("SINGLE_DIRECT baseline must use route SINGLE")
        pair_index[workload_id] = pair
    if class_counts != {name: 2 for name in _CLASSES}:
        raise UtilityEvaluationError("utility pack requires two workloads in each class")

    if len(judge_results) != 2:
        raise UtilityEvaluationError("utility gate requires exactly two blind judges")
    judge_ids: set[str] = set()
    normalized_winners: list[dict[str, str]] = []
    for raw in judge_results:
        if not isinstance(raw, Mapping) or set(raw) != {
            "judge_id",
            "web_used",
            "tools_used",
            "winners",
        }:
            raise UtilityEvaluationError("utility judge result has an invalid shape")
        judge_id = raw["judge_id"]
        if not isinstance(judge_id, str) or not judge_id.strip() or judge_id in judge_ids:
            raise UtilityEvaluationError("utility judge identities must be distinct")
        judge_ids.add(judge_id)
        if raw["web_used"] is not False or raw["tools_used"] != []:
            raise UtilityEvaluationError("utility judges must be blind and offline")
        winners = raw["winners"]
        if not isinstance(winners, Mapping) or set(winners) != ids:
            raise UtilityEvaluationError("utility judge workload coverage is invalid")
        if any(value not in {"BASELINE", "TREATMENT", "TIE"} for value in winners.values()):
            raise UtilityEvaluationError("utility judge winner is invalid")
        normalized_winners.append(dict(winners))

    if normalized_winners[0] != normalized_winners[1]:
        return {
            "schema_version": "adaptive-utility-decision.v1",
            "decision": "NO_DECISION",
            "reason": "Blind judges disagreed.",
            "simple_single_retained": False,
            "complex_treatment_wins": 0,
            "regressions": [],
        }

    winners = normalized_winners[0]
    regressions: list[str] = []
    simple_single = True
    complex_treatment_wins = 0
    for workload_id, pair in pair_index.items():
        baseline, treatment = pair["baseline"], pair["treatment"]
        if treatment["critical_unsupported_count"]:
            regressions.append(f"{workload_id}:critical_unsupported")
        if treatment["coverage_score"] < baseline["coverage_score"]:
            regressions.append(f"{workload_id}:coverage")
        if treatment["evidence_fidelity_score"] < baseline["evidence_fidelity_score"]:
            regressions.append(f"{workload_id}:evidence_fidelity")
        if pair["workload_class"] == "SIMPLE":
            if treatment["route"] != "SINGLE" or treatment["attempt_count"] > baseline["attempt_count"]:
                simple_single = False
        elif winners[workload_id] == "TREATMENT":
            complex_treatment_wins += 1

    useful = simple_single and complex_treatment_wins >= 3 and not regressions
    return {
        "schema_version": "adaptive-utility-decision.v1",
        "decision": "USEFUL" if useful else "NOT_USEFUL",
        "reason": (
            "AUTO retained SINGLE for simple work, won at least three complex pairs and introduced no evidence regression."
            if useful
            else "AUTO did not satisfy the complete rollout rule; SINGLE remains the default."
        ),
        "simple_single_retained": simple_single,
        "complex_treatment_wins": complex_treatment_wins,
        "regressions": sorted(regressions),
    }


__all__ = ["UtilityEvaluationError", "evaluate_adaptive_utility"]
