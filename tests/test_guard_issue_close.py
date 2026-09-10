"""Issue #37: GitHub closing keywords in a PR body close the issue on merge.

The previous pre-merge check searched for closes|fixes|resolves and gave a
clean bill to `Does not close #33.` — GitHub's list has nine words, and it
does not parse the negation. These tests pin the full list and the sentence
that actually closed #32 and #33.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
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
    assert 'Bash(gh issue close:*)' not in text
    assert guard.evaluate('gh issue close 33 --reason completed --comment "Verified merged change"') is None
    assert 'Bash(gh issue reopen:*)' in text


def test_hook_is_registered_on_bash() -> None:
    workflow = Path(__file__).resolve().parents[1] / ".grok" / "hooks" / "workflow.json"
    data = json.loads(workflow.read_text(encoding="utf-8"))
    groups = data["hooks"]["PreToolUse"]
    assert any("Bash" in (g.get("matcher") or "") for g in groups)
    commands = [h["command"] for g in groups for h in g["hooks"]]
    assert any("guard_issue_close.py" in c for c in commands)


def test_permission_deny_covers_gh_api_issues_and_pulls() -> None:
    """Issue #54: gh api PATCH .../issues/N is not `gh issue close`."""
    config = Path(__file__).resolve().parents[1] / ".grok" / "config.toml"
    text = config.read_text(encoding="utf-8")
    assert "Bash(gh api *issues*)" in text
    assert "Bash(gh api *pulls*)" in text


def test_hook_matcher_covers_measured_mcp_tool_names() -> None:
    """Measured 2026-09-03: PreToolUse toolName is `server__tool`, not `use_tool`.

    Grok dropped a matcher containing bare `*` globs. Unanchored literals
    match `github__issue_write` because `issue_write` is a substring.
    """
    workflow = Path(__file__).resolve().parents[1] / ".grok" / "hooks" / "workflow.json"
    data = json.loads(workflow.read_text(encoding="utf-8"))
    matchers = " ".join(g.get("matcher") or "" for g in data["hooks"]["PreToolUse"])
    for name in (
        "issue_write",
        "create_pull_request",
        "update_pull_request",
        "merge_pull_request",
    ):
        assert name in matchers, name


def test_gh_pr_merge_body_with_keyword_is_denied() -> None:
    reason = guard.evaluate('gh pr merge 50 --squash --body "fixes #54"')
    assert reason is not None
    assert "fixes #54" in reason.lower()


def test_gh_pr_merge_without_keyword_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        guard, "_remote_pr_fields", lambda number, cwd: ("title", "Refs #54"), raising=False
    )
    assert guard.evaluate("gh pr merge 50 --squash") is None


def test_gh_api_pulls_files_passes_the_hook() -> None:
    """Reading via gh api still passes the hook. The deny stops the command;
    documented read path is `gh pr view` / `gh pr diff`.
    """
    assert (
        guard.evaluate("gh api repos/akivavh/argus-research-swarm/pulls/50/files")
        is None
    )


def test_gh_pr_create_fill_with_closing_commit_is_denied(tmp_path: Path) -> None:
    repo = _repo_with_commit(tmp_path, "closes #54")
    reason = guard.evaluate("gh pr create --fill --base main", cwd=repo)
    assert reason is not None
    assert "closes #54" in reason.lower()


def test_gh_pr_create_fill_with_refs_commit_is_allowed(tmp_path: Path) -> None:
    repo = _repo_with_commit(tmp_path, "Refs #54")
    assert guard.evaluate("gh pr create --fill --base main", cwd=repo) is None


def test_mcp_issue_write_closed_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__issue_write",
        {
            "method": "update",
            "owner": "akivavh",
            "repo": "argus-research-swarm",
            "issue_number": 54,
            "state": "closed",
        },
    )
    assert reason is not None
    assert "cerrar" in reason.lower() or "closed" in reason.lower()


