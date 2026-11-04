"""Issue #138: live-campaign prepare refuses cells over remaining tokens."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.campaign_policy import CAMPAIGN_TOKEN_CEILING_EXCEEDED
from research_swarm.catalog import capacity_benchmark_pack_sha256
from research_swarm.live_campaign import (
    STAGE_DEPENDENCIES,
    STAGE_KINDS,
    STAGE_ORDER,
    LiveCampaignError,
    LiveCampaignStore,
    live_campaign_sha256,
)
from tests.test_dynamic_runtime_store import capacity_pack


def _request() -> dict:
    return {
        "schema_version": "research-request.v1",
        "question": "What does the primary documentation establish?",
        "deliverable": "A cited report with explicit gaps.",
        "mode": "PANEL",
        "search_plan": {"default": "web_first"},
    }


def _stage(stage_id: str, *, pack: dict | None = None) -> dict:
    payload: dict = {}
    if stage_id == "CAPACITY":
        payload["benchmark_pack"] = pack
    else:
        payload["request"] = _request()
        if stage_id == "C2":
            payload["reserve_requests"] = [_request(), _request()]
    return {
        "stage_id": stage_id,
        "kind": STAGE_KINDS[stage_id],
        "depends_on": list(STAGE_DEPENDENCIES[stage_id]),
        "minimum_provider_sessions": 0,
        "maximum_provider_sessions": 1,
        "acceptance_criteria": [{"criterion_id": f"{stage_id}-ok"}],
        "allowed_terminal_statuses": ["PASS", "FAIL", "BLOCKED", "INCONCLUSIVE"],
        "required_tools": [],
        "input": payload,
    }


def _campaign(*, max_total_tokens: int, pack: dict) -> dict:
    body = {
        "schema_version": "live-campaign.v1",
        "campaign_id": "cmp_budget",
        "version": "1",
        "owner_outcome_id": "outcome-budget",
        "governance_alignment_id": "align-budget",
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "expected_backend_model": "grok-4.6-build",
        "max_total_tokens": max_total_tokens,
        "config": {
            "tool_contract": {"allowed_tools": ["WebSearch", "WebFetch"]},
            "reasoning_effort": "provider_default",
            "memory": False,
            "subagents": False,
            "model_fallback": False,
        },
        "offline_evaluation": {
            "judges": [{"judge_id": "judge-1"}],
            "tools": [],
            "network": False,
            "blinding": True,
            "maximum_total_calls": 0,
        },
        "stages": [_stage(stage_id, pack=pack) for stage_id in STAGE_ORDER],
    }
    body["campaign_sha256"] = live_campaign_sha256(body)
    return body


def _alignment(campaign: dict) -> dict:
    return {
        "schema_version": "live-campaign-alignment.v1",
        "alignment_id": campaign["governance_alignment_id"],
        "owner_outcome_id": campaign["owner_outcome_id"],
        "authorized_campaign": {
            "campaign_id": campaign["campaign_id"],
            "campaign_sha256": campaign["campaign_sha256"],
        },
        "authorization_scope": {
            "provider": campaign["provider"],
            "requested_model": campaign["requested_model"],
            "expected_backend_model": campaign["expected_backend_model"],
            "allowed_tools": list(campaign["config"]["tool_contract"]["allowed_tools"]),
            "reasoning_effort": campaign["config"]["reasoning_effort"],
            "memory": campaign["config"]["memory"],
            "subagents": campaign["config"]["subagents"],
            "model_fallback": campaign["config"]["model_fallback"],
            "offline_judges": {
                "judge_ids": ["judge-1"],
                "tools": [],
                "web": False,
                "blinding": True,
                "maximum_total_calls": 0,
            },
            "stage_ids": list(STAGE_ORDER),
        },
    }


def test_prepare_succeeds_when_budget_fits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = capacity_pack()
    campaign = _campaign(max_total_tokens=1_000_000_000, pack=pack)
    alignment = _alignment(campaign)
    campaign_path = tmp_path / "campaign.json"
    alignment_path = tmp_path / "alignment.json"
    campaign_path.write_bytes(canonical_json(campaign) + b"\n")
    alignment_path.write_bytes(canonical_json(alignment) + b"\n")
    monkeypatch.setenv("RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH", str(alignment_path))
    store = LiveCampaignStore(tmp_path / "archive")
    result = store.prepare_controlled_rehearsal(
        campaign_path=campaign_path,
        alignment_path=alignment_path,
        owner_id="owner",
        runtime_wheel_sha256="a" * 64,
        idempotency_key="prepare-ok",
    )
    assert result["operation"] == "prepare"
    assert result.get("replayed") is False
    roots = list((tmp_path / "archive" / "live-campaigns").glob("*/authorization.v1.json"))
    assert roots, result


def test_prepare_second_cell_uses_remaining_not_full_cap() -> None:
    from research_swarm.live_campaign import _refuse_over_budget_prepare_cells

    pack = capacity_pack()
    campaign = _campaign(max_total_tokens=2_500_000, pack=pack)
    with pytest.raises(LiveCampaignError) as raised:
        _refuse_over_budget_prepare_cells(campaign)
    assert raised.value.code == CAMPAIGN_TOKEN_CEILING_EXCEEDED


def test_prepare_refuses_cells_over_remaining_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = capacity_pack()
    campaign = _campaign(max_total_tokens=1, pack=pack)
    alignment = _alignment(campaign)
    campaign_path = tmp_path / "campaign.json"
    alignment_path = tmp_path / "alignment.json"
    campaign_path.write_bytes(canonical_json(campaign) + b"\n")
    alignment_path.write_bytes(canonical_json(alignment) + b"\n")
    monkeypatch.setenv("RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH", str(alignment_path))
    store = LiveCampaignStore(tmp_path / "archive")
    with pytest.raises(LiveCampaignError) as raised:
        store.prepare_controlled_rehearsal(
            campaign_path=campaign_path,
            alignment_path=alignment_path,
            owner_id="owner",
            runtime_wheel_sha256="a" * 64,
            idempotency_key="prepare-budget",
        )
    assert raised.value.code == CAMPAIGN_TOKEN_CEILING_EXCEEDED
    assert "C0" in raised.value.message or "estimate" in raised.value.message
    assert not (tmp_path / "archive" / "live-campaigns").exists() or not any(
        (tmp_path / "archive" / "live-campaigns").glob("*")
    )


def test_live_campaign_schema_files_are_exact_draft2020() -> None:
    from jsonschema import Draft202012Validator
    from research_swarm.live_campaign import SCHEMA_NAMES

    root = Path(__file__).resolve().parents[1] / "schemas"
    for name in SCHEMA_NAMES:
        payload = json.loads((root / name).read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(payload)
        assert payload.get("additionalProperties") is False
