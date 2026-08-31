"""Issue #37: GitHub closing keywords in a PR body close the issue on merge.

The previous pre-merge check searched for closes|fixes|resolves and gave a
clean bill to `Does not close #33.` — GitHub's list has nine words, and it
does not parse the negation. These tests pin the full list and the sentence
that actually closed #32 and #33.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_issue_close.py"
_SPEC = importlib.util.spec_from_file_location("guard_issue_close", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard)

GITHUB_CLOSING_KEYWORDS = (
    "close",
    "closes",
    "closed",
    "fix",
    "fixes",
    "fixed",
    "resolve",
    "resolves",
    "resolved",
)


def test_keyword_list_is_githubs_nine() -> None:
    assert tuple(guard.GITHUB_CLOSING_KEYWORDS) == GITHUB_CLOSING_KEYWORDS


@pytest.mark.parametrize("keyword", GITHUB_CLOSING_KEYWORDS)
def test_does_not_keyword_hash_is_a_hit(keyword: str) -> None:
    """The sentence written to prevent the close is what GitHub honours."""
    hits = guard.find_closing_refs(f"Does not {keyword} #33.")
    assert hits == [f"{keyword} #33"]


@pytest.mark.parametrize("keyword", GITHUB_CLOSING_KEYWORDS)
def test_keyword_is_case_insensitive(keyword: str) -> None:
    hits = guard.find_closing_refs(f"{keyword.upper()}: #10")
    assert hits == [f"{keyword.upper()}: #10"]


@pytest.mark.parametrize(
    "text",
    (
        "Refs #37",
        "See #33",
        "Related to #32",
        "Issue #33",
        "close the parser",
        "fixed a race in the isolation preflight",
        "this does not mention any issue number after the keyword",
    ),
)
def test_safe_references_are_not_hits(text: str) -> None:
    assert guard.find_closing_refs(text) == []


def test_owner_repo_hash_and_issue_url_are_hits() -> None:
    assert guard.find_closing_refs(
        "Fixes akivavh/argus-research-swarm#33"
    ) == ["Fixes akivavh/argus-research-swarm#33"]
    assert guard.find_closing_refs(
        "Resolves https://github.com/akivavh/argus-research-swarm/issues/32"
    ) == ["Resolves https://github.com/akivavh/argus-research-swarm/issues/32"]


def test_gh_pr_create_with_does_not_close_is_denied() -> None:
    reason = guard.evaluate(
        'gh pr create --title "fix parser" --body "Does not close #33."'
    )
    assert reason is not None
    assert "close #33" in reason.lower()


def test_gh_pr_create_with_refs_is_allowed() -> None:
    assert (
        guard.evaluate(
            'gh pr create --title "fix parser" --body "Refs #37."'
        )
        is None
    )


def test_gh_pr_edit_body_file_is_read(tmp_path: Path) -> None:
    body = tmp_path / "pr.md"
    body.write_text("Does not close #32.\n", encoding="utf-8")
    reason = guard.evaluate(f'gh pr edit 36 --body-file "{body}"')
    assert reason is not None
    assert "close #32" in reason.lower()


def test_git_commit_message_with_keyword_is_denied() -> None:
    reason = guard.evaluate('git commit -m "closes #33"')
    assert reason is not None
    assert "closes #33" in reason.lower()


def test_unrelated_bash_is_allowed() -> None:
    assert guard.evaluate("python scripts/verify_gate.py") is None
    assert guard.evaluate('echo "closes #1"') is None


def test_permission_deny_covers_the_command_path() -> None:
    config = Path(__file__).resolve().parents[1] / ".grok" / "config.toml"
    text = config.read_text(encoding="utf-8")
    assert 'Bash(gh issue close:*)' in text
    assert 'Bash(gh issue reopen:*)' in text


def test_hook_is_registered_on_bash() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".grok" / "hooks" / "workflow.json"
    data = json.loads(workflow.read_text(encoding="utf-8"))
    groups = data["hooks"]["PreToolUse"]
    assert any("Bash" in (g.get("matcher") or "") for g in groups)
    commands = [h["command"] for g in groups for h in g["hooks"]]
    assert any("guard_issue_close.py" in c for c in commands)
