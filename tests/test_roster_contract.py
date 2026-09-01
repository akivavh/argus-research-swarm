"""Offline tests for roster.v1 — no provider calls."""

from __future__ import annotations

import pytest

from research_swarm.models import RouteValidationError
from research_swarm.roster import (
    build_roster,
    infer_roster_topology,
    roster_content_sha256,
    validate_roster,
)


def _member(member_id: str, profile_id: str, *, state: str = "QUALIFIED") -> dict:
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


def test_build_and_validate_panel_roster_is_idempotent() -> None:
    roster = build_roster(
        roster_id="roster-panel-demo",
        topology="PANEL",
        selecting_client={"client_kind": "CODEX", "client_name": "codex-cli"},
        members=[
            _member("m1", "profile-a"),
            _member("m2", "profile-b", state="CANDIDATE"),
        ],
        selection_reason="Two non-substitutable lenses for the decision question.",
        panel_non_substitutability_reason="Distinct adversarial and domain roles.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Pinned candidate acknowledged.",
    )
    assert roster["selection_mode"] == "CLIENT_SELECTED"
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


def test_candidate_requires_acknowledgement_and_hash_drift_fails() -> None:
    with pytest.raises(RouteValidationError, match="candidate_experimental_acknowledgement"):
        build_roster(
            roster_id="needs-ack",
            topology="SINGLE",
            selecting_client={"client_kind": "CURSOR", "client_name": "cursor"},
            members=[_member("only", "p1", state="CANDIDATE")],
            selection_reason="single candidate",
            candidate_experimental_acknowledgement=False,
        )

    roster = build_roster(
        roster_id="hash-check",
        topology="SINGLE",
        selecting_client={"client_kind": "CURSOR", "client_name": "cursor"},
        members=[_member("only", "p1")],
        selection_reason="qualified single",
    )
    tampered = dict(roster)
    tampered["selection_reason"] = "mutated"
    with pytest.raises(RouteValidationError, match="roster_sha256"):
        validate_roster(tampered)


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


def test_retired_member_rejected() -> None:
    with pytest.raises(RouteValidationError, match="RETIRED"):
        build_roster(
            roster_id="retired",
            topology="SINGLE",
            selecting_client={"client_kind": "CLI", "client_name": "cli"},
            members=[_member("only", "p1", state="RETIRED")],
            selection_reason="should fail",
        )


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
            topology="TEAM",
            selecting_client={"client_kind": "OTHER", "client_name": "hermes"},
            members=[_member("only", "p1")],
            selection_reason="guessed topology",
        )
    message = str(exc.value)
    for topology in ("SINGLE", "BATCH", "BATCHES", "PANEL"):
        assert topology in message
