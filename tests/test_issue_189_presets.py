"""Issue #189 presets: three question shapes, use_when, and a zero-spend park."""

from __future__ import annotations

import json
from pathlib import Path

from research_swarm.catalog import Catalog
from research_swarm.client_catalog import ClientCatalog
from research_swarm.models import validate_specialist_profile_snapshot
from research_swarm.service import ResearchService
from research_swarm.team_presets import (
    load_shipped_profiles,
    preset_content_sha256,
    validate_team_preset,
)

ROOT = Path(__file__).resolve().parents[1]
EVERYDAY_SHA256 = "db9c854a0ebb76232e72c8dddcec8a7806e05f60baec3d6e18a41ae29ad7430c"
PRICE_MISSION = "Find and price the best currently purchasable options"
PRESETS = {
    "source-first-question": {
        "required": ["as_of"],
        "optional": ["scope"],
        "members": ["primary", "community", "verifier"],
        "capabilities": ["PRIMARY_DOC_ANALYSIS", "SOURCE_TRACE", "ADVERSARIAL_CHECK"],
        "xsearch_members": {"community"},
    },
    "capability-audit": {
        "required": ["tool", "current_usage", "as_of"],
        "optional": [],
        "members": ["docs", "reports", "verifier"],
        "capabilities": ["PRIMARY_DOC_ANALYSIS", "SOURCE_TRACE", "ADVERSARIAL_CHECK"],
        "xsearch_members": {"reports"},
    },
    "option-comparison": {
        "required": ["options", "purpose", "as_of"],
        "optional": [],
        "members": ["constraints", "evidence", "verifier"],
        "capabilities": ["PRIMARY_DOC_ANALYSIS", "SOURCE_TRACE", "ADVERSARIAL_CHECK"],
        "xsearch_members": set(),
    },
}


def _service(tmp_path: Path) -> tuple[ResearchService, list[str]]:
    launches: list[str] = []
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=launches.append,
    )
    return service, launches


def test_everyday_decision_hash_is_unchanged() -> None:
    preset = ClientCatalog(Path("unused")).get_preset("everyday-decision")["preset"]
    assert preset["content_sha256"] == EVERYDAY_SHA256
    assert "use_when" not in preset


def test_new_presets_match_the_shipped_shape_and_name_use_when(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    listed = {row["preset_id"]: row for row in catalog.list_presets()["presets"]}
    service, _ = _service(tmp_path)
    advertised = service.capabilities()["team_presets"]["use_when"]
    for preset_id, expect in PRESETS.items():
        row = listed[preset_id]
        assert row["use_when"] == advertised[preset_id]
        assert row["use_when"] == " ".join(row["use_when"].split())
        assert "\n" not in row["use_when"]
        assert len(row["use_when"]) <= 200
        preset = validate_team_preset(json.loads(json.dumps(row)))
        body = dict(preset)
        assert body["content_sha256"] == preset_content_sha256(body)
        assert preset["topology"] == "PANEL"
        assert preset["language"] == "en"
        assert preset["schema_version"] == "team-preset.v1"
        assert preset["request_skeleton"]["usage_budget"]["max_total_tokens"] == 6_000_000
        specs = {item["key"]: item for item in preset["owner_inputs"]}
        assert set(specs) == set(expect["required"]) | set(expect["optional"])
        for key in expect["required"]:
            assert specs[key]["required"] is True
            assert specs[key]["per_case_instruction"].strip()
        for key in expect["optional"]:
            assert specs[key]["required"] is False
        members = preset["members"]
        assert [item["member_id"] for item in members] == expect["members"]
        assert [item["capability"] for item in members] == expect["capabilities"]
        profiles = {item["profile_id"]: item for item in load_shipped_profiles(preset_id)}
        assert profiles
        for member in members:
            assert PRICE_MISSION not in member["mission"]
            assert "purchasable" not in member["mission"].casefold()
            assert "cheaper" not in member["mission"].casefold()
            snapshot = profiles[member["profile_id"]]
            assert snapshot["version"] == member["profile_version"]
            assert snapshot["content_sha256"] == member["profile_content_sha256"]
            validate_specialist_profile_snapshot(snapshot)
            assert PRICE_MISSION not in snapshot["mission"]
            tools = set(snapshot["required_tools"])
            assert {"WebSearch", "WebFetch"} <= tools
            if member["member_id"] in expect["xsearch_members"]:
                assert "XSearch" in tools
            else:
                assert "XSearch" not in tools
            assert all("shop" not in query.casefold() for query in member["starter_queries"])


def test_new_presets_do_not_inherit_market_search_seeds(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    question = "What do the official MCP registry docs require from a Python server?"
    for preset_id in PRESETS:
        expanded = catalog.expand_preset(
            preset_id,
            question=question,
            owner_inputs={key: "given" for key in PRESETS[preset_id]["required"]},
            selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        )
        assert expanded["missing_owner_inputs"] == []
        for member in expanded["roster"]["members"]:
            joined = " ".join(member["starter_queries"])
            assert "MCP registry" in joined
            assert "live price" not in joined
            assert "cheaper alternative" not in joined


def test_source_first_without_as_of_parks_with_zero_spend(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(tmp_path / "iso"))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(tmp_path / "auth.json"))
    service, launches = _service(tmp_path)
    started = service.start_research(
        {
            "question": (
                "What do the official MCP registry docs require from a Python server "
                "published on PyPI, and what do maintainers report about the publishing "
                "flow in 2026?"
            )
        },
        idempotency_key="issue-189-missing-as-of",
        preset="source-first-question",
        owner_inputs={"scope": "official registry only"},
    )
    assert started["state"] == "WAITING_FOR_INPUT"
    assert launches == []
    assert started["usage_budget"]["actual"] == 0
    again = service.get_research(started["run_id"])
    assert again["state"] == "WAITING_FOR_INPUT"
    assert again["usage_budget"]["actual"] == 0
    pending = again.get("input_required") or []
    keys = {str(row["followup_id"]).rsplit(":", 1)[-1] for row in pending}
    assert keys == {"as_of"}
