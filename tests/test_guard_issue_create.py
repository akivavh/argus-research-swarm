"""Issue #38: gh issue create skips ISSUE_TEMPLATE and blank_issues_enabled.

The web UI cannot open a blank issue. The agent files through the API, so
the same repo can accept a title, a body file, and no labels — that is how
#37 landed. These tests pin the local check on that command, not a workflow
that never runs.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_issue_create.py"
_SPEC = importlib.util.spec_from_file_location("guard_issue_create", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard)

_TEMPLATES = Path(__file__).resolve().parents[1] / ".github" / "ISSUE_TEMPLATE"

FILLED_BUG_BODY = """\
## Environment

- **Argus version/commit**: `9400a37`
- **Python version**: 3.13
- **Operating system**: Windows
- **Client**: CLI

## What happened

Issue #37 was created with `gh issue create --title ... --body-file ...`.
It got no template and no labels, and nothing objected.

## Reproduction

```text
gh issue create --title "bare" --body-file body.md
```

## Expected behavior

An agent-filed issue is rejected unless it carries type/bug or type/feature
and a body that answers this template's questions.
"""

FILLED_FAILED_RUN_BODY = """\
## Run identity

- **run_id**: `rs_01M1BP046AQG56F62ZCXZ580E5`
- **mode**: BATCHES
- **Argus version/commit**: `9400a37`
- **operating system**: Windows
- **client**: CLI

## Terminal result

- **state**: failed
- **error**: BLOCKED_PROVIDER_ISOLATION
- **failed_branches codes**: BLOCKED_PROVIDER_ISOLATION
- **contract_emitted**: true

## Required issue packet

Attached `final/issue-packet.md` for this run. Credentials removed.

## Expected vs actual

- **expected**: isolation preflight converges on one owner
- **actual**: concurrent Grok preflight drifted the worktree

## Reproduction notes

`research-swarm run --mode BATCHES` with two overlapping Grok sessions.
"""

FILLED_FEATURE_BODY = """\
## Problem

Agents file issues through `gh` and the web-only templates never see them.

## Proposed outcome

A local PreToolUse hook rejects `gh issue create` without a type label and
without answers to the matching template's questions.

## Existing path and gap

`.github/ISSUE_TEMPLATE/config.yml` sets `blank_issues_enabled: false`. That
only binds github.com. `gh issue create` ignores it.

## Source-first and security impact

No runtime, isolation, or spend change. The hook reads the command and the
body file; it does not call GitHub.

## Acceptance criteria

- `gh issue create` without `type/bug` or `type/feature` is denied
- a body that is the unfilled template is denied
- a labeled body that answers the questions is allowed
"""


def _reason(command: str, cwd: Path | None = None) -> str | None:
    return guard.evaluate(command, cwd=cwd)


def test_headings_are_the_template_questions() -> None:
    """The guard asks what the templates ask, not a parallel questionnaire."""
    bug = (_TEMPLATES / "bug_report.md").read_text(encoding="utf-8")
    failed = (_TEMPLATES / "failed_run.md").read_text(encoding="utf-8")
    feature = (_TEMPLATES / "feature_request.md").read_text(encoding="utf-8")
    for heading in guard.BUG_HEADINGS:
        assert f"## {heading}" in bug
    for heading in guard.FAILED_RUN_HEADINGS:
        assert f"## {heading}" in failed
    for heading in guard.FEATURE_HEADINGS:
        assert f"## {heading}" in feature


def test_bare_create_like_issue_37_is_denied(tmp_path: Path) -> None:
    """#37 was filed with title + body-file and no labels. That is the leak."""
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    reason = _reason(f'gh issue create --title "bare" --body-file "{body}"')
    assert reason is not None
    assert "type/bug" in reason or "type/feature" in reason


