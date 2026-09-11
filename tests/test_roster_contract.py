"""Offline tests for roster.v1 readers and roster.v2 writers — no provider calls."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.models import RouteValidationError
from research_swarm.roster import (
    LENS_ORIGINS,
    ROSTER_SCHEMA_V1,
    ROSTER_SCHEMA_V2,
    build_roster,
    derive_lens_origin,
    infer_roster_topology,
    roster_content_sha256,
    validate_roster,
)


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _member(
    member_id: str,
    profile_id: str,
    *,
    lens_origin: str = "registry",
    sharpened: bool = True,
    focus: str | None = None,
    mission: str | None = None,
) -> dict:
    resolved_mission = mission if mission is not None else f"mission for {member_id}"
    resolved_focus = focus if focus is not None else f"focus for {member_id}"
    return {
        "member_id": member_id,
        "profile_id": profile_id,
        "profile_version": "1.0.0",
        "profile_content_sha256": "a" * 64,
        "mission": resolved_mission,
        "focus": resolved_focus,
        "starter_queries": [f"query:{member_id}"],
        "lens_origin": lens_origin,
        "sharpened": sharpened,
    }


def _v1_member(member_id: str, profile_id: str, *, state: str = "QUALIFIED") -> dict:
    return {
        "member_id": member_id,
        "profile_id": profile_id,
        "profile_version": "1.0.0",
        "profile_content_sha256": "a" * 64,
        "qualification_state": state,
        "mission": f"mission for {member_id}",
        "focus": f"focus for {member_id}",
        "starter_queries": [f"query:{member_id}"],
    }


def _v1_roster(*, members: list[dict], **overrides: object) -> dict:
    payload: dict = {
        "schema_version": ROSTER_SCHEMA_V1,
        "roster_id": "archived-v1",
        "selection_mode": "CLIENT_SELECTED",
        "topology": "SINGLE" if len(members) == 1 else "PANEL",
        "selecting_client": {"client_kind": "CLI", "client_name": "archive"},
        "members": members,
        "selection_reason": "sealed v1 reader fixture",
        "candidate_experimental_acknowledgement": any(
            item.get("qualification_state") == "CANDIDATE" for item in members
        ),
        "roster_sha256": "",
    }
    if payload["topology"] == "PANEL":
        payload["panel_non_substitutability_reason"] = "Distinct archived lenses."
    if payload["candidate_experimental_acknowledgement"]:
        payload["candidate_acknowledgement_reason"] = "Archived candidate acknowledgement."
    payload.update(overrides)
    payload["roster_sha256"] = roster_content_sha256(payload)
    return payload


def test_build_and_validate_panel_roster_is_idempotent() -> None:
    roster = build_roster(
        roster_id="roster-panel-demo",
        topology="PANEL",
        selecting_client={"client_kind": "CODEX", "client_name": "codex-cli"},
        members=[
            _member("m1", "profile-a"),
            _member("m2", "profile-b", lens_origin="catalog"),
        ],
        selection_reason="Two non-substitutable lenses for the decision question.",
        panel_non_substitutability_reason="Distinct adversarial and domain roles.",
    )
    assert roster["schema_version"] == ROSTER_SCHEMA_V2
    assert roster["selection_mode"] == "CLIENT_SELECTED"
    assert "qualification_state" not in roster["members"][0]
    assert "candidate_experimental_acknowledgement" not in roster
    assert "candidate_acknowledgement_reason" not in roster
    assert roster["members"][0]["lens_origin"] == "registry"
    assert roster["members"][1]["lens_origin"] == "catalog"
    assert roster["roster_sha256"] == roster_content_sha256(roster)
    assert validate_roster(roster) == roster


def test_batch_requires_homogeneous_profile_and_panel_rejects_homogeneous() -> None:
    batch = build_roster(
        roster_id="roster-batch",
        topology="BATCH",
        selecting_client={"client_kind": "CLAUDE", "client_name": "claude-code"},
        members=[_member("a", "same"), _member("b", "same")],
        selection_reason="Homogeneous investigators over partitions.",
    )
    assert batch["topology"] == "BATCH"

    batches = build_roster(
        roster_id="roster-batches-poster",
        topology="BATCHES",
        selecting_client={"client_kind": "CURSOR", "client_name": "cursor"},
        members=[_member("a", "same"), _member("b", "same")],
        selection_reason="Poster name for homogeneous lanes.",
    )
    assert batches["topology"] == "BATCHES"
    assert validate_roster(batches) == batches

    with pytest.raises(RouteValidationError, match="heterogeneous"):
        build_roster(
            roster_id="bad-panel",
            topology="PANEL",
            selecting_client={"client_kind": "CLI", "client_name": "research-swarm"},
            members=[_member("a", "same"), _member("b", "same")],
            selection_reason="invalid",
            panel_non_substitutability_reason="n/a",
        )


def test_v2_roster_hash_drift_fails_and_acknowledgement_fields_are_unsupported() -> None:
    roster = build_roster(
        roster_id="hash-check",
        topology="SINGLE",
        selecting_client={"client_kind": "CURSOR", "client_name": "cursor"},
        members=[_member("only", "p1")],
        selection_reason="single",
    )
    tampered = dict(roster)
    tampered["selection_reason"] = "mutated"
    with pytest.raises(RouteValidationError, match="roster_sha256"):
        validate_roster(tampered)

    with_ack = dict(roster)
    with_ack["candidate_experimental_acknowledgement"] = True
    with_ack["roster_sha256"] = roster_content_sha256(with_ack)
    with pytest.raises(RouteValidationError, match="unsupported"):
        validate_roster(with_ack)


def test_validate_roster_accepts_sealed_v1_including_candidate_acknowledgement() -> None:
    payload = json.loads(
        (FIXTURES / "sealed_roster_v1.json").read_text(encoding="utf-8")
    )
    assert payload["schema_version"] == ROSTER_SCHEMA_V1
    normalized = validate_roster(payload)
    assert normalized["schema_version"] == ROSTER_SCHEMA_V1
    assert normalized["candidate_experimental_acknowledgement"] is True
    assert normalized["members"][0]["qualification_state"] == "CANDIDATE"
    assert "lens_origin" not in normalized["members"][0]


def test_v1_candidate_still_requires_acknowledgement() -> None:
    payload = _v1_roster(
        members=[_v1_member("only", "p1", state="CANDIDATE")],
        candidate_experimental_acknowledgement=False,
    )
    payload.pop("candidate_acknowledgement_reason", None)
    payload["roster_sha256"] = roster_content_sha256(payload)
    with pytest.raises(RouteValidationError, match="candidate_experimental_acknowledgement"):
        validate_roster(payload)


def test_infer_roster_topology_uses_poster_batches_for_homogeneous_members() -> None:
    one = [_member("only", "p1")]
    same = [_member("a", "p1"), _member("b", "p1")]
    mixed = [_member("a", "p1"), _member("b", "p2")]
    assert infer_roster_topology(one) == "SINGLE"
    assert infer_roster_topology(same) == "BATCHES"
    assert infer_roster_topology(mixed) == "PANEL"
    assert infer_roster_topology(same, "BATCH") == "BATCH"
    assert infer_roster_topology(same, "BATCHES") == "BATCHES"


def test_legacy_dynamic_selection_mode_rejected_for_new_rosters() -> None:
    roster = build_roster(
        roster_id="ok",
        topology="SINGLE",
        selecting_client={"client_kind": "OTHER", "client_name": "test"},
        members=[_member("only", "p1")],
        selection_reason="ok",
    )
    bad = dict(roster)
    bad["selection_mode"] = "LEGACY_DYNAMIC"
    bad["roster_sha256"] = roster_content_sha256(bad)
    with pytest.raises(RouteValidationError, match="CLIENT_SELECTED"):
        validate_roster(bad)


def test_v1_retired_member_still_rejected() -> None:
    payload = _v1_roster(members=[_v1_member("only", "p1", state="RETIRED")])
    with pytest.raises(RouteValidationError, match="RETIRED"):
        validate_roster(payload)


def test_invalid_lens_origin_names_allowed_values() -> None:
    with pytest.raises(RouteValidationError) as exc:
        build_roster(
            roster_id="bad-origin",
            topology="SINGLE",
            selecting_client={"client_kind": "CLI", "client_name": "cli"},
            members=[_member("only", "p1", lens_origin="imported")],
            selection_reason="should fail",
        )
    message = str(exc.value)
    for origin in sorted(LENS_ORIGINS):
        assert origin in message


def test_invalid_client_kind_names_allowed_values() -> None:
    with pytest.raises(RouteValidationError) as exc:
        build_roster(
            roster_id="bad-client",
            topology="SINGLE",
            selecting_client={"client_kind": "MCP", "client_name": "hermes"},
            members=[_member("only", "p1")],
            selection_reason="hermes over MCP",
        )
    message = str(exc.value)
    for kind in ("CODEX", "CLAUDE", "CURSOR", "CLI", "OTHER"):
        assert kind in message


def test_explicit_member_missing_hash_names_required_keys() -> None:
    member = _member("only", "p1")
    member.pop("profile_content_sha256")
    with pytest.raises(RouteValidationError) as exc:
        build_roster(
            roster_id="missing-hash",
            topology="SINGLE",
            selecting_client={"client_kind": "OTHER", "client_name": "hermes"},
            members=[member],
            selection_reason="explicit member without hash",
        )
    assert "profile_content_sha256" in str(exc.value)


def test_invalid_topology_names_allowed_values() -> None:
    with pytest.raises(RouteValidationError) as exc:
        build_roster(
            roster_id="bad-topo",
            topology="HEAVY",
            selecting_client={"client_kind": "OTHER", "client_name": "hermes"},
            members=[_member("only", "p1")],
            selection_reason="guessed topology",
        )
    message = str(exc.value)
    for topology in ("SINGLE", "BATCH", "BATCHES", "PANEL", "TEAM"):
        assert topology in message


def test_derive_lens_origin_from_profile_provenance() -> None:
    catalog = {
        "origin": "https://github.com/msitarzewski/agency-agents",
        "license": "MIT",
        "upstream_commit": "abc",
        "upstream_path": "academic/academic-historian.md",
        "upstream_sha256": "a" * 64,
    }
    authored = {
        "origin": "hermes",
        "license": "internal",
        "upstream_commit": None,
        "upstream_path": None,
        "upstream_sha256": None,
    }
    registry = {
        "origin": "clean-room Research Swarm specialist method",
        "license": "internal",
        "upstream_commit": None,
        "upstream_path": None,
        "upstream_sha256": None,
    }
    assert derive_lens_origin(catalog) == "catalog"
    assert derive_lens_origin(authored) == "authored_for_run"
    assert derive_lens_origin(registry) == "registry"
    assert derive_lens_origin(authored, catalog_source="agency_agents_catalog") == "catalog"
    assert derive_lens_origin(
        {"origin": "clean-room local profile", "license": "internal",
         "upstream_commit": None, "upstream_path": None, "upstream_sha256": None}
    ) == "registry"
