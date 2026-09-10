"""Issue #101: sealed branch_budget executes ranked lens proposals as sibling attempts."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.controller import ResearchController
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    WORKER_OUTPUT_SCHEMA,
    ProviderInvocation,
    ScriptedProvider,
)
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from tests.test_client_selected_controller import (
    _member_from_snapshot,
    _seal_controller_result,
)
from tests.test_dynamic_controller import (
    artifact,
    claim,
    output,
    profile_sink,
    proposal,
    request,
    source,
)
from tests.test_specialist_profiles import profile as candidate_profile


def _lookup(snapshots: dict[tuple[str, str], dict[str, Any]]):
    def lookup(profile_id: str, version: str, content_sha256: str) -> dict[str, Any]:
        snapshot = snapshots[(profile_id, version)]
        assert snapshot["content_sha256"] == content_sha256
        return snapshot

    return lookup


def _retrieved(source_id: str, url: str, quote: str, *, claim_id: str) -> dict[str, Any]:
    return {
        "output": output(
            sources=[
                source(
                    source_id,
                    url,
                    kind="material",
                    authority="primary_publisher",
                    scope="about_the_world",
                    access_state="retrieved",
                )
            ],
            claims=[claim(claim_id, source_id, quote, quote)],
        ),
        "artifacts": [artifact(source_id, url, quote)],
        "num_turns": 2,
    }


def _three_proposals(*, role: str | None = None) -> list[dict[str, Any]]:
    rows = [
        proposal(
            "trace-a",
            ["lead"],
            capability="SOURCE_TRACE",
            objective="Trace the official A table to retained bytes.",
            why="A table is not a substitute for B or C.",
        ),
        proposal(
            "trace-b",
            ["lead"],
            capability="SOURCE_TRACE",
            objective="Trace the official B table to retained bytes.",
            why="B table is not a substitute for A or C.",
        ),
        proposal(
            "trace-c",
            ["lead"],
            capability="SOURCE_TRACE",
            objective="Trace the official C table to retained bytes.",
            why="C table is not a substitute for A or B.",
        ),
    ]
    if role:
        rows[0]["role"] = role
    return rows


def _lens_with_proposals(
    *,
    proposals: list[dict[str, Any]] | None = None,
    quote: str = "Official policy names the three tables.",
) -> dict[str, Any]:
    envelope = _retrieved(
        "lead",
        "https://example.test/policy",
        quote,
        claim_id="policy",
    )
    envelope["output"] = output(
        sources=envelope["output"]["sources"],
        claims=envelope["output"]["claims"],
        proposals=proposals if proposals is not None else _three_proposals(),
    )
    return envelope


def _script_lens_then_siblings(lens_envelope: dict[str, Any]):
    def _next(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if branch_id.startswith("branch:roster:"):
            return lens_envelope
        token = branch_id.rsplit(":", 1)[-1]
        quote = f"Sibling retained the {token} primary table."
        return _retrieved(
            f"sib-{token}",
            f"https://example.test/{token}",
            quote,
            claim_id=f"claim-{token}",
        )

    return _next


def _single_roster(snapshot: dict[str, Any], *, roster_id: str) -> dict[str, Any]:
    return build_roster(
        roster_id=roster_id,
        topology="SINGLE",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(snapshot, member_id="principal")],
        selection_reason="Offline SINGLE roster for branch_budget.",
    )


def _execute_single(
    tmp_path: Path,
    *,
    run_id: str,
    payload: dict[str, Any],
    script,
    snapshot: dict[str, Any] | None = None,
    roster: dict[str, Any] | None = None,
) -> tuple[Any, ScriptedProvider]:
    lens = snapshot or candidate_profile(
        profile_id="fixture-budget-lens",
        capability="DISCOVERY",
    )
    built = roster or _single_roster(lens, roster_id=f"offline-{run_id}")
    provider = ScriptedProvider(script)
    lookup_map = {(lens["profile_id"], lens["version"]): lens}
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(lookup_map),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(payload, run_id, roster=built)
    return result, provider


def _proposal_attempts(result) -> list[Any]:
    return [
        attempt
        for attempt in result.attempts
        if any(
            branch.branch_id == attempt.branch_id and getattr(branch, "proposed_by", None)
            for branch in result.branches
        )
    ]


def _planned_payloads(result) -> list[dict[str, Any]]:
    return [
        event["payload"]
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_planned"
    ]


def _skip_reasons(result) -> list[str]:
    return [
        event["payload"]["reason"]
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_skipped"
    ]


def test_intake_defaults_and_rejects_invalid_branch_budget() -> None:
    parsed = validate_research_request(
        {"question": "q", "deliverable": "d"}
    )
    assert parsed.branch_budget is None
    assert "branch_budget" not in parsed.to_dict()

    sealed = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "branch_budget": {"max_per_lens": 2, "max_total": 8, "max_waves": 1},
        }
    )
    assert sealed.branch_budget == {
        "max_per_lens": 2,
        "max_total": 8,
        "max_waves": 1,
    }
    assert sealed.to_dict()["branch_budget"] == sealed.branch_budget

    zeros = validate_research_request(
        {
            "question": "q",
            "deliverable": "d",
            "branch_budget": {"max_per_lens": 0},
        }
    )
    assert zeros.branch_budget == {
        "max_per_lens": 0,
        "max_total": 0,
        "max_waves": 0,
    }

    with pytest.raises(IntakeError, match="unsupported fields"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "branch_budget": {"max": 2}}
        )
    with pytest.raises(IntakeError, match="non-negative"):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "branch_budget": {"max_per_lens": -1},
            }
        )


def test_budget_zero_does_not_execute_proposals(tmp_path: Path) -> None:
    result, provider = _execute_single(
        tmp_path,
        run_id="run-budget-zero",
        payload=request(mode="AUTO"),
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    assert result.state == "COMPLETED"
    assert len(provider.invocations) == 1
    assert len(result.branches) == 2
    assert _proposal_attempts(result) == []
    assert any("ignored worker branch_proposals" in warning for warning in result.warnings)
    assert not any(
        event.get("event_type") == "branch_proposal_planned"
        for event in result.journal_events
    )


def test_max_per_lens_two_plans_two_sibling_attempts_with_proposed_by(
    tmp_path: Path,
) -> None:
    result, provider = _execute_single(
        tmp_path,
        run_id="run-budget-two",
        payload=request(
            mode="AUTO",
            branch_budget={"max_per_lens": 2, "max_total": 8, "max_waves": 1},
        ),
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    assert result.state == "COMPLETED"
    assert "ignored worker branch_proposals" not in result.warnings
    proposal_attempts = _proposal_attempts(result)
    assert len(proposal_attempts) == 2
    assert len(provider.invocations) == 3
    proposer = next(
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:principal"
    )
    for attempt in proposal_attempts:
        branch = next(item for item in result.branches if item.branch_id == attempt.branch_id)
        assert branch.proposed_by == proposer.attempt_id
        assert attempt.profile_ref["profile_id"] == proposer.profile_ref["profile_id"]
    planned = [
        event
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_planned"
    ]
    skipped = [
        event
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_skipped"
    ]
    assert len(planned) == 2
    assert len(skipped) == 1
    assert skipped[0]["payload"]["reason"] == "over_per_lens"
    leftover = [item for item in result.followups if item.get("kind") == "branch-proposal"]
    assert len(leftover) == 1
    assert leftover[0]["state"] == "requested"
    genealogy = {row["branch_id"]: row for row in result.branch_genealogy}
    for attempt in proposal_attempts:
        assert genealogy[attempt.branch_id]["proposed_by"] == proposer.attempt_id
    sibling_invocations = [
        invocation
        for invocation in provider.invocations
        if not str(invocation.branch["branch_id"]).startswith("branch:roster:")
    ]
    assert len(sibling_invocations) == 2
    focuses = {invocation.branch["objective"] for invocation in sibling_invocations}
    assert "Trace the official A table to retained bytes." in focuses
    assert "Trace the official B table to retained bytes." in focuses
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    texts = {item["text"] for item in contract.document["claims"]}
    assert "Official policy names the three tables." in texts
    assert "Sibling retained the trace-a primary table." in texts
    assert "Sibling retained the trace-b primary table." in texts
    assert "Sibling retained the trace-c primary table." not in texts


def test_duplicate_proposals_are_skipped_with_reason(tmp_path: Path) -> None:
    duplicates = [
        proposal(
            "once",
            ["lead"],
            objective="Trace the duplicated official table.",
            why="First copy of the same target.",
        ),
        proposal(
            "again",
            ["lead"],
            objective="Trace the duplicated official table.",
            why="Second copy of the same target.",
        ),
        proposal(
            "other",
            ["lead"],
            objective="Trace a distinct official table.",
            why="A different question.",
        ),
    ]
    result, provider = _execute_single(
        tmp_path,
        run_id="run-budget-dedup",
        payload=request(
            mode="AUTO",
            branch_budget={"max_per_lens": 3, "max_total": 8, "max_waves": 1},
        ),
        script=_script_lens_then_siblings(
            _lens_with_proposals(proposals=duplicates)
        ),
    )
    assert result.state == "COMPLETED"
    assert len(_proposal_attempts(result)) == 2
    assert len(provider.invocations) == 3
    skipped = [
        event["payload"]["reason"]
        for event in result.journal_events
        if event.get("event_type") == "branch_proposal_skipped"
    ]
    assert "duplicate_target" in skipped
    leftover = [item for item in result.followups if item.get("kind") == "branch-proposal"]
    assert len(leftover) == 1


def test_named_role_inherits_that_roster_profile(tmp_path: Path) -> None:
    librarian = candidate_profile(
        profile_id="fixture-budget-librarian",
        capability="DISCOVERY",
    )
    tracer = candidate_profile(
        profile_id="fixture-budget-tracer",
        capability="SOURCE_TRACE",
    )
    roster = build_roster(
        roster_id="offline-budget-named-role",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(tracer, member_id="tracer"),
        ],
        selection_reason="Offline PANEL for a named proposal role.",
        panel_non_substitutability_reason=(
            "Discovery and source trace are not substitutes."
        ),
    )
    lens = _lens_with_proposals(
        proposals=[
            proposal(
                "named",
                ["lead"],
                capability="SOURCE_TRACE",
                objective="Trace the named-role official table.",
                why="Needs the tracer method, not discovery.",
            )
        ]
    )
    lens["output"]["branch_proposals"][0]["role"] = "tracer"

    def script(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = invocation.branch["branch_id"]
        if branch_id == "branch:roster:librarian":
            return lens
        if branch_id == "branch:roster:tracer":
            return _retrieved(
                "counter",
                "https://example.test/counter",
                "Tracer already retained the counter table.",
                claim_id="counter-claim",
            )
        quote = "Named-role sibling retained the official table."
        return _retrieved(
            "named-sib",
            "https://example.test/named",
            quote,
            claim_id="named-claim",
        )

    provider = ScriptedProvider(script)
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (tracer["profile_id"], tracer["version"]): tracer,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(
        request(
            mode="AUTO",
            branch_budget={"max_per_lens": 1, "max_total": 1, "max_waves": 1},
        ),
        "run-budget-named-role",
        roster=roster,
    )
    assert result.state == "COMPLETED"
    proposal_attempts = _proposal_attempts(result)
    assert len(proposal_attempts) == 1
    assert proposal_attempts[0].profile_ref["profile_id"] == tracer["profile_id"]
    planned = _planned_payloads(result)
    assert len(planned) == 1
    assert planned[0]["requested_role"] == "tracer"
    assert planned[0]["role_binding"] == "named"
    assert planned[0]["bound_member_id"] == "tracer"
    assert planned[0]["bound_profile_id"] == tracer["profile_id"]
    assert "unknown_role" not in _skip_reasons(result)


def test_receipt_echoes_branch_budget_and_proposals(tmp_path: Path) -> None:
    result, _provider = _execute_single(
        tmp_path / "run",
        run_id="run-budget-receipt",
        payload=request(
            mode="AUTO",
            branch_budget={"max_per_lens": 2, "max_total": 8, "max_waves": 1},
        ),
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    _terminal, _report, receipt = _seal_controller_result(tmp_path / "seal", result)
    assert receipt["branch_budget"] == {
        "max_per_lens": 2,
        "max_total": 8,
        "max_waves": 1,
    }
    assert receipt["proposals"] == {
        "emitted": 3,
        "executed": 2,
        "skipped_by_reason": {"over_per_lens": 1},
    }
    for row in receipt["branch_genealogy"]:
        if row.get("proposed_by"):
            assert row["proposed_by"].startswith("attempt:")


def test_omitted_role_records_inherited_binding(tmp_path: Path) -> None:
    result, _provider = _execute_single(
        tmp_path,
        run_id="run-budget-omitted-role",
        payload=request(
            mode="AUTO",
            branch_budget={"max_per_lens": 2, "max_total": 8, "max_waves": 1},
        ),
        script=_script_lens_then_siblings(_lens_with_proposals()),
    )
    assert result.state == "COMPLETED"
    planned = _planned_payloads(result)
    assert len(planned) == 2
    for payload in planned:
        assert payload["requested_role"] is None
        assert payload["role_binding"] == "inherited"
        assert payload["bound_member_id"] == "principal"
        assert payload["bound_profile_id"] == "fixture-budget-lens"
    assert "unknown_role" not in _skip_reasons(result)


def test_prose_role_inherits_proposer_and_records_fallback_binding(
    tmp_path: Path,
) -> None:
    prose = "a specialist who can chase the uncovered official tables"
    result, provider = _execute_single(
        tmp_path,
        run_id="run-budget-prose-role",
        payload=request(
            mode="AUTO",
            branch_budget={"max_per_lens": 2, "max_total": 8, "max_waves": 1},
        ),
        script=_script_lens_then_siblings(
            _lens_with_proposals(proposals=_three_proposals(role=prose))
        ),
    )
    assert result.state == "COMPLETED"
    assert "unknown_role" not in _skip_reasons(result)
    proposal_attempts = _proposal_attempts(result)
    assert len(proposal_attempts) == 2
    assert len(provider.invocations) == 3
    proposer = next(
        attempt
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:principal"
    )
    for attempt in proposal_attempts:
        assert attempt.profile_ref["profile_id"] == proposer.profile_ref["profile_id"]
    planned = _planned_payloads(result)
    fallback = [
        payload
        for payload in planned
        if payload.get("role_binding") == "unresolved_role_inherited"
    ]
    inherited = [
        payload for payload in planned if payload.get("role_binding") == "inherited"
    ]
    assert len(fallback) == 1
    assert fallback[0]["requested_role"] == prose
    assert fallback[0]["bound_member_id"] == "principal"
    assert fallback[0]["bound_profile_id"] == proposer.profile_ref["profile_id"]
    assert len(inherited) == 1
    assert inherited[0]["requested_role"] is None
    leftover = [item for item in result.followups if item.get("kind") == "branch-proposal"]
    assert len(leftover) == 1
    assert leftover[0].get("skip_reason") != "unknown_role"


def test_worker_schema_describes_role_accepted_values() -> None:
    role = WORKER_OUTPUT_SCHEMA["properties"]["branch_proposals"]["items"]["properties"][
        "role"
    ]
    description = str(role.get("description") or "")
    assert "member_id" in description
    assert "profile_id" in description
    assert "omit" in description.lower() or "null" in description.lower()
