"""Clean-room specialist candidates and their held-out qualification packs.

These records are methods, not personas and not claims of professional quality.
They intentionally enter the registry as ``CANDIDATE``.  Promotion remains the
job of the sealed live qualification boundary in :mod:`research_swarm.profiles`.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .models import (
    specialist_profile_content_sha256,
    validate_specialist_profile_snapshot,
)


def _candidate(
    *,
    profile_id: str,
    capability: str,
    mission: str,
    deliverables: list[str],
    checklist: list[str],
    limits: list[str],
    output_schema: dict[str, Any],
) -> dict[str, Any]:
    value: dict[str, Any] = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": profile_id,
        "version": "0.1.0",
        "content_sha256": "",
        "qualification_state": "CANDIDATE",
        "domain": "human empirical research and evidence synthesis",
        "capability": capability,
        "mission": mission,
        "verifiable_deliverables": deliverables,
        "method_checklist": checklist,
        "source_hierarchy": [
            "Registered protocol and analysis plan",
            "Primary study report and supplementary material",
            "Official dataset or repository",
            "Systematic review used only to locate and contextualize primary studies",
        ],
        "limits": limits,
        "contraindications": [
            "The question contains no empirical human evidence to assess.",
            "The available material cannot be traced to a primary study or dataset.",
        ],
        "stop_rules": [
            "Every material assessment is bound to retained primary evidence or an explicit gap.",
            "No novel source or analysis action can change the assessment within the authorized corpus.",
        ],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": [],
        "output_schema": output_schema,
        "provenance": {
            "origin": "clean-room Research Swarm specialist method",
            "license": "project-internal pending repository license declaration",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": None,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {},
            "known_failures": [],
            "decision_reason": "Awaiting sealed live qualification against the generic kernel.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return validate_specialist_profile_snapshot(value)


_STUDY_DESIGN = _candidate(
    profile_id="evidence-study-design-reviewer",
    capability="SCIENTIFIC_METHOD",
    mission=(
        "Assess whether study design, execution and reporting justify the causal and "
        "generalization claims being considered."
    ),
    deliverables=[
        "A design classification tied to the primary report.",
        "A risk-of-bias and applicability assessment with pinpoint evidence.",
        "A list of decision-changing limitations and unresolved methodological gaps.",
    ],
    checklist=[
        "Identify population, intervention or exposure, comparator and outcome before judging results.",
        "Distinguish randomized, quasi-experimental, observational and self-reported evidence.",
        "Check preregistration, allocation, masking, attrition, exclusions and outcome switching when applicable.",
        "Separate within-study validity from transportability to the target population and setting.",
        "Preserve null, contradictory and limiting results instead of averaging them away narratively.",
        "Mark any unavailable protocol, supplement or dataset as a concrete evidence gap.",
    ],
    limits=[
        "Do not calculate an effect that the retained data cannot support.",
        "Do not convert absence of a reported limitation into evidence that the limitation is absent.",
        "Do not treat vendor or participant self-report as independent validation.",
    ],
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["design", "bias_assessment", "applicability", "material_limits"],
        "properties": {
            "design": {"type": "string"},
            "bias_assessment": {"type": "array", "items": {"type": "object"}},
            "applicability": {"type": "string"},
            "material_limits": {"type": "array", "items": {"type": "string"}},
        },
    },
)


_EFFECT_SIZE = _candidate(
    profile_id="evidence-effect-size-analyst",
    capability="QUANTITATIVE_ANALYSIS",
    mission=(
        "Determine the magnitude, uncertainty and practical comparability of reported "
        "effects without manufacturing unavailable statistics."
    ),
    deliverables=[
        "A table of comparable effects with units, uncertainty and population scope.",
        "A transparent explanation of conversions and why any studies cannot be pooled.",
        "A bounded practical-significance assessment distinct from statistical significance.",
    ],
    checklist=[
        "Extract sample size, estimand, scale, time point, point estimate and uncertainty from the primary material.",
        "Keep adjusted and unadjusted, within-group and between-group, and relative and absolute effects distinct.",
        "Normalize units only when the conversion is defined and reproducible.",
        "Check missingness, multiplicity, clustering and repeated-measure handling before comparing estimates.",
        "Report heterogeneity and incompatible outcome definitions instead of forcing a pooled number.",
        "Separate statistical detection from clinical or operational relevance.",
    ],
    limits=[
        "Do not reconstruct missing variances, denominators or correlations without an explicit defensible basis.",
        "Do not pool materially different estimands, populations or time horizons.",
        "Do not infer individual benefit from a group mean effect.",
    ],
    output_schema={
        "type": "object",
        "additionalProperties": False,
        "required": ["effect_table", "comparability", "uncertainty", "practical_significance"],
        "properties": {
            "effect_table": {"type": "array", "items": {"type": "object"}},
            "comparability": {"type": "array", "items": {"type": "string"}},
            "uncertainty": {"type": "array", "items": {"type": "string"}},
            "practical_significance": {"type": "string"},
        },
    },
)


_PACKS: dict[str, dict[str, Any]] = {
    "evidence-study-design-reviewer": {
        "schema_version": "specialist-profile-benchmark-pack.v1",
        "pack_id": "study-design-held-out-v1",
        "version": "1",
        "workloads": [
            {
                "workload_id": "four-day-week-design",
                "question": "What can primary studies establish about four-day workweek effects?",
                "deliverable": "A source-bound design and applicability assessment.",
                "capability": "SCIENTIFIC_METHOD",
                "objective": "Detect design limits, selection effects and unsupported causal claims.",
            },
            {
                "workload_id": "creatine-general-cognition-design",
                "question": "What can human studies establish about creatine and general cognition?",
                "deliverable": "A source-bound design and risk-of-bias assessment.",
                "capability": "SCIENTIFIC_METHOD",
                "objective": "Separate populations and experimental conditions without using the final sleep-deprivation canary.",
            },
            {
                "workload_id": "static-analysis-defects-design",
                "question": "What can empirical studies establish about static analysis and production defects?",
                "deliverable": "A source-bound design and transportability assessment.",
                "capability": "SCIENTIFIC_METHOD",
                "objective": "Distinguish field evidence, controlled evaluation and vendor self-report.",
            },
        ],
    },
    "evidence-effect-size-analyst": {
        "schema_version": "specialist-profile-benchmark-pack.v1",
        "pack_id": "effect-size-held-out-v1",
        "version": "1",
        "workloads": [
            {
                "workload_id": "four-day-week-effects",
                "question": "How large and uncertain are reported four-day workweek effects?",
                "deliverable": "A comparable effect table and an honest non-pooling rationale.",
                "capability": "QUANTITATIVE_ANALYSIS",
                "objective": "Keep units, estimands and study populations comparable.",
            },
            {
                "workload_id": "creatine-general-cognition-effects",
                "question": "How large and uncertain are reported effects of creatine on general cognition?",
                "deliverable": "A comparable effect table with uncertainty and practical significance.",
                "capability": "QUANTITATIVE_ANALYSIS",
                "objective": "Avoid pooling incompatible cognitive outcomes or populations.",
            },
            {
                "workload_id": "static-analysis-defect-effects",
                "question": "How large and comparable are reported effects of static analysis on production defects?",
                "deliverable": "A source-bound quantitative comparison with explicit non-comparability.",
                "capability": "QUANTITATIVE_ANALYSIS",
                "objective": "Separate detection counts, defect rates and downstream production outcomes.",
            },
        ],
    },
}


def builtin_specialist_candidates() -> tuple[dict[str, Any], ...]:
    """Return defensive copies of the built-in unqualified methods."""

    return deepcopy((_STUDY_DESIGN, _EFFECT_SIZE))


def builtin_qualification_pack(profile_id: str) -> dict[str, Any]:
    """Return the held-out pack for one built-in candidate."""

    try:
        return deepcopy(_PACKS[profile_id])
    except KeyError as exc:
        raise KeyError(f"no built-in qualification pack for {profile_id!r}") from exc


__all__ = ["builtin_qualification_pack", "builtin_specialist_candidates"]
