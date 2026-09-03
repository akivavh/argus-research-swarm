"""Offline MCP/service catalog + ROSTER_REQUIRED gate tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.archive import canonical_json, sha256_bytes
from research_swarm.catalog import Catalog
from research_swarm.client_catalog import (
    ROSTER_REQUIRED_GUIDANCE,
    ClientCatalog,
    ClientCatalogError,
    panel_content_sha256,
)
from research_swarm.roster import build_roster, infer_roster_topology
from research_swarm.profiles import ProfileRegistry
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import MINIMAL_ROSTER_PROFILE, minimal_qualified_roster
from tests.test_specialist_profiles import profile as make_profile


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


def _service(tmp_path: Path) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def _panel_roster(root: Path) -> dict[str, Any]:
    first = MINIMAL_ROSTER_PROFILE
    second = make_profile(
        profile_id="test-panel-sibling",
        version="1.0.0",
        state="CANDIDATE",
        capability="SOURCE_TRACE",
        required_inputs=[],
    )
    ProfileRegistry(root / "profile-registry").register(second)
    return build_roster(
        roster_id="test-panel-roster",
        topology="PANEL",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            {
                "member_id": "principal",
                "profile_id": first["profile_id"],
                "profile_version": first["version"],
                "profile_content_sha256": first["content_sha256"],
                "qualification_state": first["qualification_state"],
                "mission": first["mission"],
                "focus": "First method.",
                "starter_queries": ["controlled offline query"],
            },
            {
                "member_id": "sibling",
                "profile_id": second["profile_id"],
                "profile_version": second["version"],
                "profile_content_sha256": second["content_sha256"],
                "qualification_state": second["qualification_state"],
                "mission": second["mission"],
                "focus": "Second method.",
                "starter_queries": ["controlled offline query"],
            },
        ],
        selection_reason="Offline panel roster for mode/topology tests.",
        panel_non_substitutability_reason="Two methods, not interchangeable personas.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Controlled fixture acknowledgement.",
    )


def _batches_roster() -> dict[str, Any]:
    snapshot = MINIMAL_ROSTER_PROFILE
    member = {
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["version"],
        "profile_content_sha256": snapshot["content_sha256"],
        "qualification_state": snapshot["qualification_state"],
        "mission": snapshot["mission"],
        "focus": "One lot.",
        "starter_queries": ["controlled offline query"],
    }
    return build_roster(
        roster_id="test-batches-roster",
        topology="BATCHES",
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            {"member_id": "lot-a", **member},
            {"member_id": "lot-b", **member},
        ],
        selection_reason="Offline BATCHES roster for mode/topology tests.",
        candidate_experimental_acknowledgement=True,
        candidate_acknowledgement_reason="Controlled fixture acknowledgement.",
    )


def test_auto_mode_with_roster_seals_mode_resolution_and_keeps_requested_mode(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    roster = minimal_qualified_roster()
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="auto-roster",
        roster=roster,
    )
    note = {
        "requested": "AUTO",
        "effective": "SINGLE",
        "reason": "roster topology governs CLIENT_SELECTED runs",
    }
    assert started["mode_resolution"] == note
    record = service.catalog.get_run(
        started["run_id"], owner_id="owner", client_id="cli"
    )
    assert record.request["mode"] == "AUTO"
    live = service.get_research(started["run_id"])
    assert live["mode_resolution"] == note
    archived = service.catalog.archive(started["run_id"]).read_json(
        "runtime/mode-resolution.v1.json"
    )
    assert archived == note

    lease = service.catalog.acquire_lease(started["run_id"], "test-supervisor")
    service.catalog.update_run(
        started["run_id"],
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="cli",
    )
    service.catalog.save_controller_checkpoint(
        started["run_id"],
        {
            "run_id": started["run_id"],
            "branches": [],
            "attempts": [],
            "pending_input_requests": [],
            "input_bindings": [],
        },
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="cli",
    )
    checkpoint = service.catalog.load_checkpoint(
        started["run_id"], owner_id="owner", client_id="cli"
    )
    assert checkpoint is not None
    assert checkpoint["mode_resolution"] == note
    service._finalize(
        started["run_id"],
        "COMPLETED",
        {
            "run_id": started["run_id"],
            "request": dict(record.request),
            "state": "COMPLETED",
            "route_mode": "SINGLE",
            "route_reason": "No material expansion was useful.",
            "branches": [],
            "attempts": [],
            "sources": [],
            "claims": [],
            "evidence": [],
            "followups": [],
            "coverage": [],
            "retained_artifacts": [],
            "source_aliases": {},
            "staged_results": {},
            "provider_receipts": [],
            "summaries": [],
            "warnings": [],
            "stop_reason": "No useful next action.",
            "error": None,
            "created_at": record.created_at,
            "completed_at": record.updated_at,
        },
        lease.fencing_token,
    )
    receipt = service.catalog.archive(started["run_id"]).read_json(
        "final/run-receipt.v1.json"
    )
    assert receipt["mode_resolution"] == note


def test_explicit_mode_matching_roster_topology_does_not_rewrite_or_annotate(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    started = service.start_research(
        {"question": "q", "deliverable": "d", "mode": "SINGLE"},
        idempotency_key="single-single",
        roster=minimal_qualified_roster(),
    )
    assert "mode_resolution" not in started
    record = service.catalog.get_run(
        started["run_id"], owner_id="owner", client_id="cli"
    )
    assert record.request["mode"] == "SINGLE"
    assert not (
        service.catalog.archive(started["run_id"]).path
        / "runtime"
        / "mode-resolution.v1.json"
    ).is_file()


def test_explicit_mode_contradicting_roster_topology_is_rejected_before_run(
    tmp_path: Path,
) -> None:
    service = _service(tmp_path)
    with pytest.raises(ServiceError, match="MODE_TOPOLOGY_MISMATCH") as exc:
        service.start_research(
            {"question": "q", "deliverable": "d", "mode": "SINGLE"},
            idempotency_key="single-panel",
            roster=_panel_roster(service.root),
        )
    assert exc.value.code == "MODE_TOPOLOGY_MISMATCH"
    assert "SINGLE" in exc.value.message
    assert "PANEL" in exc.value.message
    assert "topology" in exc.value.message
    assert service.catalog.list_runs(owner_id="owner", client_id="cli") == []


def test_legacy_batch_mode_matches_batches_roster(tmp_path: Path) -> None:
    service = _service(tmp_path)
    started = service.start_research(
        {"question": "q", "deliverable": "d", "mode": "BATCH"},
        idempotency_key="batch-batches",
        roster=_batches_roster(),
    )
    assert started["state"] == "QUEUED"
    assert "mode_resolution" not in started
    record = service.catalog.get_run(
        started["run_id"], owner_id="owner", client_id="cli"
    )
    assert record.request["mode"] == "BATCH"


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
    catalog = ClientCatalog(tmp_path / "archive")
    snapshot = catalog.get_profile("agency-academic-statistician")["profile"]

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

    members = [
        member("x-posts", "Public X discussion of the tool."),
        member("official-docs", "Official xAI documentation of the tool."),
    ]
    resolved = catalog.resolve_roster(
        selecting_client={"client_kind": "CURSOR", "client_name": "offline"},
        selection_reason="Same topic split into two lanes.",
        members=members,
        **_ack_kwargs(members),
    )
    assert resolved["roster"]["topology"] == "BATCHES"
    assert resolved["source"] == "explicit"


_FAKE_PIN = "a" * 64
_KNOWN_PROFILE_ID = "agency-academic-statistician"


def _explicit_member(
    catalog: ClientCatalog,
    profile_id: str,
    *,
    member_id: str | None = None,
    profile_content_sha256: str | None = None,
    qualification_state: str | None = None,
    profile_id_override: str | None = None,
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
        "qualification_state": (
            profile["qualification_state"]
            if qualification_state is None
            else qualification_state
        ),
        "mission": profile["mission"],
        "focus": "pin verification",
        "starter_queries": ["q"],
    }


def _ack_kwargs(members: list[dict]) -> dict:
    if any(item.get("qualification_state") == "CANDIDATE" for item in members):
        return {
            "candidate_acknowledgement_reason": (
                "Pinned CANDIDATE members with experimental acknowledgement."
            )
        }
    return {}


def _selecting_client() -> dict:
    return {"client_kind": "OTHER", "client_name": "x"}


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
            **_ack_kwargs(members),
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
            qualification_state="QUALIFIED",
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
    ack = _ack_kwargs(members)
    resolved = catalog.resolve_roster(
        selecting_client=_selecting_client(),
        selection_reason="r",
        members=members,
        **ack,
    )
    expected = build_roster(
        roster_id=f"explicit:{sha256_bytes(canonical_json(members))[:12]}",
        topology=infer_roster_topology(members),
        selecting_client=_selecting_client(),
        members=members,
        selection_reason="r",
        candidate_experimental_acknowledgement=bool(ack),
        candidate_acknowledgement_reason=ack.get("candidate_acknowledgement_reason"),
    )
    assert resolved["source"] == "explicit"
    assert resolved["roster"]["roster_sha256"] == expected["roster_sha256"]
    assert resolved["roster"] == expected


def test_resolve_roster_does_not_verify_qualification_state(tmp_path: Path) -> None:
    """State pins are #56, not this issue. Hash match is enough."""

    catalog = ClientCatalog(tmp_path / "archive")
    profile = catalog.get_profile(_KNOWN_PROFILE_ID)["profile"]
    asserted = "QUALIFIED" if profile["qualification_state"] != "QUALIFIED" else "PREFERRED"
    members = [
        _explicit_member(
            catalog,
            _KNOWN_PROFILE_ID,
            member_id="m1",
            qualification_state=asserted,
        )
    ]
    resolved = catalog.resolve_roster(
        selecting_client=_selecting_client(),
        selection_reason="r",
        members=members,
        **_ack_kwargs(members),
    )
    assert resolved["roster"]["members"][0]["qualification_state"] == asserted
    assert resolved["roster"]["members"][0]["profile_content_sha256"] == profile[
        "content_sha256"
    ]


