"""Issue #56 part B: the certification ladder is gone.

New writes have no qualification_state. list_profiles has no states filter.
Catalog import drops the field and keeps provenance. Sealed roster.v1 readers
still accept the historical member field.
"""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path

from research_swarm.agency_agents_catalog import default_agency_catalog_root
from research_swarm.client_catalog import ClientCatalog
from research_swarm.mcp_server import create_server
from research_swarm.roster import validate_roster
from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE
from tests.test_cli_mcp import FakeService, _schema_property_names
from tests.test_specialist_profiles import profile as make_profile


def test_create_profile_returns_snapshot_without_qualification_state(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    snapshot = make_profile(profile_id="authored-no-ladder")
    assert "qualification_state" not in snapshot
    created = catalog.create_profile(snapshot)
    stored = created["profile"]
    assert "qualification_state" not in stored
    assert stored["profile_id"] == "authored-no-ladder"
    assert stored["content_sha256"] == snapshot["content_sha256"]
    assert stored["provenance"]["origin"] == snapshot["provenance"]["origin"]


def test_create_profile_strips_historical_qualification_state(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    snapshot = make_profile(profile_id="legacy-client-still-sends-state")
    snapshot["qualification_state"] = "CANDIDATE"
    snapshot["content_sha256"] = ""
    from research_swarm.models import specialist_profile_content_sha256

    snapshot["content_sha256"] = specialist_profile_content_sha256(snapshot)
    created = catalog.create_profile(snapshot)
    stored = created["profile"]
    assert "qualification_state" not in stored
    listed = catalog.list_profiles()
    assert all("qualification_state" not in row for row in listed["profiles"])


def test_list_profiles_has_no_states_parameter(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    catalog.create_profile(make_profile(profile_id="list-no-states"))
    listed = catalog.list_profiles(capability="SCIENTIFIC_METHOD", domain="scientific")
    assert listed["count"] >= 1
    assert all("qualification_state" not in row for row in listed["profiles"])


def test_mcp_list_profiles_schema_has_no_states() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    schema = {tool.name: tool for tool in tools}["list_profiles"].input_schema
    properties = schema.get("properties") or {}
    assert "states" not in properties
    assert "capability" in properties


def test_agency_catalog_import_omits_qualification_state_and_keeps_provenance() -> None:
    from research_swarm.agency_agents_catalog import agency_candidate_snapshots

    agency = agency_candidate_snapshots(default_agency_catalog_root())
    assert agency
    for item in agency:
        assert "qualification_state" not in item
        provenance = item["provenance"]
        assert provenance["origin"]
        assert provenance["upstream_commit"]
        assert provenance["upstream_path"]
        assert provenance["upstream_sha256"]


def test_capabilities_announces_lens_origin_not_qualification_states(
    tmp_path: Path,
) -> None:
    from research_swarm.service import ResearchService

    caps = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="ladder-removed",
        launcher=lambda _run_id: None,
    ).capabilities()
    assert "qualification_states" not in caps
    assert "qualification_state" not in caps
    origin = caps["lens_origin"]
    assert set(origin["values"]) == {"authored_for_run", "registry", "catalog"}


def test_profile_evaluation_module_is_removed() -> None:
    try:
        importlib.import_module("research_swarm.profile_evaluation")
    except ModuleNotFoundError:
        return
    raise AssertionError("research_swarm.profile_evaluation must not exist")


def test_live_campaign_has_no_profile_stage() -> None:
    from research_swarm.live_campaign import STAGE_DEPENDENCIES, STAGE_KINDS, STAGE_ORDER

    assert "PROFILE" not in STAGE_ORDER
    assert "PROFILE" not in STAGE_KINDS
    assert "PROFILE" not in STAGE_DEPENDENCIES
    assert STAGE_DEPENDENCIES["C3"] == ("C2",)


def test_sealed_roster_v1_still_accepts_historical_qualification_state() -> None:
    fixture = Path(__file__).parent / "fixtures" / "sealed_roster_v1.json"
    payload = fixture.read_text(encoding="utf-8")
    import json

    roster = json.loads(payload)
    assert roster["schema_version"] == "roster.v1"
    assert roster["members"][0]["qualification_state"] == "CANDIDATE"
    normalized = validate_roster(roster)
    assert normalized["members"][0]["qualification_state"] == "CANDIDATE"


def test_new_roster_profile_helper_has_no_qualification_state() -> None:
    assert "qualification_state" not in MINIMAL_ROSTER_PROFILE
