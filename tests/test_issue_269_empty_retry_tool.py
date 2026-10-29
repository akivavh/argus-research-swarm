from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from research_swarm.controller import retry_search_tool, seeded_retry_instruction
from research_swarm.provider import (
    GrokCLIProvider,
    concrete_tool_retry_instruction,
    fresh_session_tool_instruction,
)
from tests.test_runtime_contract_policy import invocation

QUERIES = [
    "claude code PostToolUse hook lint",
    "claude code Stop hook tests",
    'claude code hooks "exit code 2"',
]


def test_member_without_websearch_is_told_to_use_xsearch(tmp_path: Path) -> None:
    tool = retry_search_tool(frozenset({"WebFetch", "XSearch"}), "hooks lens", QUERIES)
    text = seeded_retry_instruction(QUERIES, tool)

    assert tool == "XSearch"
    assert "XSearch" in text and "WebSearch" not in text

    bound = replace(
        invocation(tmp_path),
        allowed_native_tools=("WebFetch", "XSearch"),
        retry_instruction=text,
        incomplete_retry=True,
    )
    command = GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")
    override = command[command.index("--system-prompt-override") + 1]
    assert "first action is the tool call named in the user message" in override
    assert "WebSearch tool call" not in override


def test_x_first_mission_prefers_xsearch_when_both_are_allowed() -> None:
    assert retry_search_tool(None, "X discovery lens", ["claude code hooks min_faves:50"]) == "XSearch"
    assert retry_search_tool(None, "Find posts on x.com about hooks", ["claude code hooks"]) == "XSearch"
    assert retry_search_tool(None, "official docs for hooks", ["claude code hooks"]) == "WebSearch"


def test_queries_are_separate_calls_never_joined() -> None:
    for text in (
        concrete_tool_retry_instruction(QUERIES, "WebSearch"),
        fresh_session_tool_instruction(QUERIES, "XSearch"),
    ):
        assert "; ".join(QUERIES) not in text
        assert "this exact query: " + QUERIES[0] + "." in text
        for query in QUERIES[1:]:
            assert f'"{query}"' in text


def test_retry_does_not_cap_the_attempt_at_one_page() -> None:
    text = concrete_tool_retry_instruction(QUERIES, "WebSearch")

    assert "one resulting page" not in text
    assert "continue the mission" in text


def test_default_retry_keeps_the_issue_184_first_call() -> None:
    assert concrete_tool_retry_instruction(QUERIES).startswith(
        "Your first action is a WebSearch tool call"
    )
