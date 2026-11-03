"""Issue #227: a RUNNING recovery refused for engine identity ends BLOCKED.

A dead supervisor used to leave the catalog RUNNING after
ENGINE_IDENTITY_MISMATCH. One get must seal that run as BLOCKED, verify
must accept the archive, and the supervisor log must record start and exit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.engine_identity import (
    ENGINE_IDENTITY_MISMATCH_RELATIVE,
    write_engine_identity_mismatch,
)
from research_swarm.models import RunState
from research_swarm.service import ResearchService, ServiceError

_ROOT = Path(__file__).resolve().parents[1]
_REMEDY = "reinstall the sealed version to resume, or continue the run on the new engine"


def _identity(commit: str, branch: str, dirty: bool) -> dict[str, Any]:
    return {
        "schema_version": "engine-identity.v1",
        "distribution_tree_sha256": commit,
        "package_version": "0.1.0",
        "source": "checkout",
        "commit": commit,
        "branch": branch,
        "dirty": dirty,
    }


def _patch_capture(monkeypatch: pytest.MonkeyPatch, current: dict[str, Any]) -> None:
    def fake_capture(**_kwargs: object) -> dict[str, Any]:
        return dict(current["value"])

    monkeypatch.setattr(
        "research_swarm.engine_identity.capture_engine_identity", fake_capture
    )
    monkeypatch.setattr(
        "research_swarm.catalog.capture_engine_identity", fake_capture
    )


def _service(tmp_path: Path) -> tuple[Catalog, ResearchService]:
    catalog = Catalog(tmp_path)
    constructed = {"called": False}

    def provider_factory() -> None:
        constructed["called"] = True
        raise AssertionError("provider must not be constructed on ENGINE_IDENTITY_MISMATCH")

    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _run_id: (_ for _ in ()).throw(
            AssertionError("in-flight mismatch recovery must not detach a supervisor")
        ),
        provider_factory=provider_factory,
    )
    service._provider_was_constructed = constructed  # type: ignore[attr-defined]
    return catalog, service


def _running_orphan(catalog: Catalog, *, expired_owner: bool) -> Any:
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared"},
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "dead-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    if expired_owner:
        with catalog._transaction() as connection:
            connection.execute(
                "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
                (run.run_id,),
            )
    else:
        with catalog._transaction() as connection:
            connection.execute(
                "UPDATE runs SET lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL "
                "WHERE run_id=?",
                (run.run_id,),
            )
    return catalog.get_run(run.run_id, "owner", "codex")


def _assert_blocked(service: ResearchService, catalog: Catalog, run_id: str, sealed: dict[str, Any], current: dict[str, Any]) -> None:
    record = catalog.get_run(run_id, "owner", "codex")
    assert record.state is RunState.BLOCKED
    assert record.result is not None
    error = record.result["error"]
    assert error["code"] == "ENGINE_IDENTITY_MISMATCH"
    message = error["message"]
    assert sealed["commit"] in message
    assert current["commit"] in message
    assert sealed["branch"] in message
    assert current["branch"] in message
    assert sealed["distribution_tree_sha256"] in message
    assert current["distribution_tree_sha256"] in message
    assert _REMEDY in message
    verified = service.verify_run(run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"
    log = catalog.archive(run_id).path / "runtime" / "supervisor.log"
    text = log.read_text(encoding="utf-8")
    assert "supervisor start" in text
    assert "supervisor exit code=ENGINE_IDENTITY_MISMATCH" in text
    again = service.get_research(run_id)
    assert again["state"] == "BLOCKED"
    assert "recovery_requested" not in again


def test_running_recovery_mismatch_blocks_on_one_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sealed = _identity("a" * 40, "fix/issue-224-continue-ceiling", False)
    current = _identity("b" * 40, "main", False)
    holder = {"value": sealed}
    _patch_capture(monkeypatch, holder)
    catalog, service = _service(tmp_path)
    run = _running_orphan(catalog, expired_owner=False)
    holder["value"] = current

    polled = service.get_research(run.run_id)

    assert polled["state"] == "BLOCKED"
    assert polled["result"]["error"]["code"] == "ENGINE_IDENTITY_MISMATCH"
    assert "recovery_requested" not in polled
    assert service._provider_was_constructed["called"] is False  # type: ignore[attr-defined]
    _assert_blocked(service, catalog, run.run_id, sealed, current)


def test_prior_mismatch_on_a_dead_running_run_still_blocks_on_one_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same shape as the #224 canary: RUNNING, expired lease, refusal already journaled."""

    sealed = _identity("c" * 40, "fix/issue-224-continue-ceiling", False)
    journaled = _identity("d" * 40, "main", False)
    current = _identity("e" * 40, "fix/issue-227-engine-mismatch-blocked", False)
    holder = {"value": sealed}
    _patch_capture(monkeypatch, holder)
    catalog, service = _service(tmp_path)
    run = _running_orphan(catalog, expired_owner=True)
    payload = {
        "code": "ENGINE_IDENTITY_MISMATCH",
        "expected": {
            "distribution_tree_sha256": sealed["distribution_tree_sha256"],
            "package_version": sealed["package_version"],
            "source": sealed["source"],
            "commit": sealed["commit"],
            "branch": sealed["branch"],
            "dirty": sealed["dirty"],
        },
        "actual": {
            "distribution_tree_sha256": journaled["distribution_tree_sha256"],
            "package_version": journaled["package_version"],
            "source": journaled["source"],
            "commit": journaled["commit"],
            "branch": journaled["branch"],
            "dirty": journaled["dirty"],
        },
    }
    archive = catalog.archive(run.run_id)
    write_engine_identity_mismatch(archive, payload)
    archive.append_event(
        "ENGINE_IDENTITY_MISMATCH",
        payload,
        event_id=f"evt_engine-identity-mismatch-{run.run_id}",
    )
    catalog.update_run(
        run.run_id,
        result={"run_id": run.run_id, "state": "QUEUED", "error": {**payload, "message": "stale"}},
        owner_id="owner",
        client_id="codex",
    )
    log = archive.path / "runtime" / "supervisor.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")
    holder["value"] = current

    polled = service.get_research(run.run_id)

    assert polled["state"] == "BLOCKED"
    assert polled["result"]["error"]["code"] == "ENGINE_IDENTITY_MISMATCH"
    assert service._provider_was_constructed["called"] is False  # type: ignore[attr-defined]
    _assert_blocked(service, catalog, run.run_id, sealed, current)
    events = [
        json.loads(line)
        for line in archive.events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(event["event_type"] == "ENGINE_IDENTITY_MISMATCH" for event in events)


def test_supervisor_writes_start_and_exit_when_recovery_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sealed = _identity("f" * 40, "fix/sealed", False)
    current = _identity("9" * 40, "main", False)
    holder = {"value": sealed}
    _patch_capture(monkeypatch, holder)
    catalog, service = _service(tmp_path)
    run = _running_orphan(catalog, expired_owner=False)
    holder["value"] = current

    with pytest.raises(ServiceError) as failure:
        service.supervise(run.run_id)

    assert failure.value.code == "ENGINE_IDENTITY_MISMATCH"
    assert _REMEDY in failure.value.args[0] or _REMEDY in str(failure.value)
    record = catalog.get_run(run.run_id, "owner", "codex")
    assert record.state is RunState.BLOCKED
    text = (catalog.archive(run.run_id).path / "runtime" / "supervisor.log").read_text(
        encoding="utf-8"
    )
    start = text.index("supervisor start")
    exit_at = text.index("supervisor exit code=ENGINE_IDENTITY_MISMATCH")
    assert start < exit_at
    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"


def test_troubleshooting_documents_upgrade_with_runs_in_flight() -> None:
    guide = (_ROOT / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
    assert "Upgrading Argus with runs in flight" in guide
    assert "ENGINE_IDENTITY_MISMATCH" in guide
    assert "BLOCKED" in guide
    assert _REMEDY in guide
    assert "runtime/supervisor.log" in guide
