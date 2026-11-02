"""Prompt projection and trimming preserve canonical evidence dependencies."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from research_swarm.local_sources import MAX_WORKER_PROMPT_BYTES
from research_swarm.provider import GrokCLIProvider, ProviderError, _build_prompt, physical_attempt_slug
from tests.test_issue_235_retry_prompt_budget import _payload
from tests.test_issue_266_branch_prompt_budget import PARENT, PEER, _context
from tests.test_runtime_contract_policy import catalog_result


@pytest.mark.parametrize("proposal", [True, False])
def test_lens_claim_retains_support_deduplicated_under_another_lens(
    tmp_path: Path, proposal: bool
) -> None:
    bound = _context(tmp_path, proposal=proposal)
    bound = replace(
        bound,
        known_evidence=(
            {"evidence_id": "evidence:own", "claim_id": "claim:own", "source_id": "source:peer"},
        ),
        known_sources=(
            {"source_id": "source:peer", "branch_id": PEER, "parent_source_id": "source:peer-parent"},
            {"source_id": "source:peer-parent", "branch_id": PEER},
            {"source_id": "source:own", "branch_id": PARENT},
            {"source_id": "source:unrelated", "branch_id": PEER},
        ),
        **({} if proposal else {
            "incomplete_retry": True,
            "contract_retry_code": "SOURCE_PARENT_MISSING",
        }),
    )

    body = _payload(_build_prompt(bound))

    assert {row["source_id"] for row in body["known_sources"]} == {
        "source:own", "source:peer", "source:peer-parent"
    }
    # The canonical claim has no source_id: its evidence row supplies the link.
    assert "source_id" not in body["known_claims"][0]
    assert len(bound.known_sources) == 4


def _oversized_context(tmp_path: Path):
    bound = _context(tmp_path, proposal=True)
    count = 4_000
    return replace(
        bound,
        branch={
            **bound.branch,
            "root_claim_id": "claim:3999",
            "source_ids": ["source:3999"],
        },
        known_claims=tuple(
            {
                "claim_id": f"claim:{index}", "text": "n" * 400,
                "owner_branch_id": PARENT,
                "parent_claim_id": "claim:3998" if index == 3999 else None,
            }
            for index in range(count)
        ),
        known_sources=tuple(
            {
                "source_id": f"source:{index}", "title": "t" * 500,
                "url": f"https://example.invalid/{index}", "branch_id": PARENT,
                "parent_source_id": "source:3997" if index == 3998 else None,
            }
            for index in range(count)
        ),
        current_dispositions=tuple(
            {"claim_id": f"claim:{index}", "disposition": "unknown", "note": "d" * 180}
            for index in range(count)
        ),
    )


def test_active_trim_preserves_explicit_root_and_its_dependency_closure(tmp_path: Path) -> None:
    bound = _oversized_context(tmp_path)

    prompt = _build_prompt(bound)
    body = _payload(prompt)

    assert len(prompt.encode("utf-8")) <= MAX_WORKER_PROMPT_BYTES
    assert body["prompt_trim"]["sections"]  # Exercise the actual size reduction.
    assert {"claim:3999", "claim:3998"} <= {
        row["claim_id"] for row in body["known_claims"]
    }
    assert "source:3999" in {row["source_id"] for row in body["known_sources"]}
    assert body["branch"]["root_claim_id"] == "claim:3999"


def test_active_trim_preserves_support_for_every_retained_canonical_claim(tmp_path: Path) -> None:
    bound = _oversized_context(tmp_path)
    bound = replace(
        bound,
        known_evidence=tuple(
            {"evidence_id": f"evidence:{index}", "claim_id": f"claim:{index}", "source_id": f"source:{index}"}
            for index in range(4_000)
        ),
    )

    body = _payload(_build_prompt(bound))

    assert body["prompt_trim"]["sections"]
    source_ids = {row["source_id"] for row in body["known_sources"]}
    claim_ids = {row["claim_id"] for row in body["known_claims"]}
    assert {"claim:3999", "claim:3998"} <= claim_ids
    assert {"source:3999", "source:3998", "source:3997"} <= source_ids
    assert {row["source_id"] for row in bound.known_evidence if row["claim_id"] in claim_ids} <= source_ids
    assert all(row["claim_id"] in claim_ids for row in body["current_dispositions"])


def test_irreducible_root_support_is_rejected_and_retained_in_the_attempt(tmp_path: Path) -> None:
    bound = _context(tmp_path, proposal=True)
    bound = replace(
        bound,
        known_sources=(
            {"source_id": "source:own", "branch_id": PARENT, "title": "x" * MAX_WORKER_PROMPT_BYTES},
        ),
        known_evidence=(
            {"evidence_id": "evidence:own", "claim_id": "claim:own", "source_id": "source:own"},
        ),
    )

    def runner(*_args, **_kwargs):
        raise AssertionError("Irreducible context must not launch a worker")

    def catalog(command, **_kwargs):
        return catalog_result(command)

    provider = GrokCLIProvider(
        runner=runner, catalog_runner=catalog,
        allow_unisolated_test_provider=True,
    )
    with pytest.raises(ProviderError) as captured:
        provider.invoke(bound)

    assert captured.value.code == "PROMPT_EXCEEDS_PROVIDER_BUDGET"
    attempt = tmp_path / physical_attempt_slug(bound.attempt_id)
    prompt = (attempt / "prompt.md").read_text(encoding="utf-8")
    body = _payload(prompt)
    assert [row["source_id"] for row in body["known_sources"]] == ["source:own"]
    assert [row["claim_id"] for row in body["known_claims"]] == ["claim:own"]
    manifest = json.loads((attempt / "prompt-sections.v1.json").read_text(encoding="utf-8"))
    assert manifest["sections"] == captured.value.details["sections"]
    assert not (attempt / "command.json").exists()
