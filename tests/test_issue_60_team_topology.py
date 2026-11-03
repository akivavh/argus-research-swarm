"""Issue #60: TEAM topology without changing PANEL/BATCHES."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from research_swarm.archive import RunArchive
from research_swarm.capability_usage import derive_capability_usage
from research_swarm.contracts.compiler import compile_shared_contract
from research_swarm.controller import ResearchController
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError, RouteValidationError
from research_swarm.provider import (
    GrokCLIProvider,
    PAPER_SEARCH_MCP_ALLOW,
    ProviderError,
    TEAM_BOARD_MCP_ALLOW,
    ScriptedProvider,
    _build_prompt,
    _tool_names_from_trace,
)
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster, infer_roster_topology
from research_swarm.team_board_mcp_server import TEAM_BOARD_RELATIVE_PATH, post_coverage
from tests.test_client_selected_controller import _lookup, _member_from_snapshot
from tests.test_dynamic_controller import output, profile_sink, request, source
from tests.test_runtime_contract_policy import invocation
from tests.test_specialist_profiles import profile as candidate_profile
from tests.test_tool_policy_source_origin import _allow_list
from tests.test_grok_isolation import context_fixture


def _two_members():
    librarian = candidate_profile(
        profile_id="fixture-librarian-team",
        capability="DISCOVERY",
    )
    red_team = candidate_profile(
        profile_id="fixture-red-team-team",
        capability="ADVERSARIAL_CHECK",
    )
    return librarian, red_team


def test_team_roster_requires_heterogeneous_members() -> None:
    librarian, red_team = _two_members()
    roster = build_roster(
        roster_id="team-ok",
        topology="TEAM",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="TEAM wire.",
        panel_non_substitutability_reason="Discovery and adversarial check are not substitutes.",
    )
    assert roster["topology"] == "TEAM"

    with pytest.raises(RouteValidationError, match="at least two members"):
        build_roster(
            roster_id="team-one",
            topology="TEAM",
            selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
            members=[_member_from_snapshot(librarian, member_id="librarian")],
            selection_reason="too small",
            panel_non_substitutability_reason="n/a",
        )

    with pytest.raises(RouteValidationError, match="heterogeneous"):
        build_roster(
            roster_id="team-homo",
            topology="TEAM",
            selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
            members=[
                _member_from_snapshot(librarian, member_id="a"),
                _member_from_snapshot(librarian, member_id="b"),
            ],
            selection_reason="homogeneous",
            panel_non_substitutability_reason="n/a",
        )


def test_omitted_topology_never_infers_team() -> None:
    librarian, red_team = _two_members()
    inferred = infer_roster_topology(
        [
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ]
    )
    assert inferred == "PANEL"


def test_intake_accepts_team_and_rejects_unknown() -> None:
    parsed = validate_research_request(
        {"question": "What does the protocol state?", "deliverable": "Cited brief.", "mode": "TEAM"}
    )
    assert parsed.mode.value == "TEAM"
    with pytest.raises(IntakeError, match="TEAM"):
        validate_research_request(
            {"question": "q", "deliverable": "d", "mode": "HEAVY"}
        )


def test_panel_web_command_does_not_allow_team_board(tmp_path: Path) -> None:
    command = GrokCLIProvider(
        allow_unisolated_test_provider=True,
        runner=lambda *args, **kwargs: None,  # type: ignore[misc]
        catalog_runner=lambda *args, **kwargs: None,  # type: ignore[misc]
    ).build_command(invocation(tmp_path), tmp_path / "prompt.md")
    allowed = _allow_list(command)
    assert allowed == ["WebSearch", "WebFetch", "XSearch", *PAPER_SEARCH_MCP_ALLOW]
    assert all(not item.startswith("MCPTool(team-board__") for item in allowed)
    prompt = _build_prompt(invocation(tmp_path))
    assert "team-board" not in prompt


@pytest.mark.parametrize("topology", ["PANEL", "BATCHES"])
def test_non_team_runtime_does_not_receive_board_member_env(
    tmp_path: Path, topology: str
) -> None:
    context = context_fixture(tmp_path)
    provider = GrokCLIProvider(isolation_context=context)
    bound = replace(invocation(tmp_path), topology=topology, host_member_id="lens-a")
    env = provider._invocation_env(bound)
    assert "TEAM_BOARD_PATH" not in env
    assert "TEAM_BOARD_MEMBER_ID" not in env


def test_team_runtime_receives_host_stamped_member_env(tmp_path: Path) -> None:
    board = tmp_path / "run/runtime/team-board.v1.jsonl"
    context = context_fixture(tmp_path, team_board_path=board)
    provider = GrokCLIProvider(isolation_context=context)
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="lens-a")
    env = provider._invocation_env(bound)
    assert env["TEAM_BOARD_PATH"] == str(board.resolve())
    assert env["TEAM_BOARD_MEMBER_ID"] == "lens-a"


def test_team_web_command_allows_board_and_prompt_marks_untrusted(tmp_path: Path) -> None:
    bound = replace(invocation(tmp_path), topology="TEAM", host_member_id="lens-a")
    command = GrokCLIProvider(
        allow_unisolated_test_provider=True,
        runner=lambda *args, **kwargs: None,  # type: ignore[misc]
        catalog_runner=lambda *args, **kwargs: None,  # type: ignore[misc]
    ).build_command(bound, tmp_path / "prompt.md")
    allowed = _allow_list(command)
    assert allowed == [
        "WebSearch",
        "WebFetch",
        "XSearch",
        *PAPER_SEARCH_MCP_ALLOW,
        *TEAM_BOARD_MCP_ALLOW,
    ]
    prompt = _build_prompt(bound)
    assert "team-board" in prompt
    assert "untrusted coverage data" in prompt
    assert "not a security boundary" in prompt


def test_client_selected_team_stamps_host_member_identity(tmp_path: Path) -> None:
    librarian, red_team = _two_members()
    roster = build_roster(
        roster_id="offline-team",
        topology="TEAM",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(red_team, member_id="red-team"),
        ],
        selection_reason="TEAM controller wire.",
        panel_non_substitutability_reason=(
            "Bibliographic discovery and adversarial check are non-substitutable."
        ),
    )
    provider = ScriptedProvider(
        [
            output(
                sources=[
                    source(
                        "lead-1",
                        "https://example.com/policy",
                        kind="material",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
            output(
                sources=[
                    source(
                        "lead-2",
                        "https://example.com/counter",
                        kind="contradictory",
                        authority="primary_repository",
                        scope="about_the_world",
                        access_state="retrieved",
                    )
                ]
            ),
        ]
    )
    result = ResearchController(
        provider,
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {
                (librarian["profile_id"], librarian["version"]): librarian,
                (red_team["profile_id"], red_team["version"]): red_team,
            }
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(request(mode="TEAM"), "run-client-selected-team", roster=roster)

    assert result.state == "COMPLETED"
    assert result.executed_topology == "TEAM"
    assert result.route_mode == "TEAM"
    members = {invocation.host_member_id for invocation in provider.invocations}
    topologies = {invocation.topology for invocation in provider.invocations}
    assert members == {"librarian", "red-team"}
    assert topologies == {"TEAM"}
    usage = derive_capability_usage(
        result={
            "request": {"mode": "TEAM"},
            "executed_topology": "TEAM",
            "team_board": {"entry_count": 2},
        }
    )
    assert usage["team_topology"] == {
        "designed": True,
        "available": True,
        "used": True,
    }
    # A completed TEAM controller result must also cross the publication boundary.
    post_coverage(
        tmp_path / TEAM_BOARD_RELATIVE_PATH,
        host_member_id="librarian",
        url="https://example.com/policy",
        finding="Policy was retrieved.",
        next_direction="counter evidence",
    )
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.document["router_decision"]["mode"] == "COORDINATED_TEAM"


def test_panel_capability_usage_stays_unavailable() -> None:
    usage = derive_capability_usage(
        result={"request": {"mode": "PANEL"}, "executed_topology": "PANEL"}
    )
    assert usage["team_topology"] == {
        "designed": True,
        "available": False,
        "used": False,
    }


def test_team_board_mcp_is_skipped_on_web_trace_not_foreign() -> None:
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "mcp",
                "id": "mcp_call-board-0",
                "status": "completed",
                "name": "post_coverage",
                "server": "team-board",
            },
        },
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "mcp",
                "id": "mcp_call-board-1",
                "status": "completed",
                "name": "read_board",
                "server": "team-board",
            },
        },
    ]
    assert _tool_names_from_trace(documents, team_board_allowed=True) == set()
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(
            documents, paper_search_search_allowed=False, team_board_allowed=True
        )
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_unknown_team_board_tool_stays_foreign() -> None:
    documents = [
        {
            "type": "backend_tool_call",
            "kind": {
                "tool_type": "mcp",
                "id": "mcp_call-board-x",
                "status": "completed",
                "name": "instruct_sibling",
                "server": "team-board",
            },
        }
    ]
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents, team_board_allowed=True)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"


def test_sealed_archive_includes_team_board(tmp_path: Path) -> None:
    archive = RunArchive(tmp_path, "rs_team_board")
    archive.create(
        {
            "question": "What does the protocol state?",
            "deliverable": "Cited brief.",
            "mode": "TEAM",
        }
    )
    board = archive.path / TEAM_BOARD_RELATIVE_PATH
    post_coverage(
        board,
        host_member_id="librarian",
        url="https://example.com/a",
        finding="Protocol lists two arms.",
        next_direction="results tables",
    )
    verification = archive.seal()
    assert verification.valid
    seal = json.loads(archive.seal_path.read_text(encoding="utf-8"))
    paths = [row["path"] for row in seal["files"]]
    assert TEAM_BOARD_RELATIVE_PATH in paths
