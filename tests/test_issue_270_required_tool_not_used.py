from __future__ import annotations

from pathlib import Path

from research_swarm.controller import ResearchController
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from research_swarm.roster_delivery import (
    derive_roster_delivery,
    required_tool_notice,
    roster_partial_notice,
)
from tests.test_dynamic_controller import profile_sink, request
from tests.test_issue_184_original_profiles import (
    _hollow_end_turn_envelope,
    _member,
    _script_by_branch,
    _snapshot,
)


def _attempt(branch_id: str, *tools: str) -> dict:
    return {
        "branch_id": branch_id,
        "tool_receipts": [{"tool_name": name, "status": "completed"} for name in tools],
    }


def _result() -> dict:
    return {
        "roster_members": [
            {"member_id": "x-tips", "profile_id": "p-x", "focus": "X discovery"},
            {"member_id": "docs", "profile_id": "p-docs", "focus": "official docs"},
        ],
        "roster_bindings": {
            "branch:roster:x-tips": {"member_id": "x-tips", "profile_id": "p-x"},
            "branch:roster:docs": {"member_id": "docs", "profile_id": "p-docs"},
        },
        "branches": [
            {"branch_id": "branch:roster:x-tips", "status": "MERGED"},
            {"branch_id": "branch:roster:docs", "status": "MERGED"},
        ],
        "attempts": [
            _attempt("branch:roster:x-tips"),
            _attempt("branch:roster:x-tips", "WebSearch", "WebFetch"),
            _attempt("branch:roster:docs", "WebSearch", "WebFetch"),
        ],
        "telemetry": {
            "required_tools_by_branch": {
                "branch:roster:x-tips": ["WebFetch", "XSearch"],
                "branch:roster:docs": ["WebFetch", "WebSearch"],
            }
        },
    }


def test_lens_without_a_required_tool_is_not_complete() -> None:
    delivery = derive_roster_delivery(_result())

    assert delivery["merged"] == 2
    assert delivery["complete"] == 1
    assert delivery["required_tool_misses"] == [
        {
            "branch_id": "branch:roster:x-tips",
            "role": "x-tips",
            "code": "REQUIRED_TOOL_NOT_USED",
            "missing_tools": ["XSearch"],
            "attempts": 2,
        }
    ]


def test_notice_names_the_lens_and_the_missing_tool() -> None:
    delivery = derive_roster_delivery(_result())
    notice = required_tool_notice(delivery)

    assert "REQUIRED_TOOL_NOT_USED" in notice
    assert "x-tips (XSearch)" in notice
    assert "docs" not in notice
    # Every member merged, so the missing-member banner stays empty.
    assert roster_partial_notice(delivery) == ""


def test_report_and_brief_list_the_lens(tmp_path: Path) -> None:
    from research_swarm.research_record import build_research_record, render_brief, render_report

    record = build_research_record(
        {"run_id": "rs_270", "claims": [], "sources": [], "evidence": []},
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
        roster_partial_notice=required_tool_notice(derive_roster_delivery(_result())),
    )

    assert "x-tips (XSearch)" in render_report(record)
    assert "x-tips (XSearch)" in render_brief(record)


def test_lens_that_used_every_required_tool_adds_no_notice() -> None:
    result = _result()
    result["attempts"].append(_attempt("branch:roster:x-tips", "XSearch"))
    delivery = derive_roster_delivery(result)

    assert delivery["required_tool_misses"] == []
    assert delivery["complete"] == 2
    assert required_tool_notice(delivery) == ""


def test_recount_from_disk_maps_members_to_their_own_branch() -> None:
    result = _result()
    # Sealed JSON sorts keys: a proposal branch carrying the member binding comes first.
    result["roster_bindings"] = {
        "branch:proposal:child-of-x-tips": {"member_id": "x-tips", "profile_id": "p-x"},
        **result["roster_bindings"],
    }
    result["branches"].append({"branch_id": "branch:proposal:child-of-x-tips", "status": "BLOCKED"})

    delivery = derive_roster_delivery(result)

    assert delivery["merged"] == 2
    assert delivery["lost_members"] == []


def test_controller_records_each_member_required_tools(tmp_path: Path) -> None:
    plan_only = _snapshot("canary-184-plan-only-0.1.0.json")
    discovery = _snapshot("canary-184-discovery-0.1.0.json")
    roster = build_roster(
        roster_id="issue-270-required-tools",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[_member(discovery, "discovery"), _member(plan_only, "campo")],
        selection_reason="Required tools are recorded per branch.",
        panel_non_substitutability_reason="Two distinct lenses.",
    )
    provider = ScriptedProvider(
        _script_by_branch(
            {
                "branch:roster:discovery": [_hollow_end_turn_envelope() for _ in range(5)],
                "branch:roster:campo": [_hollow_end_turn_envelope() for _ in range(5)],
            }
        )
    )
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=lambda profile_id, version, content_sha256: (
            plan_only if profile_id == plan_only["profile_id"] else discovery
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 1},
    ).execute(request(mode="AUTO"), "run-issue-270", roster=roster)

    assert result.telemetry["required_tools_by_branch"]["branch:roster:campo"] == sorted(
        plan_only["required_tools"]
    )
