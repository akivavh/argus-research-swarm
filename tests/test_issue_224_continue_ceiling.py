"""Issue #224: continue keeps the parent's explicit per-run ceiling.

The sealed budget is per run. A continuation copies the parent's full
explicit ``max_total_tokens`` and does not subtract tokens already spent.
A caller-supplied ceiling replaces it, and the response warns when that
drops the parent's explicit ceiling.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.cli import main
from research_swarm.service import ResearchService, ServiceError
from research_swarm.usage_budget import (
    DEFAULT_USAGE_CEILING_TOKENS,
    continuation_ceiling_notice,
    inherit_parent_explicit_ceiling,
)
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from tests.test_cli_mcp import FakeService

PARENT_CEILING = 18_000_000


def _service(tmp_path: Path) -> tuple[ResearchService, dict[str, Any]]:
    ensure_minimal_roster_profile(tmp_path)
    roster = minimal_qualified_roster(roster_id="issue-224-roster")
    service = ResearchService(
        root=tmp_path, owner_id="owner", client_id="codex", launcher=lambda _: None
    )
    return service, roster


def _sealed_request(root: Path, run_id: str) -> dict[str, Any]:
    return json.loads(
        (root / "runs" / run_id / "request.v1.json").read_text(encoding="utf-8")
    )


def test_inherit_copies_the_full_explicit_ceiling_not_the_remainder() -> None:
    parent = {
        "usage_budget": {
            "max_total_tokens": PARENT_CEILING,
            "ceiling_source": "explicit",
            "acknowledge_over_estimate": True,
        }
    }
    updated, inherited = inherit_parent_explicit_ceiling(
        {"question": "q", "deliverable": "d"},
        parent,
    )
    assert inherited is True
    assert updated["usage_budget"] == {"max_total_tokens": PARENT_CEILING}


def test_continue_seals_the_inherited_explicit_ceiling(tmp_path: Path) -> None:
    service, roster = _service(tmp_path)
    started = service.start_research(
        {
            "question": "What does the primary page establish?",
            "deliverable": "A cited note.",
            "usage_budget": {
                "max_total_tokens": PARENT_CEILING,
                "acknowledge_over_estimate": True,
            },
        },
        idempotency_key="parent-explicit",
        roster=roster,
    )
    continued = service.continue_research(
        started["run_id"],
        {"question": "What remains unresolved?", "deliverable": "A cited note."},
        idempotency_key="child-inherited",
        roster=roster,
    )
    sealed = _sealed_request(tmp_path, continued["run_id"])
    assert sealed["usage_budget"]["max_total_tokens"] == PARENT_CEILING
    assert sealed["usage_budget"]["ceiling_source"] == "explicit"
    assert sealed["usage_budget"]["acknowledge_over_estimate"] is False
    notice = continued["usage_ceiling"]
    assert notice["applied"] == "inherited"
    assert notice["max_total_tokens"] == PARENT_CEILING
    assert notice["ceiling_source"] == "explicit"
    assert notice["warning"] is None


def test_caller_ceiling_replaces_the_parent_and_warns(tmp_path: Path) -> None:
    service, roster = _service(tmp_path)
    started = service.start_research(
        {
            "question": "What does the primary page establish?",
            "deliverable": "A cited note.",
            "usage_budget": {"max_total_tokens": PARENT_CEILING},
        },
        idempotency_key="parent-explicit",
        roster=roster,
    )
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains unresolved?",
            "deliverable": "A cited note.",
            "usage_budget": {"max_total_tokens": 12_000_000},
        },
        idempotency_key="child-override",
        roster=roster,
    )
    sealed = _sealed_request(tmp_path, continued["run_id"])
    assert sealed["usage_budget"]["max_total_tokens"] == 12_000_000
    assert sealed["usage_budget"]["ceiling_source"] == "explicit"
    notice = continued["usage_ceiling"]
    assert notice["applied"] == "explicit"
    assert notice["warning"]
    assert "18,000,000" in notice["warning"] or "18000000" in notice["warning"]
    assert "not carried over" in notice["warning"]


def test_restating_the_same_ceiling_does_not_warn(tmp_path: Path) -> None:
    service, roster = _service(tmp_path)
    started = service.start_research(
        {
            "question": "What does the primary page establish?",
            "deliverable": "A cited note.",
            "usage_budget": {"max_total_tokens": PARENT_CEILING},
        },
        idempotency_key="parent-explicit",
        roster=roster,
    )
    continued = service.continue_research(
        started["run_id"],
        {
            "question": "What remains unresolved?",
            "deliverable": "A cited note.",
            "usage_budget": {"max_total_tokens": PARENT_CEILING},
        },
        idempotency_key="child-same",
        roster=roster,
    )
    notice = continued["usage_ceiling"]
    assert notice["applied"] == "explicit"
    assert notice["max_total_tokens"] == PARENT_CEILING
    assert notice["warning"] is None


def test_default_parent_ceiling_stays_the_default(tmp_path: Path) -> None:
    service, roster = _service(tmp_path)
    started = service.start_research(
        {"question": "What does the primary page establish?", "deliverable": "A cited note."},
        idempotency_key="parent-default",
        roster=roster,
    )
    continued = service.continue_research(
        started["run_id"],
        {"question": "What remains unresolved?", "deliverable": "A cited note."},
        idempotency_key="child-default",
        roster=roster,
    )
    sealed = _sealed_request(tmp_path, continued["run_id"])
    assert sealed["usage_budget"]["ceiling_source"] == "default"
    assert sealed["usage_budget"]["max_total_tokens"] == DEFAULT_USAGE_CEILING_TOKENS
    notice = continued["usage_ceiling"]
    assert notice["applied"] == "default"
    assert notice["warning"] is None


def test_unreadable_explicit_parent_ceiling_warns_and_uses_the_default() -> None:
    notice = continuation_ceiling_notice(
        sealed_budget={
            "max_total_tokens": DEFAULT_USAGE_CEILING_TOKENS,
            "ceiling_source": "default",
            "acknowledge_over_estimate": False,
        },
        parent_request={"usage_budget": {"ceiling_source": "explicit"}},
        inherited=False,
    )
    assert notice["applied"] == "default"
    assert notice["warning"]
    assert "could not be read" in notice["warning"]


def test_cli_continue_max_total_tokens_sets_the_caller_ceiling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = FakeService()
    code = main(
        [
            "continue",
            "rs_parent",
            "--question",
            "What remains unresolved?",
            "--mode",
            "SINGLE",
            "--idempotency-key",
            "child-flag",
            "--roster-sha256",
            "abc",
            "--max-total-tokens",
            "18000000",
        ],
        service=service,  # type: ignore[arg-type]
    )
    assert code == 0
    assert capsys.readouterr().err == ""
    name, args, _kwargs = service.calls[0]
    assert name == "continue_research"
    assert args[1]["usage_budget"]["max_total_tokens"] == PARENT_CEILING


def test_cli_continue_flag_conflicts_with_request_ceiling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    service = FakeService()
    code = main(
        [
            "continue",
            "rs_parent",
            "--request",
            json.dumps(
                {
                    "question": "What remains unresolved?",
                    "deliverable": "A cited note.",
                    "usage_budget": {"max_total_tokens": 12_000_000},
                }
            ),
            "--idempotency-key",
            "child-conflict",
            "--roster-sha256",
            "abc",
            "--max-total-tokens",
            "18000000",
        ],
        service=service,  # type: ignore[arg-type]
    )
    assert code == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "INVALID_REQUEST"
    assert service.calls == []
