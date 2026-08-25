from __future__ import annotations

from copy import deepcopy

import pytest

from research_swarm.utility_evaluation import (
    UtilityEvaluationError,
    evaluate_adaptive_utility,
)


def arm(*, route: str = "SINGLE", attempts: int = 1) -> dict[str, object]:
    return {
        "question_sha256": "1" * 64,
        "corpus_sha256": "2" * 64,
        "tool_contract_sha256": "3" * 64,
        "envelope_sha256": "4" * 64,
        "requested_model": "grok-4.6",
        "resolved_model": "grok-4.6",
        "observed_backend_model": "grok-4.6-build",
        "route": route,
        "attempt_count": attempts,
        "critical_unsupported_count": 0,
        "coverage_score": 1.0,
        "evidence_fidelity_score": 1.0,
        "sealed": True,
        "trace_valid": True,
        "web_observability_comparable": True,
    }


def comparisons() -> list[dict[str, object]]:
    output = []
    for category, prefix in (
        ("SIMPLE", "simple"),
        ("SOCIAL_BATCH", "social"),
        ("PANEL_SCIENCE", "panel"),
    ):
        for index in (1, 2):
            output.append(
                {
                    "workload_id": f"{prefix}-{index}",
                    "workload_class": category,
                    "baseline": arm(),
                    "treatment": arm(
                        route=(
                            "SINGLE"
                            if category == "SIMPLE"
                            else "HOMOGENEOUS_BATCHES"
                            if category == "SOCIAL_BATCH"
                            else "ADAPTIVE_PROFESSIONAL_PANEL"
                        ),
                        attempts=1 if category == "SIMPLE" else 2,
                    ),
                }
            )
    return output


def judges(values: list[dict[str, object]]) -> list[dict[str, object]]:
    winners = {
        row["workload_id"]: (
            "TIE" if row["workload_class"] == "SIMPLE" else "TREATMENT"
        )
        for row in values
    }
    return [
        {"judge_id": "codex", "web_used": False, "tools_used": [], "winners": dict(winners)},
        {"judge_id": "claude", "web_used": False, "tools_used": [], "winners": dict(winners)},
    ]


def test_rollout_requires_simple_single_three_complex_wins_and_no_regression() -> None:
    values = comparisons()
    decision = evaluate_adaptive_utility(values, judges(values))
    assert decision["decision"] == "USEFUL"
    assert decision["simple_single_retained"] is True
    assert decision["complex_treatment_wins"] == 4

    regression = deepcopy(values)
    regression[2]["treatment"]["coverage_score"] = 0.5
    decision = evaluate_adaptive_utility(regression, judges(regression))
    assert decision["decision"] == "NOT_USEFUL"
    assert decision["regressions"] == ["social-1:coverage"]


def test_noncomparable_or_judge_disagreement_never_enables_auto() -> None:
    values = comparisons()
    values[0]["treatment"]["web_observability_comparable"] = False
    with pytest.raises(UtilityEvaluationError, match="web-observability drift"):
        evaluate_adaptive_utility(values, judges(values))

    values = comparisons()
    disagree = judges(values)
    disagree[1]["winners"]["panel-2"] = "BASELINE"
    assert evaluate_adaptive_utility(values, disagree)["decision"] == "NO_DECISION"