def test_mcp_issue_write_open_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__issue_write",
        {"method": "update", "state": "open", "issue_number": 54},
    )
    assert reason is not None


def test_mcp_create_pull_request_body_with_keyword_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__create_pull_request",
        {"title": "x", "body": "Does not close #33.", "head": "feat", "base": "main"},
    )
    assert reason is not None
    assert "close #33" in reason.lower()


def test_mcp_update_pull_request_body_with_keyword_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__update_pull_request",
        {"pull_number": 50, "body": "fixes #54"},
    )
    assert reason is not None
    assert "fixes #54" in reason.lower()


def test_mcp_merge_pull_request_message_with_keyword_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__merge_pull_request",
        {"pullNumber": 50, "commit_message": "fixes #54"},
    )
    assert reason is not None
    assert "fixes #54" in reason.lower()


def test_mcp_merge_pull_request_without_keyword_is_allowed() -> None:
    assert (
        guard.evaluate_mcp(
            "github__merge_pull_request",
            {"pullNumber": 50, "merge_method": "merge"},
        )
        is None
    )


def test_mcp_envelope_payload_shape_is_denied() -> None:
    """The measured PreToolUse payload wraps args in toolInput.tool_input."""
    payload = {
        "hookEventName": "pre_tool_use",
        "toolName": "github__issue_write",
        "toolInput": {
            "tool_name": "github__issue_write",
            "tool_input": {
                "method": "update",
                "state": "closed",
                "issue_number": 54,
            },
        },
    }
    reason = guard.evaluate_payload(payload)
    assert reason is not None


# PR #149 (session 01a08c7b): create used an unquoted --body-file; merge was
# `gh pr merge 149 --merge` with no local body. GitHub honoured
# `This PR does not close #101` in the remote PR body.
_PR149_BODY = (
    "Arm P (PANEL 4/8 on vs off, ~96M tokens) is postponed. "
    "This PR does not close #101.\n\nRefs #101\n"
)
_PR149_CREATE = (
    "gh pr create --base main --head feat/issue-101-unresolved-role-inherit "
    '--title "Inherit unresolvable proposal role from the proposer" '
    "--body-file {body}"
)
_PR149_MERGE = "gh pr merge 149 --merge"


def _hook_stdin(payload: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=20,
        check=False,
    )


def test_pr149_create_body_file_does_not_close_is_denied(tmp_path: Path) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text(_PR149_BODY, encoding="utf-8")
    reason = guard.evaluate(_PR149_CREATE.format(body=body))
    assert reason is not None
    assert "close #101" in reason.lower()


def test_pr149_create_unreadable_body_file_is_denied(tmp_path: Path) -> None:
    missing = tmp_path / "missing-pr-body.md"
    reason = guard.evaluate(_PR149_CREATE.format(body=missing))
    assert reason is not None
    assert "unreadable" in reason.lower()


def test_pr149_merge_denies_remote_body_with_does_not_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        guard,
        "_remote_pr_fields",
        lambda number, cwd: ("Inherit unresolvable proposal role from the proposer", _PR149_BODY),
        raising=False,
    )
    reason = guard.evaluate(_PR149_MERGE)
    assert reason is not None
    assert "close #101" in reason.lower()


def test_pr149_merge_denies_when_remote_body_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        guard, "_remote_pr_fields", lambda number, cwd: None, raising=False
    )
    reason = guard.evaluate(_PR149_MERGE)
    assert reason is not None
    assert "unreadable" in reason.lower()


