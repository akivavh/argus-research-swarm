"""Issue #120: an explicit zero cap means zero, and the frozen contract budget
block does not fabricate `authorized` from `used`."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.intake import effective_branch_budget, validate_research_request
from scripts.shared_research_contract import ContractValidationError, validate_contract
from tests.test_client_selected_controller import (
    _execute_two_member_panel,
    _librarian_envelope,
    artifact,
    claim,
    output,
    source,
)
from tests.test_dynamic_controller import request
from tests.test_issue_87_contract_compiler import (
    _as_v1_0_0,
    _two_member_clean_result,
)
from tests.test_issue_101_branch_budget import (
    _execute_single,
    _lens_with_proposals,
    _proposal_attempts,
    _script_lens_then_siblings,
)

CONTRACT_V1_1_0 = "shared-research-contract.v1.1.0"
CONTRACT_V1_2_0 = "shared-research-contract.v1.2.0"


def _skip_reasons(result: Any) -> list[str]:
    return [
        event["payload"]["reason"]
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_skipped"
    ]


def test_intake_keeps_zero_at_zero_and_spells_unbounded_as_null() -> None:
    """A zero cap survives intake as zero; `null` is the only way to say no cap."""

    zeros = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "branch_budget": {"max_per_lens": 0, "max_total": 0, "max_waves": 1},
        }
    )
    assert zeros.branch_budget == {
        "max_per_lens": 0,
        "max_total": 0,
        "max_waves": 1,
    }

    unbounded = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "branch_budget": {
                "max_per_lens": None,
                "max_total": None,
                "max_waves": 1,
            },
        }
    )
    assert unbounded.branch_budget == {
        "max_per_lens": None,
        "max_total": None,
        "max_waves": 1,
    }
    assert unbounded.to_dict()["branch_budget"] == unbounded.branch_budget
    assert effective_branch_budget(unbounded.branch_budget) == {
        "max_per_lens": None,
        "max_total": None,
        "max_waves": 1,
    }


def test_zero_cap_inside_an_enabled_budget_plans_nothing(tmp_path: Path) -> None:
    """`max_per_lens`/`max_total` of 0 plan zero branches, not 10**9."""

    payload = validate_research_request(
        {
            **request(mode="AUTO"),
            "branch_budget": {"max_per_lens": 0, "max_total": 0, "max_waves": 1},
        }
    ).to_dict()
    result, provider = _execute_single(
        tmp_path,
        run_id="run-issue120-zero-cap",
        payload=payload,
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    assert result.state == "COMPLETED"
    assert _proposal_attempts(result) == []
    assert len(provider.invocations) == 1
    assert not any(
        event.get("event_type") == "branch_proposal_planned"
        for event in result.journal_events
    )
    assert set(_skip_reasons(result)) == {"over_per_lens"}


def test_null_cap_is_the_explicit_way_to_spell_unbounded(tmp_path: Path) -> None:
    """`null` means no cap on that axis; a sibling numeric cap still binds."""

    sealed = validate_research_request(
        {
            **request(mode="AUTO"),
            "branch_budget": {
                "max_per_lens": None,
                "max_total": 2,
                "max_waves": 1,
            },
        }
    )
    assert sealed.branch_budget == {
        "max_per_lens": None,
        "max_total": 2,
        "max_waves": 1,
    }
    result, provider = _execute_single(
        tmp_path,
        run_id="run-issue120-null-cap",
        payload=sealed.to_dict(),
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    assert result.state == "COMPLETED"
    assert len(_proposal_attempts(result)) == 2
    assert len(provider.invocations) == 3
    assert "over_total" in _skip_reasons(result)


def test_contract_budget_does_not_copy_authorized_from_used(tmp_path: Path) -> None:
    """No authorization ceiling exists yet, so the contract says so instead."""

    result = _two_member_clean_result(tmp_path, suffix="issue120-authorized")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    document = contract.document
    assert document["schema_version"] == CONTRACT_V1_2_0

    attempt_count = len(result.attempts)
    assert attempt_count > 0
    assert document["router_decision"]["budget"]["used"] == attempt_count
    assert document["router_decision"]["budget"]["authorized"] is None
    assert document["audit"]["budget"]["used"] == attempt_count
    assert document["audit"]["budget"]["authorized"] is None
    assert document["lane_exchanges"]
    for lane in document["lane_exchanges"]:
        assert lane["budget"]["authorized"] is None
    for row in document["followups"]:
        assert row["budget"]["authorized"] is None


def _two_member_result_with_followup(tmp_path: Path, *, suffix: str) -> Any:
    """Two-member panel whose librarian emits one actionable worker-gap follow-up."""

    url = f"https://example.test/{suffix}-policy"
    quote = "The official policy names the current pipeline architecture."
    sibling_url = f"https://example.test/{suffix}-sibling"
    sibling_quote = "Sibling paper remains the official policy."
    result, _ = _execute_two_member_panel(
        tmp_path,
        suffix=suffix,
        script={
            "branch:roster:librarian": [
                {
                    "output": output(
                        sources=[
                            source(
                                "official",
                                url,
                                kind="material",
                                authority="primary_publisher",
                                scope="about_the_world",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("policy", "official", quote, quote)],
                        gaps=[
                            {
                                "gap_id": f"gap-{suffix}",
                                "claim_id": None,
                                "source_ids": ["official"],
                                "cause": "Primary body not retained this hop.",
                                "exact_action": "Obtain the missing primary.",
                                "decision_change": "Could change disposition.",
                                "actionable": True,
                            }
                        ],
                    ),
                    "artifacts": [artifact("official", url, quote)],
                    "num_turns": 2,
                }
            ],
            "branch:roster:red-team": [
                _librarian_envelope(
                    sibling_url,
                    sibling_quote,
                    source_id="sibling",
                    claim_id="sibling-claim",
                )
            ],
        },
    )
    return result


def test_followup_budget_authorized_is_null(tmp_path: Path) -> None:
    """The omitted follow-up ceiling is null, like the other three budget blocks.

    A numeric `1` here is fabricated authorization: the follow-up is unused
    (`used: 0`) and no attempt ceiling exists to authorize one hop.
    """

    result = _two_member_result_with_followup(tmp_path, suffix="issue120-followup")
    assert result.followups
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    document = contract.document
    assert document["schema_version"] == CONTRACT_V1_2_0
    assert document["followups"]
    for row in document["followups"]:
        assert row["budget"]["authorized"] is None
        assert row["budget"]["proposed"] == 1
        assert row["budget"]["used"] == 0
    assert document["router_decision"]["budget"]["authorized"] is None
    assert document["audit"]["budget"]["authorized"] is None
    for lane in document["lane_exchanges"]:
        assert lane["budget"]["authorized"] is None
    validate_contract(document, artifact_root=tmp_path, verify_artifacts=False)

    v110 = _as_v1_1_0(document)
    for row in v110["followups"]:
        assert row["budget"]["authorized"] == row["budget"]["used"]
    validate_contract(v110, artifact_root=tmp_path, verify_artifacts=False)

    v100 = _as_v1_0_0(document)
    for row in v100["followups"]:
        assert row["budget"]["authorized"] == row["budget"]["used"]
    for row in document["followups"]:
        assert row["budget"]["authorized"] is None


def test_declared_authorization_ceiling_can_fail_the_validator(tmp_path: Path) -> None:
    """`used <= authorized` is enforced whenever a real ceiling is declared."""

    result = _two_member_clean_result(tmp_path, suffix="issue120-ceiling")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    document = deepcopy(contract.document)
    assert document["router_decision"]["budget"]["authorized"] is None
    validate_contract(document, artifact_root=tmp_path, verify_artifacts=False)

    exceeded = deepcopy(document)
    exceeded["router_decision"]["budget"]["authorized"] = 1
    exceeded["router_decision"]["budget"]["used"] = 2
    with pytest.raises(ContractValidationError) as raised:
        validate_contract(exceeded, artifact_root=tmp_path, verify_artifacts=False)
    assert raised.value.code == "budget_exceeded"

    within = deepcopy(document)
    within["router_decision"]["budget"]["authorized"] = 8
    within["router_decision"]["budget"]["used"] = 2
    validate_contract(within, artifact_root=tmp_path, verify_artifacts=False)


def _as_v1_1_0(document: dict[str, Any]) -> dict[str, Any]:
    """Downgrade a compiled document to a sealed v1.1.0 fixture."""

    out = deepcopy(document)
    out["schema_version"] = CONTRACT_V1_1_0
    budgets = [out["router_decision"]["budget"], out["audit"]["budget"]]
    budgets.extend(lane["budget"] for lane in out["lane_exchanges"])
    budgets.extend(row["budget"] for row in out["followups"])
    for budget in budgets:
        if budget["authorized"] is None:
            budget["authorized"] = budget["used"]
    for adapter in out["audit"]["adapters"]:
        if str(adapter.get("target_schema", "")).startswith("shared-research-contract."):
            adapter["target_schema"] = CONTRACT_V1_1_0
    out["intake"]["source_contract"] = out["intake"]["source_contract"].replace(
        CONTRACT_V1_2_0, CONTRACT_V1_1_0
    )
    return out


def test_sealed_v1_1_0_contracts_keep_validating_against_their_own_file(
    tmp_path: Path,
) -> None:
    """The published v1.1.0 file is untouched: it still rejects a null ceiling."""

    result = _two_member_clean_result(tmp_path, suffix="issue120-v110")
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    fixture = _as_v1_1_0(contract.document)
    receipt = validate_contract(fixture, artifact_root=tmp_path, verify_artifacts=False)
    assert receipt["ok"] is True
    assert receipt["schema_version"] == CONTRACT_V1_1_0

    undeclared = deepcopy(fixture)
    undeclared["router_decision"]["budget"]["authorized"] = None
    with pytest.raises(ContractValidationError) as raised:
        validate_contract(undeclared, artifact_root=tmp_path, verify_artifacts=False)
    assert raised.value.code == "schema_validation_error"
