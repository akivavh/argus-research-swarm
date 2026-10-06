"""Issue #235: a lens retry must stay inside the provider prompt budget.

Attempt 3 of a panel lens carried the peer ledger (known_sources,
current_dispositions, known_claims) and crossed MAX_WORKER_PROMPT_BYTES.
A retry trims that carried material and records the trim. A prompt that
still does not fit leaves a per-section byte manifest on the attempt.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.local_sources import MAX_WORKER_PROMPT_BYTES
from research_swarm.provider import (
    GrokCLIProvider,
    ProviderError,
    ProviderInvocation,
    _build_prompt,
    physical_attempt_slug,
)
from tests.test_runtime_contract_policy import catalog_result, invocation


def _ledger(count: int) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    claims = tuple(
        {"claim_id": f"claim:{index}", "text": "n" * 400}
        for index in range(count)
    )
    sources = tuple(
        {
            "source_id": f"source:{index}",
            "title": "t" * 180,
            "url": f"https://example.invalid/sources/{index}",
        }
        for index in range(count // 2)
    )
    dispositions = tuple(
        {
            "claim_id": f"claim:{index}",
            "disposition": "unknown",
            "note": "d" * 180,
        }
        for index in range(count)
    )
    return claims, sources, dispositions


def _retry(tmp_path: Path, *, count: int) -> ProviderInvocation:
    claims, sources, dispositions = _ledger(count)
    base = invocation(tmp_path)
    return ProviderInvocation(
        run_id=base.run_id,
        attempt_id="attempt:branch:roster:example:3",
        session_id=base.session_id,
        branch=dict(base.branch),
        request=dict(base.request),
        known_claims=claims,
        known_sources=sources,
        current_dispositions=dispositions,
        incomplete_retry=True,
        retry_instruction="This lens stopped without using tools.",
        trace_dir=tmp_path,
    )


def _payload(prompt: str) -> dict[str, Any]:
    marker = prompt.find("\n\n{")
    assert marker >= 0
    return json.loads(prompt[marker + 2 :])


def test_incomplete_retry_trims_carried_ledger_under_the_provider_budget(
    tmp_path: Path,
) -> None:
    bound = _retry(tmp_path, count=4_000)
    untrimmed = len(_build_prompt(
        ProviderInvocation(
            run_id=bound.run_id,
            attempt_id=bound.attempt_id,
            session_id=bound.session_id,
            branch=dict(bound.branch),
            request=dict(bound.request),
            known_claims=bound.known_claims,
            known_sources=bound.known_sources,
            current_dispositions=bound.current_dispositions,
            incomplete_retry=False,
            trace_dir=tmp_path,
        )
    ).encode("utf-8"))
    assert untrimmed > MAX_WORKER_PROMPT_BYTES

    prompt = _build_prompt(bound)
    assert len(prompt.encode("utf-8")) <= MAX_WORKER_PROMPT_BYTES
    recorded = _payload(prompt)["prompt_trim"]
    assert recorded["limit_bytes"] == MAX_WORKER_PROMPT_BYTES
    changed = recorded["sections"]
    assert changed
    assert any(row["before_bytes"] > row["after_bytes"] for row in changed)
    assert {row["section"] for row in changed} <= {
        "known_sources",
        "current_dispositions",
        "known_claims",
        "failed_lots",
        "prior_research_record",
    }


def test_over_budget_prompt_records_a_section_manifest(tmp_path: Path) -> None:
    base = invocation(tmp_path)
    question = "q" * (MAX_WORKER_PROMPT_BYTES + 50_000)
    bound = ProviderInvocation(
        run_id=base.run_id,
        attempt_id=base.attempt_id,
        session_id=base.session_id,
        branch=dict(base.branch),
        request={**dict(base.request), "question": question},
        incomplete_retry=True,
        retry_instruction="This lens stopped without using tools.",
        trace_dir=tmp_path,
    )

    def runner(command: list[str], **_: object) -> None:
        raise AssertionError("Grok CLI must not be invoked for an over-budget prompt")

    def catalog(command: list[str], **_: object):
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=runner,
        catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)

    assert captured.value.code == "PROMPT_EXCEEDS_PROVIDER_BUDGET"
    sections = captured.value.details["sections"]
    assert isinstance(sections, dict)
    assert sections["request"] > MAX_WORKER_PROMPT_BYTES
    assert sum(sections.values()) == captured.value.details["prompt_bytes"]
    attempt_dir = tmp_path / physical_attempt_slug(bound.attempt_id)
    manifest = json.loads((attempt_dir / "prompt-sections.v1.json").read_text(encoding="utf-8"))
    assert manifest["sections"] == sections
    assert (attempt_dir / "prompt.md").is_file()