def test_priority_label_alone_is_not_a_type(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    reason = _reason(
        f'gh issue create --title "bare" --label P2 --body-file "{body}"'
    )
    assert reason is not None
    assert "type/bug" in reason or "type/feature" in reason


def test_labeled_bug_with_answers_is_allowed(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    assert (
        _reason(
            f'gh issue create --title "[bug] api skips templates" '
            f'--label type/bug --body-file "{body}"'
        )
        is None
    )


def test_comma_separated_labels_are_read(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    assert (
        _reason(
            f'gh issue create --label "type/bug,P2" --title "x" '
            f'--body-file "{body}"'
        )
        is None
    )


def test_short_flags_are_read(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    assert (
        _reason(f'gh issue create -l type/bug -t "x" -F "{body}"') is None
    )


def test_inline_body_with_answers_is_allowed() -> None:
    assert (
        _reason(
            'gh issue create --label type/bug --title "x" '
            f"--body {json.dumps(FILLED_BUG_BODY)}"
        )
        is None
    )


def test_unfilled_bug_template_is_denied(tmp_path: Path) -> None:
    skeleton = (_TEMPLATES / "bug_report.md").read_text(encoding="utf-8")
    body = tmp_path / "issue.md"
    body.write_text(skeleton, encoding="utf-8")
    reason = _reason(
        f'gh issue create --label type/bug --title "x" --body-file "{body}"'
    )
    assert reason is not None
    assert "Environment" in reason or "preguntas" in reason.lower() or "questions" in reason.lower() or "What happened" in reason


def test_headings_without_answers_are_denied() -> None:
    empty = """\
## Environment

## What happened

## Reproduction

## Expected behavior
"""
    reason = _reason(
        f'gh issue create --label type/bug --title "x" --body {json.dumps(empty)}'
    )
    assert reason is not None


def test_feature_body_on_bug_label_is_denied(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_FEATURE_BODY, encoding="utf-8")
    reason = _reason(
        f'gh issue create --label type/bug --title "x" --body-file "{body}"'
    )
    assert reason is not None


def test_labeled_feature_with_answers_is_allowed(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_FEATURE_BODY, encoding="utf-8")
    assert (
        _reason(
            f'gh issue create --label type/feature --title "[feature] x" '
            f'--body-file "{body}"'
        )
        is None
    )


def test_failed_run_label_requires_failed_run_questions(tmp_path: Path) -> None:
    bug_body = tmp_path / "bug.md"
    bug_body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    reason = _reason(
        f'gh issue create --label type/bug --label err/isolation-race '
        f'--title "x" --body-file "{bug_body}"'
    )
    assert reason is not None
    assert "Run identity" in reason

    run_body = tmp_path / "run.md"
    run_body.write_text(FILLED_FAILED_RUN_BODY, encoding="utf-8")
    assert (
        _reason(
            f'gh issue create --label type/bug --label err/isolation-race '
            f'--title "x" --body-file "{run_body}"'
        )
        is None
    )


def test_missing_body_is_denied() -> None:
    reason = _reason('gh issue create --label type/bug --title "x"')
    assert reason is not None


def test_web_flag_is_allowed() -> None:
    """`--web` is the UI path; templates and blank_issues_enabled already bind it."""
    assert _reason("gh issue create --web") is None


def test_unrelated_bash_is_allowed() -> None:
    assert _reason("python scripts/verify_gate.py") is None
    assert _reason("gh issue view 38") is None
    assert _reason("gh pr create --title x --body y") is None


def test_issue_new_alias_is_also_checked(tmp_path: Path) -> None:
    body = tmp_path / "issue.md"
    body.write_text(FILLED_BUG_BODY, encoding="utf-8")
    reason = _reason(f'gh issue new --title "bare" --body-file "{body}"')
    assert reason is not None


def test_hook_is_registered_on_bash() -> None:
    workflow = (
        Path(__file__).resolve().parents[1] / ".grok" / "hooks" / "workflow.json"
    )
    data = json.loads(workflow.read_text(encoding="utf-8"))
    groups = data["hooks"]["PreToolUse"]
    assert any("Bash" in (g.get("matcher") or "") for g in groups)
    commands = [h["command"] for g in groups for h in g["hooks"]]
    assert any("guard_issue_create.py" in c for c in commands)


def test_gh_api_issues_title_is_denied() -> None:
    """Issue #54: `gh api repos/o/r/issues -f title=` is not `gh issue create`."""
    reason = _reason(
        "gh api repos/akivavh/argus-research-swarm/issues -f title=bare"
    )
    assert reason is not None
    assert "type/bug" in reason or "type/feature" in reason


def test_gh_api_pulls_files_is_not_an_issue_create() -> None:
    assert (
        _reason("gh api repos/akivavh/argus-research-swarm/pulls/50/files")
        is None
    )


def test_mcp_issue_write_create_without_type_is_denied() -> None:
    reason = guard.evaluate_mcp(
        "github__issue_write",
        {
            "method": "create",
            "owner": "akivavh",
            "repo": "argus-research-swarm",
            "title": "bare",
            "body": FILLED_BUG_BODY,
        },
    )
    assert reason is not None
    assert "type/bug" in reason or "type/feature" in reason


def test_mcp_issue_write_create_with_template_is_allowed() -> None:
    assert (
        guard.evaluate_mcp(
            "github__issue_write",
            {
                "method": "create",
                "title": "[bug] api skips templates",
                "labels": ["type/bug", "P2"],
                "body": FILLED_BUG_BODY,
            },
        )
        is None
    )


def test_mcp_issue_write_update_without_create_is_not_this_hook() -> None:
    assert (
        guard.evaluate_mcp(
            "github__issue_write",
            {"method": "update", "state": "closed", "issue_number": 54},
        )
        is None
    )
