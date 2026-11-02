"""Required-tool degradation is retained on the completed member attempt."""

from __future__ import annotations

from pathlib import Path
from dataclasses import replace

from research_swarm.controller import ControllerResult, ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from research_swarm.roster_delivery import derive_roster_delivery
from tests.test_client_selected_controller import (
    _librarian_envelope,
    _execute_two_member_panel_catalog,
    _lookup,
    _member_from_snapshot,
    _script_by_branch,
)
from tests.test_dynamic_controller import profile_sink, request
from tests.test_issue_240_empty_payload_retry import _fetching_envelope
from tests.test_specialist_profiles import profile


def _envelope(member: str, tools: tuple[str, ...]) -> dict:
    value = _librarian_envelope(
        f"https://example.com/issue-270-{member}",
        "The retained page states a bounded finding.",
        source_id=f"page-{member}",
        claim_id=f"finding-{member}",
    )
    value["tool_names"] = list(tools)
    value["tool_receipts"] = [
        {
            "call_id": f"{member}-{index}",
            "tool_name": tool,
            "status": "completed",
            "arguments_sha256": "a" * 64,
            "result_sha256": "a" * 64,
        }
        for index, tool in enumerate(tools)
    ]
    return value


def _panel(tmp_path: Path, x_attempts: list[dict]) -> tuple:
    docs = profile(profile_id="issue-270-docs", capability="DISCOVERY")
    x = profile(
        profile_id="issue-270-x", capability="ADVERSARIAL_CHECK",
        required_tools=["WebFetch", "XSearch"],
    )
    roster = build_roster(
        roster_id="issue-270-attempt-ledger",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member_from_snapshot(docs, member_id="docs"), _member_from_snapshot(x, member_id="x-tips")],
        selection_reason="Required-tool outcomes survive sealing.",
        panel_non_substitutability_reason="Independent source discovery and adversarial checks.",
    )
    provider = ScriptedProvider(_script_by_branch({
        "branch:roster:docs": [_envelope("docs", ("WebSearch", "WebFetch"))],
        "branch:roster:x-tips": x_attempts,
    }))
    controller = ResearchController(
        provider, RetentionStore(tmp_path), profile_selection_sink=profile_sink,
        profile_lookup=_lookup({(docs["profile_id"], docs["version"]): docs, (x["profile_id"], x["version"]): x}),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    )
    return controller.execute(request(mode="AUTO"), "run-issue-270-ledger", roster=roster), provider, controller


def test_missing_required_tool_is_a_named_outcome_without_losing_merged_claims(tmp_path: Path) -> None:
    result, provider, _controller = _panel(tmp_path, [_envelope("x", ("WebSearch", "WebFetch"))])
    delivery = derive_roster_delivery(result.to_dict())
    attempt = next(a for a in result.attempts if a.branch_id == "branch:roster:x-tips")

    assert result.state == "COMPLETED"
    assert not result.failed_branches
    assert delivery["merged"] == 2 and delivery["complete"] == 1
    assert len(provider.invocations) == 2
    assert len(result.claims) == 2
    assert attempt.status == "COMPLETED"
    assert attempt.outcome["branch_status"] == "MERGED"
    notice = attempt.outcome["required_tool_outcome"]
    assert notice["code"] == "REQUIRED_TOOL_NOT_USED"
    assert notice["role"] == "x-tips"
    assert notice["missing_tools"] == ["XSearch"]
    assert notice["attempt_id"] == attempt.attempt_id
    assert notice["scope"] == "all_attempts_for_member"
    events = [e for e in result.journal_events if e["event_type"] == "required_tool_not_used"]
    assert len(events) == 1 and events[0]["payload"] == notice
    restored = ControllerResult.from_checkpoint(result.checkpoint())
    assert next(a for a in restored.attempts if a.attempt_id == attempt.attempt_id).outcome["required_tool_outcome"] == notice


def test_required_tool_notice_is_not_repeated_by_finalization(tmp_path: Path) -> None:
    result, _provider, controller = _panel(tmp_path, [_envelope("x", ("WebSearch", "WebFetch"))])
    before = list(result.journal_events)
    controller._active_result = result
    branch = next(b for b in result.branches if b.branch_id == "branch:roster:x-tips")
    attempt = next(a for a in result.attempts if a.branch_id == branch.branch_id)
    controller._record_required_tool_outcome(result, branch, attempt)
    assert result.journal_events == before


def test_named_tool_without_call_is_still_missing(tmp_path: Path) -> None:
    envelope = _envelope("x", ("WebSearch", "WebFetch"))
    envelope["tool_names"].append("XSearch")
    result, _provider, _controller = _panel(tmp_path, [envelope])
    attempt = next(a for a in result.attempts if a.branch_id == "branch:roster:x-tips")
    assert attempt.outcome["required_tool_outcome"]["missing_tools"] == ["XSearch"]


def test_calls_across_retries_satisfy_the_member_requirement(tmp_path: Path) -> None:
    empty = _fetching_envelope()
    empty["tool_names"] = ["XSearch"]
    empty["tool_receipts"][0]["tool_name"] = "XSearch"
    result, _provider, _controller = _panel(tmp_path, [empty, _envelope("x", ("WebFetch",))])

    assert derive_roster_delivery(result.to_dict())["complete"] == 2
    assert all("required_tool_outcome" not in (a.outcome or {}) for a in result.attempts)
    assert not any(e["event_type"] == "required_tool_not_used" for e in result.journal_events)


def test_notice_is_persisted_during_merge_before_catalog_terminal_immutability(tmp_path: Path) -> None:
    result, _provider, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path, suffix="issue-270-ledger-catalog",
        script={
            "branch:roster:librarian": [_envelope("docs", ("WebFetch",))],
            "branch:roster:red-team": [_envelope("x", ("WebSearch", "WebFetch"))],
        },
    )
    assert result.state == "COMPLETED"
    attempt = next(a for a in result.attempts if a.branch_id == "branch:roster:librarian")
    assert attempt.outcome["required_tool_outcome"]["missing_tools"] == ["WebSearch"]
    assert attempt.outcome["branch_status"] == "MERGED"
    stored = next(a for a in catalog.list_attempts(run_id, "owner", "client") if a.attempt_id == attempt.attempt_id)
    assert stored.outcome["required_tool_outcome"] == attempt.outcome["required_tool_outcome"]


def test_proposal_branch_is_not_a_declared_roster_member(tmp_path: Path) -> None:
    result, _provider, controller = _panel(tmp_path, [_envelope("x", ("WebSearch", "WebFetch"))])
    parent = next(b for b in result.branches if b.branch_id == "branch:roster:x-tips")
    prior = next(a for a in result.attempts if a.branch_id == parent.branch_id)
    child = replace(parent, branch_id="branch:proposal:child", parent_branch_id=parent.branch_id)
    attempt = replace(prior, branch_id=child.branch_id, attempt_id="attempt:proposal:child:1", outcome={"staged": False, "branch_status": "MERGED"})
    result.branches.append(child)
    result.attempts.append(attempt)
    result.roster_bindings[child.branch_id] = {**result.roster_bindings[parent.branch_id], "member_id": "proposal-child"}
    result.telemetry["required_tools_by_branch"][child.branch_id] = ["XSearch"]
    controller._active_result = result
    controller._record_required_tool_outcome(result, child, attempt)
    assert "required_tool_outcome" not in attempt.outcome

