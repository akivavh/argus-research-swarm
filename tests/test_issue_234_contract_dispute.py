"""Issue #234: contract-dispute preset, neutral queries, redaction notice."""

from __future__ import annotations

import json
from pathlib import Path

from research_swarm.client_catalog import ClientCatalog
from research_swarm.models import validate_specialist_profile_snapshot
from research_swarm.team_presets import (
    load_shipped_profiles,
    preset_content_sha256,
    validate_team_preset,
)
from scripts.measure_mcp_surface import measure
from tests.test_issue_189_mcp_layers import SURFACE_LIMIT_BYTES

_PRESET_ID = "contract-dispute"
_OWNER_KEYS = [
    "jurisdiction",
    "provider",
    "contract_dates",
    "promised_vs_written",
    "as_of",
]
_MEMBERS = ["regulator", "provider", "outcomes", "verifier"]
_CAPABILITIES = [
    "PRIMARY_DOC_ANALYSIS",
    "PRIMARY_DOC_ANALYSIS",
    "SOURCE_TRACE",
    "ADVERSARIAL_CHECK",
]
_FORBIDDEN = ("shop", "live price", "purchasable", "germany", "berlin")


def test_contract_dispute_ships_with_neutral_queries_and_redaction() -> None:
    catalog = ClientCatalog(Path("unused-archive-does-not-need-to-exist"))
    fetched = catalog.get_preset(_PRESET_ID)
    preset = validate_team_preset(json.loads(json.dumps(fetched["preset"])))
    assert preset["content_sha256"] == preset_content_sha256(preset)
    assert preset["topology"] == "PANEL"
    assert preset["language"] == "en"
    assert preset["request_skeleton"]["usage_budget"]["max_total_tokens"] == 6_000_000
    assert [row["key"] for row in preset["owner_inputs"]] == _OWNER_KEYS
    for row in preset["owner_inputs"]:
        assert row["required"] is True
        assert row["prompt"].strip()
        assert row["per_case_instruction"].strip()
    members = preset["members"]
    assert [row["member_id"] for row in members] == _MEMBERS
    assert [row["capability"] for row in members] == _CAPABILITIES
    profiles = {row["profile_id"]: row for row in load_shipped_profiles(_PRESET_ID)}
    assert set(profiles) == {f"contract-dispute-{member_id}" for member_id in _MEMBERS}
    for member in members:
        blob = " ".join(member["starter_queries"]).casefold()
        for needle in _FORBIDDEN:
            assert needle not in blob
        snapshot = profiles[member["profile_id"]]
        assert snapshot["version"] == member["profile_version"]
        assert snapshot["content_sha256"] == member["profile_content_sha256"]
        validate_specialist_profile_snapshot(snapshot)
        tools = set(snapshot["required_tools"])
        assert {"WebSearch", "WebFetch"} <= tools
        if member["member_id"] == "outcomes":
            assert "XSearch" in tools
        else:
            assert "XSearch" not in tools
    constraints = " ".join(preset["request_skeleton"]["constraints"]).casefold()
    assert "redact" in constraints
    prompts = " ".join(row["prompt"] for row in preset["owner_inputs"]).casefold()
    assert "redact" in prompts or "do not include" in prompts
    verifier = profiles["contract-dispute-verifier"]
    method = " ".join(
        [verifier["mission"], *verifier["method_checklist"]]
    ).casefold()
    assert "primary document" in method
    assert "third-party" in method
    assert "withdrawal" in method
    listed = {
        row["preset_id"]: row for row in catalog.list_presets()["presets"]
    }
    use_when = listed[_PRESET_ID]["use_when"]
    assert use_when == " ".join(use_when.split())
    assert "\n" not in use_when
    assert len(use_when) <= 200
    assert measure(advanced=False)["total_bytes"] <= SURFACE_LIMIT_BYTES


def test_contract_dispute_expansion_does_not_ask_for_shops(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    expanded = catalog.expand_preset(
        _PRESET_ID,
        question="What deadlines and written levers apply to this consumer contract dispute?",
        owner_inputs={key: "given" for key in _OWNER_KEYS},
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
    )
    assert expanded["missing_owner_inputs"] == []
    assert expanded["request"]["mode"] == "PANEL"
    assert [row["member_id"] for row in expanded["roster"]["members"]] == _MEMBERS
    for member in expanded["roster"]["members"]:
        joined = " ".join(member["starter_queries"]).casefold()
        for needle in _FORBIDDEN:
            assert needle not in joined
