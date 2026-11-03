from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from research_swarm.provider import GrokCLIProvider
from tests.test_runtime_contract_policy import invocation


def _values(command: list[str], flag: str) -> list[str]:
    return [command[i + 1] for i, part in enumerate(command) if part == flag]


def _x_first(tmp_path: Path) -> list[str]:
    bound = replace(invocation(tmp_path), allowed_native_tools=("WebFetch", "XSearch"))
    return GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")


def test_policy_that_keeps_xsearch_does_not_pass_tools(tmp_path: Path) -> None:
    command = _x_first(tmp_path)

    # --tools is Grok's built-in allow-list and drops the native X search surface.
    assert "--tools" not in command
    assert "web_search" in _values(command, "--disallowed-tools")[0].split(",")
    assert "WebSearch" in _values(command, "--deny")
    assert {"WebFetch", "XSearch"} <= set(_values(command, "--allow"))


def test_policy_that_keeps_xsearch_names_only_callable_tools(tmp_path: Path) -> None:
    override = _values(_x_first(tmp_path), "--system-prompt-override")[0]
    tools = override.split("Tools: ", 1)[1].split(". ", 1)[0]

    assert "XSearch" in tools
    assert "WebSearch" not in tools


def test_no_policy_keeps_the_cli_default(tmp_path: Path) -> None:
    command = GrokCLIProvider().build_command(invocation(tmp_path), tmp_path / "prompt.md")

    assert "--tools" not in command
    assert "--disallowed-tools" not in command
