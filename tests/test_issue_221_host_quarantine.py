"""A host-blocked raw source is quarantined; it does not fail the seal."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.service import ResearchService

_BLOCKED_NAME = "blocked-raw.html"
_KEPT_NAME = "kept-raw.html"
_BLOCKED_CLAIM = "Blocked shop page is the only support."
_KEPT_CLAIM = "Readable page still supports this price."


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


def _running_result(
    catalog: Catalog, service: ResearchService
) -> tuple[Any, dict[str, Any], int, Path]:
    del service
    run = catalog.create_run(
        {"question": "q", "deliverable": "d", "visibility": "shared"},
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
    raw_dir = catalog.archive(run.run_id).path / "sources" / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    blocked_path = raw_dir / _BLOCKED_NAME
    kept_path = raw_dir / _KEPT_NAME
    blocked_bytes = b"<html>blocked by host</html>"
    kept_bytes = b"kept source bytes"
    blocked_path.write_bytes(blocked_bytes)
    kept_path.write_bytes(kept_bytes)
    blocked_relative = f"sources/raw/{_BLOCKED_NAME}"
    kept_relative = f"sources/raw/{_KEPT_NAME}"
    request = dict(run.request)
    request["preset"] = {"preset_id": "everyday-decision", "version": "1.0.3"}
    result = {
        "run_id": run.run_id,
        "request": request,
        "state": "COMPLETED",
        "route_mode": "SINGLE",
        "route_reason": "No material expansion was useful.",
        "branches": [],
        "attempts": [],
        "sources": [
            {
                "source_id": "source-blocked",
                "url": "https://shop.example/blocked",
                "kind": "material",
                "access_state": "retrieved",
            },
            {
                "source_id": "source-kept",
                "url": "https://shop.example/kept",
                "kind": "material",
                "access_state": "retrieved",
            },
        ],
        "claims": [
            {"claim_id": "claim-blocked", "text": _BLOCKED_CLAIM},
            {"claim_id": "claim-kept", "text": _KEPT_CLAIM},
        ],
        "evidence": [
            {
                "evidence_id": "evidence-blocked",
                "claim_id": "claim-blocked",
                "source_id": "source-blocked",
                "evidence_relation": "supports",
                "disposition": "adopt",
            },
            {
                "evidence_id": "evidence-kept",
                "claim_id": "claim-kept",
                "source_id": "source-kept",
                "evidence_relation": "supports",
                "disposition": "adopt",
            },
        ],
        "followups": [],
        "coverage": [],
        "retained_artifacts": [
            {
                "source_id": "source-blocked",
                "raw_path": blocked_relative,
                "raw_sha256": hashlib.sha256(blocked_bytes).hexdigest(),
                "raw_byte_count": len(blocked_bytes),
                "media_type": "text/html",
            },
            {
                "source_id": "source-kept",
                "raw_path": kept_relative,
                "raw_sha256": hashlib.sha256(kept_bytes).hexdigest(),
                "raw_byte_count": len(kept_bytes),
                "media_type": "text/html",
            },
        ],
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
    return run, result, lease.fencing_token, blocked_path


def test_unreadable_raw_source_is_quarantined_and_its_claim_is_not_adopted(
    tmp_path: Path, monkeypatch: Any
) -> None:
    catalog, service = _service(tmp_path)
    run, result, token, blocked_path = _running_result(catalog, service)
    real_read_bytes = Path.read_bytes

    def read_bytes(self: Path) -> bytes:
        if self.name == _BLOCKED_NAME:
            raise OSError(22, "Invalid argument", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)

    service._finalize(run.run_id, "COMPLETED", result, token)

    verified = service.verify_run(run.run_id)
    assert verified["valid"] is True
    assert verified["seal_digest_state"] == "MATCHED"
    assert service.get_research(run.run_id)["state"] == "COMPLETED"

    archive = catalog.archive(run.run_id)
    seal = json.loads(archive.seal_path.read_text(encoding="utf-8"))
    sealed_paths = {entry["path"] for entry in seal["files"]}
    blocked_relative = f"sources/raw/{_BLOCKED_NAME}"
    kept_relative = f"sources/raw/{_KEPT_NAME}"
    assert blocked_relative not in sealed_paths
    assert kept_relative in sealed_paths
    excluded = seal["excluded"]
    assert excluded == [
        {
            "path": blocked_relative,
            "access_state": "quarantined_by_host",
            "errno": 22,
            "reason": "OSError(22): Invalid argument",
        }
    ]

    receipt = archive.read_json("final/run-receipt.v1.json")
    assert receipt["host_quarantined_sources"] == [
        {
            "path": blocked_relative,
            "access_state": "quarantined_by_host",
            "errno": 22,
            "reason": "OSError(22): Invalid argument",
            "source_id": "source-blocked",
        }
    ]

    record = archive.read_json("final/research-record.v1.json")
    sources = {row["source_id"]: row for row in record["sources"]}
    assert sources["source-blocked"]["access_state"] == "quarantined_by_host"
    assert sources["source-kept"]["access_state"] == "retrieved"
    evidence = {row["claim_id"]: row for row in record["evidence"]}
    assert evidence["claim-blocked"]["disposition"] != "adopt"
    assert evidence["claim-kept"]["disposition"] == "adopt"

    brief = (archive.path / "final" / "brief.md").read_text(encoding="utf-8")
    heading = "### Cuarentena del host"
    assert heading in brief
    quarantined_section = brief.split(heading, 1)[1].split("\n## ", 1)[0]
    assert _BLOCKED_CLAIM in quarantined_section
    assert _KEPT_CLAIM not in quarantined_section
    assert blocked_path.is_file()

    monkeypatch.undo()
    released = service.verify_run(run.run_id)
    assert released["valid"] is True
    assert released["seal_digest_state"] == "MATCHED"
    assert list(released["errors"]) == []
