"""Issue #83: unstamped legacy runs can be supervised and cancelled.

A missing ``runtime/engine-identity.v1.json`` is not ENGINE_IDENTITY_MISMATCH.
The supervisor adopts the live identity. Cancel is applied before any identity
comparison and does not construct the provider. ``profiles normalize`` counts
only live leases as active.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.engine_identity import (
    ENGINE_IDENTITY_MISMATCH_RELATIVE,
    ENGINE_IDENTITY_RELATIVE,
    load_engine_identity,
    write_engine_identity_mismatch,
)
from research_swarm.models import RunState
from research_swarm.profiles import ProfileRegistry, ProfileRegistryError
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_engine_identity import _identity, _patch_capture
from tests.test_specialist_profiles import profile as make_profile
from tests.test_issue_81_profiles_normalize import _plant_historical


def _events(catalog: Catalog, run_id: str) -> list[dict[str, Any]]:
    text = catalog.archive(run_id).events_path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _unstamp(catalog: Catalog, run_id: str) -> None:
    path = catalog.archive(run_id).path / ENGINE_IDENTITY_RELATIVE
    path.unlink()
    assert load_engine_identity(catalog.archive(run_id)) is None


def _empty_output() -> dict[str, Any]:
    return {
        "summary": "The bounded fixture has no useful expansion.",
        "sources": [],
        "claims": [
            {
                "claim_id": "fixture-finding",
                "parent_claim_id": None,
                "text": "The bounded fixture records one finding so the member merges.",
                "claim_type": "material",
                "source_id": None,
                "relation": "supports",
                "quote": None,
                "locator": None,
                "temporal_state": "current_snapshot",
                "exact_gap": "Exact retained support is missing.",
                "actionable_gap": False,
                "source_says": None,
                "evidence_supports": None,
                "semantic_rationale": "Fixture explicitly adjudicates the quoted proposition.",
                "limitation_scope": None,
            }
        ],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "No novel useful next action remains.",
    }


def _expire_lease(catalog: Catalog, run_id: str) -> None:
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run_id,),
        )


def test_unstamped_run_supervisor_adopts_identity_and_completes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("dddddddddddddddddddddddddddddddddddddddd", "feat/issue-83", False)
    _patch_capture(monkeypatch, {"value": started})
    catalog = Catalog(tmp_path)
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    created = service.start_research(
        {"question": "q", "deliverable": "d", "search_plan": {"default": "web_first"}},
        idempotency_key="issue-83-adopt",
        roster=minimal_qualified_roster(),
    )
    run_id = created["run_id"]
    _unstamp(catalog, run_id)
    write_engine_identity_mismatch(
        catalog.archive(run_id),
        {
            "code": "ENGINE_IDENTITY_MISMATCH",
            "expected": {
                "distribution_tree_sha256": None,
                "package_version": None,
                "source": None,
                "commit": None,
                "branch": None,
                "dirty": None,
            },
            "actual": started,
        },
    )

    service.supervise(run_id)

    adopted = load_engine_identity(catalog.archive(run_id))
    assert adopted is not None
    assert adopted["commit"] == started["commit"]
    assert adopted["branch"] == started["branch"]
    events = _events(catalog, run_id)
    assert any(event["event_type"] == "engine_identity_adopted" for event in events)
    assert not any(event["event_type"] == "ENGINE_IDENTITY_MISMATCH" for event in events)
    polled = service.get_research(run_id)
    assert polled["state"] == "COMPLETED"
    receipt = catalog.archive(run_id).read_json("final/run-receipt.v1.json")
    assert receipt["engine"]["commit"] == started["commit"]


def test_cancel_requested_unstamped_run_cancels_before_identity_and_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee", "feat/issue-83", False)
    _patch_capture(monkeypatch, {"value": started})
    constructed = {"called": False}

    def provider_factory() -> None:
        constructed["called"] = True
        raise AssertionError("provider must not be constructed when cancelling")

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=provider_factory,
    )
    created = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="issue-83-cancel",
        roster=minimal_qualified_roster(),
    )
    run_id = created["run_id"]
    _unstamp(catalog, run_id)
    service.cancel_research(run_id, idempotency_key="issue-83-cancel-key")

    service.supervise(run_id)

    assert constructed["called"] is False
    record = catalog.get_run(run_id, "owner", "codex")
    assert record.state is RunState.CANCELLED
    events = _events(catalog, run_id)
    assert any(event["event_type"] == "CANCEL_REQUESTED" for event in events)
    assert not any(event["event_type"] == "ENGINE_IDENTITY_MISMATCH" for event in events)
    assert load_engine_identity(catalog.archive(run_id)) is None
    receipt = catalog.archive(run_id).read_json("final/run-receipt.v1.json")
    assert receipt["state"] == "CANCELLED"
    mismatch_path = catalog.archive(run_id).path / ENGINE_IDENTITY_MISMATCH_RELATIVE
    assert not mismatch_path.is_file()


def test_present_distinct_stamp_still_engine_identity_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "feat/worktree", False)
    running = _identity("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "main", False)
    current = {"value": started}
    _patch_capture(monkeypatch, current)
    constructed = {"called": False}

    def provider_factory() -> None:
        constructed["called"] = True
        raise AssertionError("provider must not be constructed on ENGINE_IDENTITY_MISMATCH")

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=provider_factory,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    current["value"] = running

    with pytest.raises(ServiceError) as failure:
        service.supervise(run.run_id)

    assert failure.value.code == "ENGINE_IDENTITY_MISMATCH"
    assert constructed["called"] is False
    record = catalog.get_run(run.run_id, "owner", "codex")
    assert record.state is RunState.QUEUED
    stamped = load_engine_identity(catalog.archive(run.run_id))
    assert stamped is not None
    assert stamped["commit"] == started["commit"]


def test_normalize_dry_run_lists_expired_lease_as_orphan_and_refuses_live_lease(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "archive"
    snapshot = make_profile(profile_id="issue-83-orphan")
    _plant_historical(root / "profile-registry", snapshot)
    catalog = Catalog(root)
    orphan = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="cli",
    )
    lease = catalog.acquire_lease(orphan.run_id, "dead-supervisor")
    catalog.update_run(
        orphan.run_id,
        state=RunState.RUNNING,
        owner_id="owner",
        client_id="cli",
        fencing_token=lease.fencing_token,
    )
    _expire_lease(catalog, orphan.run_id)

    assert main(["--root", str(root), "profiles", "normalize", "--dry-run"]) == 0
    dry = capsys.readouterr().out
    assert f"ignored orphan: {orphan.run_id}=RUNNING" in dry
    assert "lease_expires_at=" in dry

    live = catalog.create_run(
        {"question": "q2", "deliverable": "d2"},
        owner_id="owner",
        client_id="cli",
    )
    catalog.acquire_lease(live.run_id, "live-supervisor")
    assert main(["--root", str(root), "profiles", "normalize", "--dry-run"]) == 2
    refused = json.loads(capsys.readouterr().out)
    assert refused["error"]["code"] == "REGISTRY_ACTIVE_RUNS"
    assert live.run_id in refused["error"]["message"]
    assert orphan.run_id not in refused["error"]["message"]


def test_unstamped_stale_mismatch_does_not_block_get_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("ffffffffffffffffffffffffffffffffffffffff", "feat/issue-83", False)
    _patch_capture(monkeypatch, {"value": started})
    launches: list[str] = []
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=launches.append,
        provider_factory=lambda: (_ for _ in ()).throw(
            AssertionError("get_research must not construct a provider")
        ),
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    _unstamp(catalog, run.run_id)
    write_engine_identity_mismatch(
        catalog.archive(run.run_id),
        {"code": "ENGINE_IDENTITY_MISMATCH", "expected": {}, "actual": started},
    )
    catalog.update_run(
        run.run_id,
        result={
            "run_id": run.run_id,
            "state": "QUEUED",
            "error": {"code": "ENGINE_IDENTITY_MISMATCH", "message": "stale"},
        },
        owner_id="owner",
        client_id="codex",
    )
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET created_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run.run_id,),
        )

    polled = service.get_research(run.run_id)
    assert polled["recovery_requested"] is True
    assert launches == [run.run_id]
