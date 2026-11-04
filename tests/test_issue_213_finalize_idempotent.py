"""Finalization must be replayable, and a dead supervisor must not leave RUNNING."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest

from research_swarm.archive import ArchiveError
from research_swarm.catalog import Catalog
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService


def _service(tmp_path: Path) -> tuple[Catalog, ResearchService]:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _run_id: None,
    )
    return catalog, service


def _running_result(catalog: Catalog, service: ResearchService) -> tuple[Any, dict[str, Any], int]:
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared", "search_plan": {"default": "web_first"}},
        owner_id="owner",
        client_id="codex",
    )
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    result = {
        "run_id": run.run_id,
        "request": run.request,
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
        "created_at": run.created_at,
        "completed_at": run.updated_at,
    }
    return run, result, lease.fencing_token


def _final_bytes(root: Path, run_id: str) -> dict[str, bytes]:
    final = root / "runs" / run_id / "final"
    return {path.name: path.read_bytes() for path in sorted(final.iterdir()) if path.is_file()}


def test_finalize_twice_keeps_identical_bytes_and_a_valid_seal(tmp_path: Path) -> None:
    catalog, service = _service(tmp_path)
    run, result, token = _running_result(catalog, service)

    service._finalize(run.run_id, "COMPLETED", result, token)
    before = _final_bytes(tmp_path, run.run_id)
    archive = catalog.archive(run.run_id)
    assert archive.sealed

    service._finalize(run.run_id, "COMPLETED", result, token)

    assert _final_bytes(tmp_path, run.run_id) == before
    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"
    assert service.get_research(run.run_id)["state"] == "COMPLETED"


def test_interrupted_seal_seals_existing_bytes_on_the_next_finalize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, service = _service(tmp_path)
    run, result, token = _running_result(catalog, service)
    real_seal = catalog.seal_run

    def fail_once(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(catalog, "seal_run", real_seal)
        raise ArchiveError("seal interrupted before manifest")

    monkeypatch.setattr(catalog, "seal_run", fail_once)
    with pytest.raises(ArchiveError, match="seal interrupted"):
        service._finalize(run.run_id, "COMPLETED", result, token)

    before = _final_bytes(tmp_path, run.run_id)
    assert "controller-result.v1.json" in before
    assert "run-receipt.v1.json" in before
    assert not catalog.archive(run.run_id).sealed
    assert service.get_research(run.run_id)["state"] == "RUNNING"

    divergent = dict(result)
    divergent["warnings"] = ["second pass must not rewrite the archive"]
    service._finalize(run.run_id, "COMPLETED", divergent, token)

    assert _final_bytes(tmp_path, run.run_id) == before
    assert b"second pass must not rewrite" not in before["controller-result.v1.json"]
    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"
    assert service.get_research(run.run_id)["state"] == "COMPLETED"


def test_failed_archive_without_a_supervisor_becomes_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, service = _service(tmp_path)
    run, result, token = _running_result(catalog, service)
    result = dict(result)
    result["state"] = "FAILED"
    result["error"] = {
        "code": "PROVIDER_ARCHIVE_INDEX_FAILED",
        "message": "unreadable retained source",
    }
    real_seal = catalog.seal_run

    def fail_once(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(catalog, "seal_run", real_seal)
        raise ArchiveError("seal interrupted before manifest")

    monkeypatch.setattr(catalog, "seal_run", fail_once)
    with pytest.raises(ArchiveError):
        service._finalize(run.run_id, "FAILED", result, token)

    # The test lease is still held. Drop it the way a dead supervisor does.
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL WHERE run_id=?",
            (run.run_id,),
        )

    launches: list[str] = []

    def recover(run_id: str) -> None:
        launches.append(run_id)
        service.supervise(run_id)

    service._launcher = recover
    polled = service.get_research(run.run_id)
    assert launches == [run.run_id]
    assert polled["recovery_requested"] is True
    assert polled["state"] == "RUNNING"

    done = service.get_research(run.run_id)
    assert done["state"] == "FAILED"
    assert "recovery_requested" not in done
    assert done["result"]["error"]["code"] == "PROVIDER_ARCHIVE_INDEX_FAILED"
    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"


def test_supervisor_crash_before_seal_is_logged_and_recovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, service = _service(tmp_path)
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared", "search_plan": {"default": "web_first"}},
        owner_id="owner",
        client_id="codex",
    )
    provider = ScriptedProvider(
        [
            {
                "summary": "Recovered once.",
                "sources": [],
                "claims": [],
                "branch_proposals": [],
                "gaps": [],
                "coverage": [],
                "stop_reason": "No novel useful next action remains.",
            }
        ],
        resolved_model="grok-4.6",
    )
    service._provider_factory = lambda: provider
    real_seal = catalog.seal_run

    def fail_once(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(catalog, "seal_run", real_seal)
        raise ArchiveError("seal interrupted before manifest")

    monkeypatch.setattr(catalog, "seal_run", fail_once)
    with pytest.raises(ArchiveError, match="seal interrupted"):
        service.supervise(run.run_id)

    assert service.get_research(run.run_id)["state"] == "RUNNING"
    log = tmp_path / "runs" / run.run_id / "runtime" / "supervisor.log"
    assert log.is_file()
    assert "seal interrupted before manifest" in log.read_text(encoding="utf-8")
    before = _final_bytes(tmp_path, run.run_id)

    service.supervise(run.run_id)

    assert _final_bytes(tmp_path, run.run_id) == before
    done = service.get_research(run.run_id)
    assert done["state"] == "COMPLETED"
    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"


def test_detached_supervisor_keeps_a_log_path(tmp_path: Path) -> None:
    _catalog, service = _service(tmp_path)
    log = tmp_path / "runs" / "rs_log" / "runtime" / "supervisor.log"
    command = [
        "python",
        "-m",
        "research_swarm.cli",
        "--root",
        str(tmp_path),
        "_supervise",
        "rs_log",
    ]
    child_env = {
        "PATH": "controlled-path",
        "RESEARCH_SWARM_ROOT": str(tmp_path),
        "RESEARCH_SWARM_OWNER_ID": "owner",
        "RESEARCH_SWARM_CLIENT_ID": "codex",
        "RESEARCH_SWARM_SUPERVISOR_LOG": str(log),
    }
    exported = service._windows_supervisor_environment(child_env)
    assert exported["RESEARCH_SWARM_SUPERVISOR_LOG"] == str(log)

    arguments = service._windows_cim_create_arguments(command, child_env)
    encoded = arguments["CommandLine"].rsplit(" ", 1)[-1]
    script = base64.b64decode(encoded).decode("utf-16le")
    assert str(log) in script
    assert "DEVNULL" not in script
