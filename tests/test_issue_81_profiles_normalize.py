"""Issue #81: live registry files rewritten by a pre-#72 engine fail early.

A stored content_sha256 that does not match the current canonical form is
PROFILE_INVALID and names `profiles normalize`. The owner CLI verb rewrites
those files. Sealed roster pins are unchanged.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.client_catalog import ClientCatalog, ClientCatalogError
from research_swarm.mcp_server import create_server
from research_swarm.models import (
    RunState,
    drop_historical_qualification_state,
    specialist_profile_content_sha256,
)
from research_swarm.profiles import ProfileRegistry, ProfileRegistryError
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import ensure_minimal_roster_profile, minimal_qualified_roster
from tests.test_cli_mcp import FakeService
from tests.test_client_catalog_api import _explicit_member, _selecting_client
from tests.test_specialist_profiles import profile as make_profile


def _identity_name(profile_id: str, version: str) -> str:
    digest = hashlib.sha256(f"{profile_id}\0{version}".encode("utf-8")).hexdigest()
    return f"profile-{digest}.json"


def _canonical_file_bytes(snapshot: Mapping[str, Any]) -> bytes:
    return json.dumps(
        snapshot,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8") + b"\n"


def _plant_historical(registry_root: Path, snapshot: Mapping[str, Any]) -> tuple[Path, str, str]:
    """Write a pre-#72 registry file: historical field plus a hash that includes it."""

    historical = dict(snapshot)
    historical["qualification_state"] = "CANDIDATE"
    historical["content_sha256"] = specialist_profile_content_sha256(historical)
    canonical = drop_historical_qualification_state(historical)
    profiles_dir = registry_root / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    path = profiles_dir / _identity_name(str(historical["profile_id"]), str(historical["version"]))
    path.write_bytes(_canonical_file_bytes(historical))
    return path, str(historical["content_sha256"]), str(canonical["content_sha256"])


def test_get_profile_rejects_historical_hash_then_normalize_repairs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "archive"
    snapshot = make_profile(profile_id="issue-81-historical")
    path, old_hash, new_hash = _plant_historical(root / "profile-registry", snapshot)
    assert old_hash != new_hash
    catalog = ClientCatalog(root)

    with pytest.raises(ClientCatalogError, match="PROFILE_INVALID") as fetched:
        catalog.get_profile("issue-81-historical")
    assert fetched.value.code == "PROFILE_INVALID"
    assert "normalize" in fetched.value.message

    assert main(["--root", str(root), "profiles", "normalize"]) == 0
    table = capsys.readouterr().out
    assert f"issue-81-historical@{snapshot['version']}: {old_hash} -> {new_hash}" in table
    repaired = json.loads(path.read_text(encoding="utf-8"))
    assert "qualification_state" not in repaired
    loaded = catalog.get_profile("issue-81-historical")["profile"]
    assert loaded["content_sha256"] == new_hash
    assert loaded["content_sha256"] == specialist_profile_content_sha256(loaded)

    assert main(["--root", str(root), "profiles", "normalize"]) == 0
    second = capsys.readouterr().out
    assert f"issue-81-historical@{snapshot['version']}: sin cambios" in second
    assert (root / "profile-registry" / "normalize-backup").is_dir()


def test_normalize_refuses_running_or_queued_runs(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    snapshot = make_profile(profile_id="issue-81-busy")
    _plant_historical(root / "profile-registry", snapshot)
    catalog = Catalog(root)
    queued = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="cli",
    )
    assert queued.state is RunState.QUEUED
    lease = catalog.acquire_lease(queued.run_id, "normalize-guard")
    registry = ProfileRegistry(root / "profile-registry")
    with pytest.raises(ProfileRegistryError) as refused:
        registry.normalize()
    assert refused.value.code == "REGISTRY_ACTIVE_RUNS"
    assert queued.run_id in str(refused.value)

    catalog.update_run(
        queued.run_id,
        state=RunState.RUNNING,
        owner_id="owner",
        client_id="cli",
        fencing_token=lease.fencing_token,
    )
    with pytest.raises(ProfileRegistryError) as running:
        registry.normalize(dry_run=True)
    assert running.value.code == "REGISTRY_ACTIVE_RUNS"


def test_resolve_roster_old_pin_after_normalize_is_hash_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    snapshot = make_profile(profile_id="issue-81-pin")
    _path, old_hash, new_hash = _plant_historical(root / "profile-registry", snapshot)
    catalog = ClientCatalog(root)
    ProfileRegistry(root / "profile-registry").normalize()
    loaded = catalog.get_profile("issue-81-pin")["profile"]
    assert loaded["content_sha256"] == new_hash
    members = [
        _explicit_member(
            catalog,
            "issue-81-pin",
            member_id="m1",
            profile_content_sha256=old_hash,
        )
    ]
    with pytest.raises(ClientCatalogError, match="ROSTER_PROFILE_HASH_MISMATCH") as mismatch:
        catalog.resolve_roster(
            selecting_client=_selecting_client(),
            selection_reason="pin after normalize",
            members=members,
        )
    assert mismatch.value.code == "ROSTER_PROFILE_HASH_MISMATCH"
    assert old_hash in mismatch.value.message
    assert new_hash in mismatch.value.message


def test_supervisor_rejects_noncanonical_profile_before_provider(tmp_path: Path) -> None:
    root = tmp_path
    ensure_minimal_roster_profile(root)
    constructed = {"called": False}

    def provider_factory() -> None:
        constructed["called"] = True
        raise AssertionError("provider must not be constructed on PROFILE_INVALID")

    catalog = Catalog(root)
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=provider_factory,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="issue-81-supervisor",
        roster=minimal_qualified_roster(),
    )
    snapshot = ensure_minimal_roster_profile(root)
    _plant_historical(root / "profile-registry", snapshot)

    with pytest.raises(ServiceError) as failure:
        service.supervise(started["run_id"])
    assert failure.value.code == "PROFILE_INVALID"
    assert "normalize" in failure.value.message
    assert constructed["called"] is False
    record = catalog.get_run(started["run_id"], "owner", "cli")
    assert record.state is RunState.QUEUED


def test_normalize_dry_run_prints_table_and_does_not_write(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "archive"
    snapshot = make_profile(profile_id="issue-81-dry")
    path, old_hash, new_hash = _plant_historical(root / "profile-registry", snapshot)
    original = path.read_bytes()
    assert main(["--root", str(root), "profiles", "normalize", "--dry-run"]) == 0
    table = capsys.readouterr().out
    assert f"issue-81-dry@{snapshot['version']}: {old_hash} -> {new_hash}" in table
    assert path.read_bytes() == original
    assert not (root / "profile-registry" / "normalize-backup").exists()


def test_mcp_does_not_expose_profiles_normalize() -> None:
    import asyncio

    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}
    assert "normalize" not in names
    assert all("normalize" not in name for name in names)
