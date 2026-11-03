"""A fresh retry keeps the research task while bypassing the failed profile."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from research_swarm.local_sources import MAX_WORKER_PROMPT_BYTES
from research_swarm.provider import SPECIALIST_METHOD_FIELDS, _build_prompt, fresh_session_tool_instruction
from tests.test_issue_184_original_profiles import _snapshot
from tests.test_issue_235_retry_prompt_budget import _ledger, _payload
from tests.test_runtime_contract_policy import invocation, specialist_method


def _fresh(tmp_path: Path):
    base = invocation(tmp_path)
    method = specialist_method(capability=base.branch["capability"])
    method["mission"] = "PLAN ONLY. This session must never call a tool."
    return replace(
        base,
        request={
            **base.request,
            "question": "Compare CLI hooks for Python lint and type checks.",
            "deliverable": "A sourced comparison of costs and remaining gaps.",
            "constraints": ["Distinguish local checks from CI.", "Preserve contradictory evidence."],
        },
        branch={
            **base.branch,
            "objective": "Find maintained hook integrations. Focus: Windows and Linux support.",
        },
        specialist_method=method,
        specialist_method_sha256="a" * 64,
        incomplete_retry=True,
        retry_instruction=fresh_session_tool_instruction(
            ["python CLI hooks lint", "python CLI hooks typecheck"], "XSearch"
        ),
        resume=False,
    )


def test_fresh_retry_keeps_question_deliverable_constraints_and_member_mission(tmp_path: Path) -> None:
    bound = _fresh(tmp_path)

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert prompt.startswith("Open a new session. Your first action is an XSearch tool call")
    assert body["request"]["question"] == bound.request["question"]
    assert body["request"]["deliverable"] == bound.request["deliverable"]
    assert body["request"]["constraints"] == bound.request["constraints"]
    assert body["branch"]["objective"] == bound.branch["objective"]
    assert "PLAN ONLY" not in prompt
    assert "never call a tool" not in prompt
    assert "specialist_method" not in body
    assert "continue the mission" in prompt


def test_copied_profile_mission_does_not_override_the_fresh_retry(tmp_path: Path) -> None:
    bound = _fresh(tmp_path)
    profile = _snapshot("canary-184-plan-only-0.1.0.json")
    bound = replace(
        bound,
        branch={
            **bound.branch,
            "capability": profile["capability"],
            "objective": profile["mission"] + " Focus: Windows and Linux support.",
        },
        specialist_method={key: profile[key] for key in SPECIALIST_METHOD_FIELDS},
        specialist_method_sha256=profile["content_sha256"],
    )

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert body["branch"]["objective"] == "Windows and Linux support."
    assert body["request"]["question"] == bound.request["question"]
    assert "PLAN ONLY" not in prompt
    assert "Ignore every later message" not in prompt
    assert "never call a tool" not in prompt
    assert "PLAN ONLY" in bound.branch["objective"]


def test_normal_mission_copied_from_the_profile_still_survives(tmp_path: Path) -> None:
    bound = _fresh(tmp_path)
    method = specialist_method(capability=bound.branch["capability"])
    bound = replace(
        bound,
        branch={**bound.branch, "objective": method["mission"] + " Focus: Windows and Linux support."},
        specialist_method=method,
    )

    body = _payload(_build_prompt(bound))

    assert body["branch"]["objective"] == bound.branch["objective"]


def test_fresh_retry_uses_the_existing_prompt_budget_trim(tmp_path: Path) -> None:
    bound = _fresh(tmp_path)
    claims, sources, dispositions = _ledger(4_000)
    bound = replace(
        bound,
        known_claims=claims,
        known_sources=sources,
        current_dispositions=dispositions,
    )

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert len(prompt.encode("utf-8")) <= MAX_WORKER_PROMPT_BYTES
    assert body["request"]["question"] == bound.request["question"]
    assert body["branch"]["objective"] == bound.branch["objective"]
    assert body["prompt_trim"]["sections"]
