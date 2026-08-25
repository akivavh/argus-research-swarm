from __future__ import annotations

from copy import deepcopy

import pytest

from research_swarm.archive import canonical_json
from research_swarm.builtin_profiles import (
    builtin_qualification_pack,
    builtin_specialist_candidates,
)
from research_swarm.profile_evaluation import (
    ProfileEvaluationError,
    adjudicate_qualification,
    build_blind_package,
)


def sha(value: object) -> str:
    import hashlib

    return hashlib.sha256(canonical_json(value)).hexdigest()


HOST_GATES = {
    "citation_fidelity": True,
    "critical_claim_support": True,
    "social_authority": True,
    "scope_control": True,
    "provenance_license": True,
    "trace_model_binding": True,
}


def arms(profile_id: str) -> list[dict[str, object]]:
    pack = builtin_qualification_pack(profile_id)
    output = []
    for index, workload in enumerate(pack["workloads"], start=1):
        for arm in ("BASELINE", "TREATMENT"):
            projection = {
                "summary": f"neutral projection {index}",
                "claims": [],
                "evidence": [],
                "gaps": [],
            }
            output.append(
                {
                    "workload_id": workload["workload_id"],
                    "arm": arm,
                    "run_id": f"run-{index}-{arm.lower()}",
                    "session_id": f"session-{index}-{arm.lower()}",
                    "model": "grok-4.6",
                    "backend_model": "grok-4.6-build",
                    "tool_contract_sha256": "1" * 64,
                    "corpus_sha256": "2" * 64,
                    "sealed_projection": projection,
                    "sealed_projection_sha256": sha(projection),
                }
            )
    return output


def judge(package: dict[str, object], judge_id: str, winners: list[str]) -> dict[str, object]:
    rows = []
    for workload_id, winner in zip(package["workload_ids"], winners, strict=True):
        rows.append(
            {
                "workload_id": workload_id,
                "winner": winner,
                "material_contributions": (
                    ["Detected a decision-changing limitation."] if winner != "TIE" else []
                ),
                "critical_unsupported_claims": [],
                "reason": "Bound assessment.",
            }
        )
    return {
        "schema_version": "specialist-profile-blind-judge.v1",
        "judge_id": judge_id,
        "package_sha256": package["package_sha256"],
        "tools_used": [],
        "web_used": False,
        "rows": rows,
    }


def test_two_blind_judges_can_qualify_without_exposing_arm_identity() -> None:
    candidate = builtin_specialist_candidates()[0]
    pack = builtin_qualification_pack(candidate["profile_id"])
    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=pack,
        arm_runs=arms(candidate["profile_id"]),
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
    )
    assert "TREATMENT" not in str(package)
    first = judge(package, "codex", ["X", "X", "TIE"])
    second = judge(package, "claude", ["X", "X", "TIE"])
    decision = adjudicate_qualification(
        package=package,
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
        judges=[first, second],
        host_hard_gates=HOST_GATES,
    )
    assert decision["decision"] == "QUALIFY"
    assert decision["treatment_wins"] == 2
    assert decision["baseline_wins"] == 0


def test_independent_judge_wording_may_differ_but_decision_projection_must_match() -> None:
    candidate = builtin_specialist_candidates()[0]
    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=builtin_qualification_pack(candidate["profile_id"]),
        arm_runs=arms(candidate["profile_id"]),
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
    )
    first = judge(package, "codex", ["X", "X", "TIE"])
    second = judge(package, "claude", ["X", "X", "TIE"])
    for row in second["rows"]:
        row["reason"] = "Independent wording from the second evaluator."
        if row["winner"] != "TIE":
            row["material_contributions"] = [
                "A differently worded but still material contribution."
            ]
    decision = adjudicate_qualification(
        package=package,
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
        judges=[first, second],
        host_hard_gates=HOST_GATES,
    )
    assert decision["decision"] == "QUALIFY"

    failed_host_gate = {**HOST_GATES, "citation_fidelity": False}
    assert adjudicate_qualification(
        package=package,
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
        judges=[first, second],
        host_hard_gates=failed_host_gate,
    )["decision"] == "KEEP_CANDIDATE"


