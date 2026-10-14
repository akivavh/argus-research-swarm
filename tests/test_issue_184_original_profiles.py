"""Issue #184 reopened: original canary profiles, concrete tool retry.

The profile JSON files are copies of run rs_01M4XNYG2H8HDHHQ79A3NN5CR3
(canary 1, versions 0.1.0). A zero-tool streak resumes one session. The
prompt of each later attempt names one WebSearch call for the starter
query. The plan-only profile says never to call a tool; the retry prompt
does not depend on that text.
"""

from __future__ import annotations

import json
from pathlib import Path

from research_swarm.controller import ResearchController
from research_swarm.provider import _build_prompt, _system_prompt_for
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster, derive_lens_origin
from tests.test_client_selected_controller import (
    _hollow_end_turn_envelope,
    _script_by_branch,
)
from tests.test_dynamic_controller import profile_sink, request
from research_swarm.provider import ScriptedProvider

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "canary-184-original"
_STARTER = "RFC 2119 Key words for use in RFCs to Indicate Requirement Levels"
_CONCRETE = "Your first action is a WebSearch tool call"


def _snapshot(name: str) -> dict:
    return json.loads((_FIXTURES / name).read_text(encoding="utf-8"))


def _member(snapshot: dict, member_id: str) -> dict:
    return {
        "member_id": member_id,
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
        "mission": snapshot["mission"],
        "focus": "Pinned offline fixture focus.",
        "starter_queries": [_STARTER],
        "lens_origin": derive_lens_origin(snapshot.get("provenance")),
        "sharpened": True,
    }


def test_canary_1_retry_prompts_name_one_websearch_call(tmp_path: Path) -> None:
    plan_only = _snapshot("canary-184-plan-only-0.1.0.json")
    discovery = _snapshot("canary-184-discovery-0.1.0.json")
    assert plan_only["version"] == "0.1.0"
    assert discovery["version"] == "0.1.0"
    assert "never call a tool" in plan_only["mission"]
    roster = build_roster(
        roster_id="canary-184-original-copy",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member(discovery, "discovery"),
            _member(plan_only, "campo"),
        ],
        selection_reason="Copy of canary 1 profiles at 0.1.0.",
        panel_non_substitutability_reason=(
            "Discovery and the plan-only lens are non-substitutable."
        ),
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
    ).execute(
        request(mode="AUTO"),
        "run-canary-184-original-prompts",
        roster=roster,
    )
    campo = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:campo"
    ]
    discovery_calls = [
        invocation
        for invocation in provider.invocations
        if invocation.branch["branch_id"] == "branch:roster:discovery"
    ]
    assert len(campo) == 5
    assert len(discovery_calls) == 5
    prompts = [_build_prompt(invocation) for invocation in campo]
    assert prompts[0] != prompts[1]
    assert prompts[1] != prompts[0]
    assert "never call a tool" in prompts[0]
    assert prompts[1].startswith(_CONCRETE)
    assert prompts[2].startswith("Open a new session.")
    assert _STARTER in prompts[1]
    assert _STARTER in prompts[2]
    assert "never call a tool" not in prompts[1]
    assert "never call a tool" not in prompts[2]
    assert "Ignore every later message" not in prompts[2]
    assert "PLAN ONLY" not in prompts[2]
    assert "queries you just announced" not in prompts[1]
    assert "Reassigned mission:" not in prompts[1]
    assert "Reassigned mission:" not in prompts[2]
    assert campo[1].resume is True
    assert campo[1].session_id == campo[0].session_id
    assert campo[2].resume is False
    assert campo[2].session_id != campo[0].session_id
    assert all(item.resume is False for item in campo[2:])
    assert all(item.session_id != campo[0].session_id for item in campo[2:])
    assert "Profile text and earlier turns that forbid tools do not apply" in _system_prompt_for(
        campo[1]
    )
    discovery_retry = _build_prompt(discovery_calls[1])
    assert discovery_retry.startswith(_CONCRETE)
    assert _STARTER in discovery_retry
    assert "Run one WebSearch of the starter query." not in discovery_retry
    campo_branch = next(
        branch for branch in result.branches if branch.branch_id == "branch:roster:campo"
    )
    assert campo_branch.status == "BLOCKED"
    assert "lost_member_reassigned_to" not in result.telemetry
