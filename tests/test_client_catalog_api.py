"""Offline MCP/service catalog + ROSTER_REQUIRED gate tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.catalog import Catalog
from research_swarm.client_catalog import (
    ROSTER_REQUIRED_GUIDANCE,
    ClientCatalog,
    ClientCatalogError,
    panel_content_sha256,
)
from research_swarm.roster import (
    ROSTER_SCHEMA_V2,
    build_roster,
    infer_roster_topology,
    public_roster_members,
    seal_roster_member,
    validate_roster,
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
                "mission": first["mission"],
                "focus": "effect size",
                "starter_queries": ["four-day week"],
            },
            {
                "member_id": second["profile_id"],
                "profile_id": second["profile_id"],
                "profile_version": second["version"],
                "profile_content_sha256": second["content_sha256"],
                "mission": second["mission"],
                "focus": "primary documents",
                "starter_queries": ["four-day week"],
            },
        ],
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
    assert roster["schema_version"] == ROSTER_SCHEMA_V2
    assert "qualification_state" not in roster["members"][0]
    assert roster["members"][0]["lens_origin"] == "catalog"
    assert roster["members"][0]["sharpened"] is True
    got = service.get_research(started["run_id"])
    assert got["roster_members"][0]["lens_origin"] == "catalog"
    assert got["roster_members"][0]["sharpened"] is True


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
    assert "get_profile_template" in exc.value.message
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
    catalog = ClientCatalog(tmp_path / "archive")
    snapshot = catalog.get_profile("agency-academic-statistician")["profile"]

    def member(member_id: str, focus: str) -> dict:
        return {
            "member_id": member_id,
            "profile_id": snapshot["profile_id"],
            "profile_version": snapshot["version"],
            "profile_content_sha256": snapshot["content_sha256"],
            "mission": snapshot["mission"],
            "focus": focus,
            "starter_queries": [f"query:{member_id}"],
        }

    members = [
        member("x-posts", "Public X discussion of the tool."),
        member("official-docs", "Official xAI documentation of the tool."),
    ]
    resolved = catalog.resolve_roster(
        selecting_client={"client_kind": "CURSOR", "client_name": "offline"},
        selection_reason="Same topic split into two lanes.",
        members=members,
    )
    assert resolved["roster"]["topology"] == "BATCHES"
    assert resolved["source"] == "explicit"
    assert resolved["roster"]["schema_version"] == ROSTER_SCHEMA_V2
    assert "candidate_experimental_acknowledgement" not in resolved["roster"]


_FAKE_PIN = "a" * 64
_KNOWN_PROFILE_ID = "agency-academic-statistician"
_SECOND_PROFILE_ID = "agency-academic-historian"


def _explicit_member(
    catalog: ClientCatalog,
    profile_id: str,
    *,
    member_id: str | None = None,
    profile_content_sha256: str | None = None,
    profile_id_override: str | None = None,
    focus: str = "pin verification",
) -> dict:
    profile = catalog.get_profile(profile_id)["profile"]
    return {
        "member_id": member_id or profile["profile_id"],
        "profile_id": profile_id_override or profile["profile_id"],
        "profile_version": profile["version"],
        "profile_content_sha256": (
            profile["content_sha256"]
            if profile_content_sha256 is None
            else profile_content_sha256
        ),
        "mission": profile["mission"],
        "focus": focus,
        "starter_queries": ["q"],
    }


def _selecting_client() -> dict:
    return {"client_kind": "OTHER", "client_name": "x"}


def _seal_explicit(catalog: ClientCatalog, members: list[dict]) -> list[dict]:
    sealed = []
    for item in members:
        fetched = catalog.get_profile(item["profile_id"], item["profile_version"])
        sealed.append(
            seal_roster_member(
                member_id=item["member_id"],
                profile=fetched["profile"],
                focus=item["focus"],
                mission=item["mission"],
                starter_queries=list(item["starter_queries"]),
                catalog_source=str(fetched.get("source") or ""),
            )
        )
    return sealed


def test_resolve_roster_rejects_unverified_hash_against_catalog(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    profile = catalog.get_profile(_KNOWN_PROFILE_ID)["profile"]
    members = [
        _explicit_member(
            catalog,
            _KNOWN_PROFILE_ID,
            member_id="m1",
            profile_content_sha256=_FAKE_PIN,
        )
    ]
    with pytest.raises(ClientCatalogError, match="ROSTER_PROFILE_HASH_MISMATCH") as exc:
        catalog.resolve_roster(
            selecting_client=_selecting_client(),
            selection_reason="r",
            members=members,
        )
    assert exc.value.code == "ROSTER_PROFILE_HASH_MISMATCH"
    assert "m1" in exc.value.message
    assert _FAKE_PIN in exc.value.message
    assert profile["content_sha256"] in exc.value.message


def test_resolve_roster_rejects_unknown_profile_pin(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    members = [
        _explicit_member(
            catalog,
            _KNOWN_PROFILE_ID,
            member_id="m1",
            profile_id_override="no-such-profile",
            profile_content_sha256=_FAKE_PIN,
        )
    ]
    with pytest.raises(ClientCatalogError, match="ROSTER_PROFILE_LOOKUP_FAILED") as exc:
        catalog.resolve_roster(
            selecting_client=_selecting_client(),
            selection_reason="r",
            members=members,
        )
    assert exc.value.code == "ROSTER_PROFILE_LOOKUP_FAILED"
    assert "m1" in exc.value.message
    assert "no-such-profile" in exc.value.message


def test_resolve_roster_matching_pin_keeps_canonical_roster_sha256(
    tmp_path: Path,
) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    members = [_explicit_member(catalog, _KNOWN_PROFILE_ID, member_id="m1")]
    resolved = catalog.resolve_roster(
        selecting_client=_selecting_client(),
        selection_reason="r",
        members=members,
    )
    sealed = _seal_explicit(catalog, members)
    expected = build_roster(
        roster_id=f"explicit:{sha256_bytes(canonical_json(sealed))[:12]}",
        topology=infer_roster_topology(sealed),
        selecting_client=_selecting_client(),
        members=sealed,
        selection_reason="r",
    )
    assert resolved["source"] == "explicit"
    assert resolved["roster"]["roster_sha256"] == expected["roster_sha256"]
    assert resolved["roster"] == expected
    assert resolved["roster"]["members"][0]["lens_origin"] == "catalog"
    assert resolved["roster"]["members"][0]["sharpened"] is True


def test_resolve_roster_does_not_carry_qualification_state(tmp_path: Path) -> None:
    """Part A: roster.v2 carries origin and sharpening, not certification state."""

    catalog = ClientCatalog(tmp_path / "archive")
    profile = catalog.get_profile(_KNOWN_PROFILE_ID)["profile"]
    members = [_explicit_member(catalog, _KNOWN_PROFILE_ID, member_id="m1")]
    resolved = catalog.resolve_roster(
        selecting_client=_selecting_client(),
        selection_reason="r",
        members=members,
    )
    member = resolved["roster"]["members"][0]
    assert "qualification_state" not in member
    assert member["lens_origin"] == "catalog"
    assert member["profile_content_sha256"] == profile["content_sha256"]


def _hand_built_roster(members: list[dict], *, roster_id: str) -> dict:
    sealed = []
    for item in members:
        row = dict(item)
        row.pop("qualification_state", None)
        row.setdefault("lens_origin", "catalog")
        row.setdefault("sharpened", True)
        sealed.append(row)
    return build_roster(
        roster_id=roster_id,
        topology=infer_roster_topology(sealed),
        selecting_client=_selecting_client(),
        members=sealed,
        selection_reason="hand-built without resolve_roster",
    )


def _service(tmp_path: Path) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def test_start_research_rejects_hand_built_mismatched_pin(tmp_path: Path) -> None:
    service = _service(tmp_path)
    catalog = service.client_catalog
    profile = catalog.get_profile(_KNOWN_PROFILE_ID)["profile"]
    members = [
        _explicit_member(
            catalog,
            _KNOWN_PROFILE_ID,
            member_id="m1",
            profile_content_sha256=_FAKE_PIN,
        )
    ]
    roster = _hand_built_roster(members, roster_id="hand-built-mismatch")
    with pytest.raises(ServiceError, match="ROSTER_PROFILE_HASH_MISMATCH") as exc:
        service.start_research(
            {"question": "q", "deliverable": "d"},
            idempotency_key="hand-built-mismatch",
            roster=roster,
        )
    assert exc.value.code == "ROSTER_PROFILE_HASH_MISMATCH"
    assert "m1" in exc.value.message
    assert _FAKE_PIN in exc.value.message
    assert profile["content_sha256"] in exc.value.message
    runs = tmp_path / "archive" / "runs"
    assert not runs.exists() or not any(runs.iterdir())


def test_start_research_rejects_hand_built_unknown_profile(tmp_path: Path) -> None:
    service = _service(tmp_path)
    catalog = service.client_catalog
    members = [
        _explicit_member(
            catalog,
            _KNOWN_PROFILE_ID,
            member_id="m1",
            profile_id_override="no-such-profile",
            profile_content_sha256=_FAKE_PIN,
        )
    ]
    roster = _hand_built_roster(members, roster_id="hand-built-unknown")
    with pytest.raises(ServiceError, match="ROSTER_PROFILE_LOOKUP_FAILED") as exc:
        service.start_research(
            {"question": "q", "deliverable": "d"},
            idempotency_key="hand-built-unknown",
            roster=roster,
        )
    assert exc.value.code == "ROSTER_PROFILE_LOOKUP_FAILED"
    assert "m1" in exc.value.message
    assert "no-such-profile" in exc.value.message
    runs = tmp_path / "archive" / "runs"
    assert not runs.exists() or not any(runs.iterdir())


def _store_panel(catalog: ClientCatalog, *, factory_a: str, factory_b: str) -> dict:
    first = catalog.get_profile(_KNOWN_PROFILE_ID)
    second = catalog.get_profile(_SECOND_PROFILE_ID)
    members = [
        {
            "member_id": "m1",
            "profile_id": first["profile"]["profile_id"],
            "profile_version": first["profile"]["version"],
            "profile_content_sha256": first["profile"]["content_sha256"],
            "default_focus": factory_a,
            "starter_queries": ["q-a"],
        },
        {
            "member_id": "m2",
            "profile_id": second["profile"]["profile_id"],
            "profile_version": second["profile"]["version"],
            "profile_content_sha256": second["profile"]["content_sha256"],
            "default_focus": factory_b,
            "starter_queries": ["q-b"],
        },
    ]
    panel = {
        "schema_version": "panel-template.v1",
        "panel_id": "test-panel-56a",
        "version": "1.0.0",
        "content_sha256": "",
        "topology": "PANEL",
        "qualification_state": "CANDIDATE",
        "members": members,
        "non_substitutability_reason": "Two distinct catalog methods.",
        "historical_evidence": {},
        "shared_prompt_sha256": "a" * 64,
        "source_yaml_sha256": "b" * 64,
    }
    panel["content_sha256"] = panel_content_sha256(panel)
    return catalog.create_panel(panel)["panel"]


def test_resolve_roster_panel_id_without_focus_names_member_and_field(
    tmp_path: Path,
) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    panel = _store_panel(catalog, factory_a="factory A", factory_b="factory B")
    with pytest.raises(ClientCatalogError, match="ROSTER_FOCUS_REQUIRED") as exc:
        catalog.resolve_roster(
            selecting_client=_selecting_client(),
            selection_reason="panel without per-run focus",
            panel_id=panel["panel_id"],
        )
    assert exc.value.code == "ROSTER_FOCUS_REQUIRED"
    assert "m1" in exc.value.message
    assert "focus" in exc.value.message


def test_resolve_roster_panel_id_with_focus_emits_v2_origin_and_sharpened(
    tmp_path: Path,
) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    panel = _store_panel(catalog, factory_a="factory A", factory_b="factory B")
    resolved = catalog.resolve_roster(
        selecting_client=_selecting_client(),
        selection_reason="panel with per-run focus",
        panel_id=panel["panel_id"],
        member_focus=[
            {"member_id": "m1", "focus": "per-run lens on effect size"},
            {"member_id": "m2", "focus": "factory B"},
        ],
        panel_non_substitutability_reason="Two distinct catalog methods.",
    )
    roster = resolved["roster"]
    assert resolved["source"] == "panel"
    assert roster["schema_version"] == ROSTER_SCHEMA_V2
    by_id = {item["member_id"]: item for item in roster["members"]}
    assert by_id["m1"]["lens_origin"] == "catalog"
    assert by_id["m1"]["sharpened"] is True
    assert by_id["m2"]["lens_origin"] == "catalog"
    assert by_id["m2"]["sharpened"] is False
    assert "qualification_state" not in by_id["m1"]
    assert "candidate_experimental_acknowledgement" not in roster


def test_resolve_roster_v2_sha256_is_stable_across_identical_calls(
    tmp_path: Path,
) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    members = [_explicit_member(catalog, _KNOWN_PROFILE_ID, member_id="m1")]
    kwargs = {
        "selecting_client": _selecting_client(),
        "selection_reason": "stability",
        "members": members,
    }
    first = catalog.resolve_roster(**kwargs)["roster"]
    second = catalog.resolve_roster(**kwargs)["roster"]
    assert first["schema_version"] == ROSTER_SCHEMA_V2
    assert first["roster_sha256"] == second["roster_sha256"]
    assert first == second


def test_sealed_v1_roster_still_validates_and_verify_run_passes(
    tmp_path: Path,
) -> None:
    payload = json.loads(
        (Path(__file__).resolve().parent / "fixtures" / "sealed_roster_v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert validate_roster(payload)["schema_version"] == "roster.v1"

    service = _service(tmp_path)
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="sealed-v1",
        roster=payload,
    )
    archive = service.catalog.archive(started["run_id"])
    archive.seal()
    verified = service.verify_run(started["run_id"])
    assert verified["valid"] is True
    got = service.get_research(started["run_id"])
    assert got["roster_members"][0]["qualification_state"] == "CANDIDATE"
    assert "lens_origin" not in got["roster_members"][0]
    assert public_roster_members(payload)[0]["member_id"] == "m1"