def _hand_built_roster(members: list[dict], *, roster_id: str) -> dict:
    ack = _ack_kwargs(members)
    return build_roster(
        roster_id=roster_id,
        topology=infer_roster_topology(members),
        selecting_client=_selecting_client(),
        members=members,
        selection_reason="hand-built without resolve_roster",
        candidate_experimental_acknowledgement=bool(ack),
        candidate_acknowledgement_reason=ack.get("candidate_acknowledgement_reason"),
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
            qualification_state="QUALIFIED",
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


def _valid_panel(panel_id: str = "temp-panel", version: str = "1.0.0") -> dict[str, Any]:
    unsigned = {
        "schema_version": "panel-template.v1",
        "panel_id": panel_id,
        "version": version,
        "topology": "PANEL",
        "qualification_state": "CANDIDATE",
        "members": [
            {"member_id": "a", "profile_id": "p1"},
            {"member_id": "b", "profile_id": "p2"},
        ],
        "non_substitutability_reason": "Two methods.",
        "historical_evidence": {},
        "shared_prompt_sha256": "a" * 64,
        "source_yaml_sha256": "b" * 64,
    }
    unsigned["content_sha256"] = panel_content_sha256(unsigned)
    return unsigned


def _corrupt_json_file(path: Path) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    digest = str(payload["content_sha256"])
    payload["content_sha256"] = ("0" if digest[0] != "0" else "1") + digest[1:]
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_corrupt_panel_is_invalid_not_missing(tmp_path: Path) -> None:
    catalog = ClientCatalog(tmp_path / "archive")
    panel = _valid_panel()
    catalog.create_panel(panel)
    path = catalog.panels_dir / f"{panel['panel_id']}__{panel['version']}.json"
    _corrupt_json_file(path)

    with pytest.raises(ClientCatalogError, match="PANEL_INVALID") as fetched:
        catalog.get_panel(panel["panel_id"])
    assert fetched.value.code == "PANEL_INVALID"
    listed = catalog.list_panels()
    assert listed["panels"] == []
    assert listed["dropped"]
    assert listed["dropped"][0]["id"] == panel["panel_id"]
    assert listed["dropped"][0]["reason"]


def test_corrupt_profile_is_invalid_not_missing(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    catalog = ClientCatalog(root)
    snapshot = make_profile(
        profile_id="temp-corrupt-profile",
        version="1.0.0",
        state="CANDIDATE",
        capability="DISCOVERY",
        required_inputs=[],
    )
    catalog.create_profile(snapshot)
    paths = list((root / "profile-registry" / "profiles").glob("profile-*.json"))
    assert paths
    _corrupt_json_file(paths[0])

    with pytest.raises(ClientCatalogError, match="PROFILE_INVALID") as fetched:
        catalog.get_profile("temp-corrupt-profile")
    assert fetched.value.code == "PROFILE_INVALID"
    listed = catalog.list_profiles()
    dropped_ids = {item["id"] for item in listed["dropped"]}
    assert "temp-corrupt-profile" in dropped_ids
    assert all(
        item["profile_id"] != "temp-corrupt-profile" for item in listed["profiles"]
    )


def test_broken_agency_catalog_is_dropped_not_empty_silence(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    catalog = ClientCatalog(root)
    broken = tmp_path / "broken-agency"
    (broken / "sources").mkdir(parents=True)
    (broken / "sources" / "LICENSE").write_text("x\n", encoding="utf-8")
    (broken / "inventory.v1.json").write_text("{not-json", encoding="utf-8")
    catalog.agency_catalog_root = broken

    listed = catalog.list_profiles()
    assert listed["dropped"]
    assert str(broken) in listed["dropped"][0]["id"]
    assert listed["dropped"][0]["reason"]

    (broken / "profiles" / "agency-broken").mkdir(parents=True)
    (broken / "profiles" / "agency-broken" / "snapshot.json").write_text(
        "{}", encoding="utf-8"
    )
    with pytest.raises(ClientCatalogError, match="PROFILE_INVALID") as fetched:
        catalog.get_profile("agency-broken")
    assert fetched.value.code == "PROFILE_INVALID"


def test_invalid_external_root_is_warned_on_list_runs_and_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "no-such-catalog"
    monkeypatch.setenv("RESEARCH_SWARM_EXTERNAL_ROOTS", str(missing))
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(tmp_path / "archive"),
        launcher=lambda _: None,
    )
    listed = service.list_runs()
    assert listed["runs"] == []
    assert listed["warnings"]
    assert listed["warnings"][0]["root"] == str(missing.resolve())
    assert listed["warnings"][0]["reason"]
    searched = service.search_evidence("anything")
    assert searched["matches"] == []
    assert searched["warnings"]
    assert searched["warnings"][0]["root"] == str(missing.resolve())