def test_disagreement_or_regression_never_promotes() -> None:
    candidate = builtin_specialist_candidates()[1]
    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=builtin_qualification_pack(candidate["profile_id"]),
        arm_runs=arms(candidate["profile_id"]),
        mapping={"BASELINE": "X", "TREATMENT": "Y"},
    )
    first = judge(package, "codex", ["Y", "Y", "TIE"])
    second = judge(package, "claude", ["Y", "TIE", "TIE"])
    assert adjudicate_qualification(
        package=package,
        mapping={"BASELINE": "X", "TREATMENT": "Y"},
        judges=[first, second],
        host_hard_gates=HOST_GATES,
    )["decision"] == "NO_DECISION"

    regressed = judge(package, "claude", ["Y", "Y", "X"])
    assert adjudicate_qualification(
        package=package,
        mapping={"BASELINE": "X", "TREATMENT": "Y"},
        judges=[regressed, deepcopy(regressed) | {"judge_id": "codex"}],
        host_hard_gates=HOST_GATES,
    )["decision"] == "KEEP_CANDIDATE"


def test_pairing_model_corpus_and_offline_judges_are_fail_closed() -> None:
    candidate = builtin_specialist_candidates()[0]
    pack = builtin_qualification_pack(candidate["profile_id"])
    values = arms(candidate["profile_id"])
    values[1]["corpus_sha256"] = "3" * 64
    with pytest.raises(ProfileEvaluationError, match="changed corpus_sha256"):
        build_blind_package(
            profile_id=candidate["profile_id"],
            pack=pack,
            arm_runs=values,
            mapping={"BASELINE": "X", "TREATMENT": "Y"},
        )

    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=pack,
        arm_runs=arms(candidate["profile_id"]),
        mapping={"BASELINE": "X", "TREATMENT": "Y"},
    )
    online = judge(package, "claude", ["Y", "Y", "TIE"])
    online["web_used"] = True
    with pytest.raises(ProfileEvaluationError, match="blind and offline"):
        adjudicate_qualification(
            package=package,
            mapping={"BASELINE": "X", "TREATMENT": "Y"},
            judges=[online, judge(package, "codex", ["Y", "Y", "TIE"])],
            host_hard_gates=HOST_GATES,
        )


def test_judges_cannot_self_assert_missing_host_evidence() -> None:
    candidate = builtin_specialist_candidates()[0]
    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=builtin_qualification_pack(candidate["profile_id"]),
        arm_runs=arms(candidate["profile_id"]),
        mapping={"BASELINE": "Y", "TREATMENT": "X"},
    )
    judges = [
        judge(package, "codex", ["X", "X", "TIE"]),
        judge(package, "claude", ["X", "X", "TIE"]),
    ]
    with pytest.raises(ProfileEvaluationError, match="host hard gate"):
        adjudicate_qualification(
            package=package,
            mapping={"BASELINE": "Y", "TREATMENT": "X"},
            judges=judges,
            host_hard_gates={},
        )


@pytest.mark.parametrize(
    "leak",
    [
        {"profile_id": "evidence-study-design-reviewer"},
        {"nested": {"arm": "X"}},
        {"identity": "evidence-study-design-reviewer"},
    ],
)
def test_blind_package_rejects_profile_or_arm_identity_leaks(
    leak: dict[str, object],
) -> None:
    candidate = builtin_specialist_candidates()[0]
    values = arms(candidate["profile_id"])
    values[0]["sealed_projection"] = leak
    values[0]["sealed_projection_sha256"] = sha(leak)
    with pytest.raises(ProfileEvaluationError, match="blind projection exposes"):
        build_blind_package(
            profile_id=candidate["profile_id"],
            pack=builtin_qualification_pack(candidate["profile_id"]),
            arm_runs=values,
            mapping={"BASELINE": "X", "TREATMENT": "Y"},
        )


def test_blind_package_allows_treatment_word_inside_scientific_prose() -> None:
    candidate = builtin_specialist_candidates()[0]
    values = arms(candidate["profile_id"])
    projection = {"assessment": "The treatment effect remains uncertain."}
    values[0]["sealed_projection"] = projection
    values[0]["sealed_projection_sha256"] = sha(projection)
    package = build_blind_package(
        profile_id=candidate["profile_id"],
        pack=builtin_qualification_pack(candidate["profile_id"]),
        arm_runs=values,
        mapping={"BASELINE": "X", "TREATMENT": "Y"},
    )
    assert package["entries"][0]["projection"] == projection