def test_stdin_hook_denies_pr149_create_body_file(tmp_path: Path) -> None:
    body = tmp_path / "pr-body.md"
    body.write_text(_PR149_BODY, encoding="utf-8")
    proc = _hook_stdin(
        {
            "hookEventName": "pre_tool_use",
            "toolName": "run_terminal_command",
            "toolInput": {
                "command": _PR149_CREATE.format(body=body),
                "description": "Create PR for inherit-role change without autoclose",
            },
            "cwd": str(tmp_path),
        }
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["decision"] == "deny"
    assert "close #101" in data["reason"].lower()


def test_stdin_hook_denies_pr149_create_unreadable_body_file(tmp_path: Path) -> None:
    proc = _hook_stdin(
        {
            "hookEventName": "pre_tool_use",
            "toolName": "run_terminal_command",
            "toolInput": {
                "command": _PR149_CREATE.format(body=tmp_path / "missing-pr-body.md"),
            },
            "cwd": str(tmp_path),
        }
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout or "{}")
    assert data.get("decision") == "deny"
    assert "unreadable" in data.get("reason", "").lower()


def test_stdin_hook_denies_pr149_merge_remote_does_not_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        guard,
        "_remote_pr_fields",
        lambda number, cwd: ("t", _PR149_BODY),
        raising=False,
    )
    payload = {
        "hookEventName": "pre_tool_use",
        "toolName": "run_terminal_command",
        "toolInput": {"command": _PR149_MERGE},
        "cwd": ".",
    }
    reason = guard.evaluate_payload(payload)
    assert reason is not None
    assert "close #101" in reason.lower()


def test_remaining_experiment_refs_is_allowed() -> None:
    assert (
        guard.find_closing_refs("Remaining experiment tracked in Refs #101") == []
    )


_PR152_NOARG_MERGE = "gh pr merge --merge"


def test_pr152_noarg_merge_denied_even_with_dangerous_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real merge used for PR #152: no PR number, so remote body is never read."""
    monkeypatch.setattr(
        guard,
        "_remote_pr_fields",
        lambda number, cwd: ("t", _PR149_BODY),
        raising=False,
    )
    reason = guard.evaluate(_PR152_NOARG_MERGE)
    assert reason is not None
    assert "gh pr merge n" in reason.lower()


@pytest.mark.parametrize(
    "command",
    (
        "gh pr merge --merge",
        "gh pr merge",
        "gh pr merge feat/codex-guard-pr-autoclose --merge",
        "gh pr merge https://github.com/akivavh/argus-research-swarm/pull/152 --merge",
        "gh pr merge --squash 50",
    ),
)
def test_unsupported_merge_forms_are_denied(command: str) -> None:
    reason = guard.evaluate(command)
    assert reason is not None
    assert "gh pr merge n" in reason.lower()


def test_stdin_hook_denies_noarg_merge() -> None:
    proc = _hook_stdin(
        {
            "hookEventName": "pre_tool_use",
            "toolName": "run_terminal_command",
            "toolInput": {"command": _PR152_NOARG_MERGE},
            "cwd": ".",
        }
    )
    assert proc.returncode == 0
    data = json.loads(proc.stdout or "{}")
    assert data.get("decision") == "deny"
    assert "gh pr merge n" in data.get("reason", "").lower()


def test_remote_pr_fields_parses_gh_color_json() -> None:
    """Measured Windows `gh pr view --json`: stdout is ANSI-colored, rc=0."""
    colored = (
        "\x1b[1;37m{\x1b[m\n"
        '  \x1b[1;34m"title"\x1b[m\x1b[1;37m:\x1b[m \x1b[32m"t"\x1b[m\x1b[1;37m,\x1b[m\n'
        '  \x1b[1;34m"body"\x1b[m\x1b[1;37m:\x1b[m \x1b[32m"Remaining experiment tracked in Refs #101"\x1b[m\n'
        "\x1b[1;37m}\x1b[m\n"
    )
    fields = guard._parse_pr_view_stdout(colored)
    assert fields == ("t", "Remaining experiment tracked in Refs #101")


def _repo_with_commit(tmp_path: Path, message: str) -> Path:
    import os
    import subprocess

    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t.test",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t.test",
    }

    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", *args],
            cwd=repo,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )

    git("init", "-b", "main")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    git("add", "a.txt")
    git("commit", "-m", "init")
    git("checkout", "-b", "feat")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    git("add", "b.txt")
    git("commit", "-m", message)
    return repo
