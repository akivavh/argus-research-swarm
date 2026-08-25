"""Offline MCP/service catalog + ROSTER_REQUIRED gate tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.client_catalog import (
    ROSTER_REQUIRED_GUIDANCE,
    ClientCatalog,
    ClientCatalogError,
)
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_list_profiles_read_does_not_create_registry_dirs(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    root.mkdir()
    catalog = ClientCatalog(
        root,
    sealed_root=REPO_ROOT / "catalogs" / "agency-agents-candidates-v1",
    )
    listed = catalog.list_profiles()
    ids = {item["profile_id"] for item in listed["profiles"]}
    assert listed["count"] == 259
    assert "household_finance_lifecycle_economist" not in ids
    assert "x_signal_primary_source_tracer" not in ids
    assert "agency-academic-statistician" in ids
    assert "agency-finance-tax-strategist" in ids
    assert not (root / "profile-registry").exists()
    assert not (root / "panel-registry").exists()
    panels = catalog.list_panels()
    assert not any(
        item["panel_id"] == "finance-library-panel15-legacy-v1" for item in panels["panels"]
    )
    assert not (root / "panel-registry").exists()
    with pytest.raises(ClientCatalogError, match="PROFILE_NOT_FOUND"):
        catalog.get_profile("household_finance_lifecycle_economist")
    with pytest.raises(ClientCatalogError, match="PANEL_NOT_FOUND"):
        catalog.get_panel("finance-library-panel15-legacy-v1")


def test_resolve_roster_and_start_archives_roster_hash(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="codex",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )
    service.client_catalog = ClientCatalog(root)
    first = service.client_catalog.get_profile("agency-academic-statistician")["profile"]
    second = service.client_catalog.get_profile("agency-academic-historian")["profile"]
    resolved = service.resolve_roster(
        selecting_client={"client_kind": "CODEX", "client_name": "offline"},
        selection_reason="Two-member canary roster from repository methods",
        members=[
            {
                "member_id": first["profile_id"],
                "profile_id": first["profile_id"],
                "profile_version": first["version"],
                "profile_content_sha256": first["content_sha256"],
                "qualification_state": first["qualification_state"],
                "mission": first["mission"],
                "focus": "effect size",
                "starter_queries": ["four-day week"],
            },
            {
                "member_id": second["profile_id"],
                "profile_id": second["profile_id"],
                "profile_version": second["version"],
                "profile_content_sha256": second["content_sha256"],
                "qualification_state": second["qualification_state"],
                "mission": second["mission"],
                "focus": "primary documents",
                "starter_queries": ["four-day week"],
            },
        ],
        candidate_acknowledgement_reason=(
            "Pinned CANDIDATE members with experimental acknowledgement."
        ),
        panel_non_substitutability_reason=(
            "Two repository methods with distinct scrutiny, not interchangeable personas."
        ),
    )
    roster = resolved["roster"]
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="roster-start-1",
        roster=roster,
    )
    assert started["roster_sha256"] == roster["roster_sha256"]
    archived = (root / "runs" / started["run_id"] / "roster.v1.json").read_text(
        encoding="utf-8"
    )
    assert roster["roster_sha256"] in archived


def test_start_without_roster_fails_before_run_creation(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )
    with pytest.raises(ServiceError, match="ROSTER_REQUIRED") as exc:
        service.start_research(
            {"question": "q", "deliverable": "d"},
            idempotency_key="missing-roster",
        )
    assert exc.value.code == "ROSTER_REQUIRED"
    assert "list_profiles" in exc.value.message
    assert ROSTER_REQUIRED_GUIDANCE.split(":")[0] in exc.value.message
    assert service.catalog.list_runs(owner_id="owner", client_id="cli") == []
    assert not any((root / "runs").iterdir()) if (root / "runs").exists() else True


def test_idempotency_includes_roster_hash(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )
    first = minimal_qualified_roster(roster_id="r-a")
    second = minimal_qualified_roster(roster_id="r-b")
    assert first["roster_sha256"] != second["roster_sha256"]
    service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="same-key",
        roster=first,
    )
    with pytest.raises(ServiceError, match="IDEMPOTENCY_CONFLICT"):
        service.start_research(
            {"question": "q", "deliverable": "d"},
            idempotency_key="same-key",
            roster=second,
        )


def test_continue_requires_roster_or_inheritance(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )
    roster = minimal_qualified_roster()
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="continue-base",
        roster=roster,
    )
    with pytest.raises(ServiceError, match="ROSTER_REQUIRED"):
        service.continue_research(
            started["run_id"],
            {"question": "q2", "deliverable": "d2"},
            idempotency_key="continue-missing",
        )
    continued = service.continue_research(
        started["run_id"],
        {"question": "q2", "deliverable": "d2"},
        idempotency_key="continue-inherit",
        roster_sha256=roster["roster_sha256"],
    )
    assert continued["roster_sha256"] == roster["roster_sha256"]


def test_resolve_roster_infers_batches_for_homogeneous_explicit_members(
    tmp_path: Path,
) -> None:
    from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE

    snapshot = MINIMAL_ROSTER_PROFILE

    def member(member_id: str, focus: str) -> dict:
        return {
            "member_id": member_id,
            "profile_id": snapshot["profile_id"],
            "profile_version": snapshot["version"],
            "profile_content_sha256": snapshot["content_sha256"],
            "qualification_state": snapshot["qualification_state"],
            "mission": snapshot["mission"],
            "focus": focus,
            "starter_queries": [f"query:{member_id}"],
        }

    catalog = ClientCatalog(tmp_path / "archive")
    resolved = catalog.resolve_roster(
        selecting_client={"client_kind": "CURSOR", "client_name": "offline"},
        selection_reason="Same topic split into two lanes.",
        members=[
            member("x-posts", "Public X discussion of the tool."),
            member("official-docs", "Official xAI documentation of the tool."),
        ],
        candidate_acknowledgement_reason="Fixture CANDIDATE acknowledgement.",
    )
    assert resolved["roster"]["topology"] == "BATCHES"
    assert resolved["source"] == "explicit"
