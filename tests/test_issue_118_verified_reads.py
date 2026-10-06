"""Terminal record and evidence reads must be anchored to the catalog seal digest.

PR130 already stores and compares that digest. ``read_artifact`` against
``artifacts.sha256`` is not enough: the SQLite digest is mutable. These tests
cover the remaining #118 routes: ``get_research``, ``continue_research`` ingest,
``search_evidence`` resolution, and ``read_path_against_recorded_seal``.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from research_swarm.archive import sha256_bytes
from research_swarm.models import ArchiveError
from research_swarm.provider import ProviderArtifact, ScriptedProvider
from research_swarm.research_record import (
    PRIOR_RECORD_RELATIVE_PATH,
    RECORD_ARTIFACT_ID,
    RECORD_RELATIVE_PATH,
)
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster


QUOTE = "The retained document states the finding."


def _envelope(quote: str = QUOTE, *, source_id: str = "official", url: str | None = None) -> dict:
    source_url = url or "https://example.com/primary"
    return {
        "output": {
            "summary": "Primary documentation retained.",
            "sources": [
                {
                    "source_id": source_id,
                    "parent_source_id": None,
                    "kind": "material",
                    "url": source_url,
                    "title": "Policy",
                    "publisher": "Example",
                    "authority": "primary_publisher",
                    "scope": "about_the_world",
                    "observed_at": "2026-08-13",
                    "access_state": "retrieved",
                    "exact_gap": None,
                }
            ],
            "claims": [
                {
                    "claim_id": f"{source_id}-claim",
                    "parent_claim_id": None,
                    "text": quote,
                    "claim_type": "material",
                    "source_id": source_id,
                    "relation": "supports",
                    "quote": quote,
                    "locator": None,
                    "temporal_state": "current_snapshot",
                    "exact_gap": None,
                    "actionable_gap": False,
                    "source_says": True,
                    "evidence_supports": True,
                    "semantic_rationale": "The retained text exactly states the claim.",
                    "limitation_scope": None,
                }
            ],
            "branch_proposals": [],
            "gaps": [],
            "coverage": [],
            "stop_reason": "No novel useful next action remains.",
        },
        "artifacts": [
            ProviderArtifact(
                source_id=source_id,
                url=source_url,
                media_type="text/plain",
                raw_bytes=(quote + "\n").encode(),
                payload_kind="host_http_response",
                raw_http_response_verified=True,
            )
        ],
    }


def _service(tmp_path: Path, script) -> tuple[ResearchService, dict]:
    roster = minimal_qualified_roster()
    service = ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
        provider_factory=lambda: ScriptedProvider(script, resolved_model="grok-4.6"),
    )
    return service, roster


def _completed_parent(tmp_path: Path) -> tuple[ResearchService, str, dict]:
    def script(_invocation):
        return _envelope()

    service, roster = _service(tmp_path, script)
    started = service.start_research(
        {"question": "What does the source say?", "deliverable": "A source-bound brief"},
        idempotency_key="issue118-parent",
        roster=roster,
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])
    assert terminal["state"] == "COMPLETED"
    return service, started["run_id"], roster


def _rewrite_file_and_artifact_index(
    service: ResearchService, run_id: str, relative: str, artifact_id: str
) -> bytes:
    """Mutate disk bytes and the SQLite artifact digest together.

    ``read_artifact`` accepts this rewrite. A catalog-anchored read must not.
    """

    catalog = service.catalog
    path = catalog.archive(run_id).path / relative
    rewritten = path.read_bytes() + b"\n"
    path.write_bytes(rewritten)
    digest = sha256_bytes(rewritten)
    with sqlite3.connect(catalog.db_path) as connection:
        connection.execute(
            "UPDATE artifacts SET sha256=?, size=? WHERE run_id=? AND artifact_id=?",
            (digest, len(rewritten), run_id, artifact_id),
        )
    drifted = catalog.read_artifact(run_id, artifact_id)
    assert drifted["sha256"] == digest
    assert drifted["content"] == rewritten
    return rewritten


def _clear_recorded_digest(catalog, run_id: str) -> None:
    with sqlite3.connect(catalog.db_path) as connection:
        raw = connection.execute(
            "SELECT result_json FROM runs WHERE run_id=?", (run_id,)
        ).fetchone()[0]
        result = json.loads(raw) if raw else {}
        result.pop("seal", None)
        connection.execute(
            "UPDATE runs SET seal_sha256=NULL, seal_engine_json=NULL, result_json=? "
            "WHERE run_id=?",
            (json.dumps(result), run_id),
        )


def test_get_research_refuses_when_artifact_index_matches_drifted_bytes(
    tmp_path: Path,
) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    _rewrite_file_and_artifact_index(
        service, run_id, RECORD_RELATIVE_PATH, RECORD_ARTIFACT_ID
    )
    try:
        service.get_research(run_id)
        raised = False
    except ServiceError as exc:
        raised = True
        assert exc.code == "ARCHIVE_ERROR"
    assert raised, "get_research served bytes that only matched a mutable artifacts.sha256"


def test_continue_research_refuses_a_parent_record_that_only_matches_sqlite(
    tmp_path: Path,
) -> None:
    service, parent_id, roster = _completed_parent(tmp_path)
    _rewrite_file_and_artifact_index(
        service, parent_id, RECORD_RELATIVE_PATH, RECORD_ARTIFACT_ID
    )
    try:
        service.continue_research(
            parent_id,
            {"question": "What remains?", "deliverable": "A continuation"},
            idempotency_key="issue118-continue-tamper",
            roster_sha256=roster["roster_sha256"],
        )
        raised = False
    except ServiceError as exc:
        raised = True
        assert exc.code in {"ARCHIVE_ERROR", "PRIOR_RECORD_MISSING"}
    assert raised


def test_continue_receipt_and_ingest_carry_parent_seal(tmp_path: Path) -> None:
    def script(invocation):
        if invocation.prior_research_record is None:
            return _envelope()
        return _envelope(
            "The follow-up source extends the finding.",
            source_id="followup",
            url="https://example.com/followup",
        )

    service, roster = _service(tmp_path, script)
    started = service.start_research(
        {"question": "What does the source say?", "deliverable": "A source-bound brief"},
        idempotency_key="issue118-chain-1",
        roster=roster,
    )
    service.supervise(started["run_id"])
    parent = service.catalog.get_run(started["run_id"])
    assert parent.seal_sha256
    continued = service.continue_research(
        started["run_id"],
        {"question": "What remains after the prior run?", "deliverable": "A continuation"},
        idempotency_key="issue118-chain-2",
        roster_sha256=roster["roster_sha256"],
    )
    ingest = json.loads(
        (
            tmp_path
            / "archive"
            / "runs"
            / continued["run_id"]
            / PRIOR_RECORD_RELATIVE_PATH
        ).read_text(encoding="utf-8")
    )
    assert ingest["parent_seal"]["seal_sha256"] == parent.seal_sha256
    assert ingest["parent_seal"]["seal_digest_state"] == "MATCHED"
    service.supervise(continued["run_id"])
    receipt = json.loads(
        (
            tmp_path
            / "archive"
            / "runs"
            / continued["run_id"]
            / "final"
            / "run-receipt.v1.json"
        ).read_text(encoding="utf-8")
    )
    assert receipt["prior_record"]["parent_seal"]["seal_sha256"] == parent.seal_sha256
    assert receipt["prior_record"]["parent_run_id"] == started["run_id"]


def test_search_evidence_resolves_anchored_bytes_not_sqlite_text(tmp_path: Path) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    matches = service.search_evidence("retained", run_id=run_id)["matches"]
    assert matches, "parent run must index evidence for this test"
    row = matches[0]
    assert row["index_only"] is False
    assert row["artifact_sha256"]
    sealed_text = row["text"]
    sealed_uri = row["source_uri"]
    sealed_payload = row["payload"]
    with sqlite3.connect(service.catalog.db_path) as connection:
        connection.execute(
            "UPDATE evidence SET text=?, source_uri=?, payload_json=? "
            "WHERE run_id=? AND evidence_id=?",
            (
                "sqlite-only rewrite",
                "https://sqlite.example/tamper",
                json.dumps({"tampered": True}),
                run_id,
                row["evidence_id"],
            ),
        )
    again = service.search_evidence("retained", run_id=run_id)["matches"]
    sealed = next(item for item in again if item["evidence_id"] == row["evidence_id"])
    assert sealed["index_only"] is False
    assert sealed["text"] == sealed_text
    assert sealed["text"] != "sqlite-only rewrite"
    assert sealed["source_uri"] == sealed_uri
    assert sealed["source_uri"] != "https://sqlite.example/tamper"
    assert sealed["payload"] == sealed_payload
    assert sealed["payload"] != {"tampered": True}
    assert sealed["artifact_sha256"] == row["artifact_sha256"]


def test_search_evidence_invalid_durable_shape_is_never_sealed(tmp_path: Path) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    first = service.search_evidence("retained", run_id=run_id)["matches"][0]
    from research_swarm.catalog import _storage_name

    relative = f"runtime/evidence/{_storage_name(first['evidence_id'], 'evidence')}"
    path = service.catalog.archive(run_id).path / relative
    original = json.loads(path.read_text(encoding="utf-8"))
    original.pop("text", None)
    # The file is sealed; rewriting it must fail the hash and stay index-only.
    path.write_bytes(json.dumps(["not", "a", "mapping"]).encode("utf-8"))
    flagged = service.search_evidence("retained", run_id=run_id)["matches"][0]
    assert flagged["index_only"] is True
    assert "artifact_sha256" not in flagged


def test_search_evidence_does_not_seal_bytes_that_only_match_sqlite_artifact_index(
    tmp_path: Path,
) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    first = service.search_evidence("retained", run_id=run_id)["matches"][0]
    assert first["index_only"] is False
    relative = None
    with sqlite3.connect(service.catalog.db_path) as connection:
        row = connection.execute(
            "SELECT relative_path, artifact_id FROM artifacts WHERE run_id=? AND relative_path LIKE ?",
            (run_id, "runtime/evidence/%"),
        ).fetchone()
        if row is not None:
            relative, artifact_id = row
        else:
            relative = None
            artifact_id = first.get("artifact_id")
    if relative is None:
        # Evidence file is inventoried by the seal even without an artifacts row.
        from research_swarm.catalog import _storage_name

        relative = f"runtime/evidence/{_storage_name(first['evidence_id'], 'evidence')}"
        artifact_id = artifact_id or "missing"
        path = service.catalog.archive(run_id).path / relative
        path.write_bytes(path.read_bytes() + b"\n")
        if artifact_id != "missing":
            _rewrite_file_and_artifact_index(service, run_id, relative, artifact_id)
    else:
        _rewrite_file_and_artifact_index(service, run_id, relative, artifact_id)
    flagged = service.search_evidence("retained", run_id=run_id)["matches"][0]
    assert flagged["index_only"] is True
    assert "artifact_sha256" not in flagged


def test_search_evidence_without_catalog_anchor_is_never_sealed(tmp_path: Path) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    _clear_recorded_digest(service.catalog, run_id)
    record = service.catalog.get_run(run_id)
    assert record.seal_sha256 is None
    flagged = service.search_evidence("retained", run_id=run_id)["matches"][0]
    assert flagged["index_only"] is True
    assert "artifact_sha256" not in flagged


def test_get_research_matched_record_exposes_record_seal(tmp_path: Path) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    got = service.get_research(run_id)
    parent = service.catalog.get_run(run_id)
    assert "research_record" not in got
    assert got["record_seal"]["seal_digest_state"] == "MATCHED"
    assert got["record_seal"]["seal_sha256"] == parent.seal_sha256
    explicit = service.get_research(run_id, include_record=True)
    assert explicit["research_record"]["schema_version"] == "research-record.v1"


def test_get_research_legacy_without_anchor_flags_unrecorded_legacy(
    tmp_path: Path,
) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    _clear_recorded_digest(service.catalog, run_id)
    got = service.get_research(run_id)
    assert "research_record" not in got
    assert got["record_seal"]["seal_digest_state"] == "UNRECORDED_LEGACY"
    assert got["record_seal"]["seal_sha256"] is None
    explicit = service.get_research(run_id, include_record=True)
    assert explicit["research_record"]["schema_version"] == "research-record.v1"


def test_get_research_terminal_without_inventoried_record_keeps_state(
    tmp_path: Path,
) -> None:
    """A sealed run that never wrote research-record.v1 is not a drift error."""

    from tests.test_issue_118_seal_digest_in_catalog import _sealed_run

    catalog, run_id = _sealed_run(tmp_path / "store")
    service = ResearchService(
        root=tmp_path / "store",
        owner_id="owner",
        client_id="client",
        catalog=catalog,
        launcher=lambda _: None,
    )
    got = service.get_research(run_id)
    assert got["state"] == "COMPLETED"
    assert "research_record" not in got


def test_get_research_refuses_an_inventoried_record_that_is_gone(
    tmp_path: Path,
) -> None:
    service, run_id, _roster = _completed_parent(tmp_path)
    target = service.catalog.archive(run_id).path / RECORD_RELATIVE_PATH
    assert target.is_file()
    target.unlink()
    with pytest.raises(ServiceError) as caught:
        service.get_research(run_id)
    assert caught.value.code == "ARCHIVE_ERROR"


def test_read_path_against_recorded_seal_rejects_uninventoried_path(
    tmp_path: Path,
) -> None:
    from research_swarm.archive import read_path_against_recorded_seal

    service, run_id, _roster = _completed_parent(tmp_path)
    archive = service.catalog.archive(run_id)
    recorded = service.catalog.get_run(run_id).seal_sha256
    assert recorded
    try:
        read_path_against_recorded_seal(archive, "final/not-inventoried.txt", recorded)
        raised = False
    except ArchiveError as exc:
        raised = True
        assert "inventor" in str(exc).casefold() or "not in" in str(exc).casefold()
    assert raised


def test_read_path_against_recorded_seal_rejects_recomputed_manifest(
    tmp_path: Path,
) -> None:
    from research_swarm.archive import read_path_against_recorded_seal

    service, run_id, _roster = _completed_parent(tmp_path)
    archive = service.catalog.archive(run_id)
    recorded = service.catalog.get_run(run_id).seal_sha256
    retained = archive.path / RECORD_RELATIVE_PATH
    retained.write_bytes(retained.read_bytes() + b"\n")
    archive.seal_path.unlink()
    archive.seal()
    try:
        read_path_against_recorded_seal(archive, RECORD_RELATIVE_PATH, recorded)
        raised = False
    except ArchiveError:
        raised = True
    assert raised


def test_read_path_against_recorded_seal_refuses_copy_local_manifest(
    tmp_path: Path,
) -> None:
    from research_swarm.archive import read_path_against_recorded_seal

    service, run_id, _roster = _completed_parent(tmp_path)
    archive = service.catalog.archive(run_id)
    try:
        read_path_against_recorded_seal(archive, RECORD_RELATIVE_PATH, "")
        raised = False
    except ArchiveError as exc:
        raised = True
        assert "recorded" in str(exc).casefold()
    assert raised
