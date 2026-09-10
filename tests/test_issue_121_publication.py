"""Issue #121: one publication path for live finalize and replay.

Publication tests hit the real callsites (``ResearchService._finalize`` and
``replay_sealed_run``) on the same sealed ledger. Artifact-byte verification
through ``read_path_against_recorded_seal`` is owned by #118; these tests
require an external recorded digest and never hash the copy's own manifest.
Ledger-path comparisons use ``verify_artifacts=False`` and are labelled as
such; they are not the verified replay demanded of criterion 4 / the canary.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from research_swarm.service import ResearchService
from scripts.replay_sealed_run import replay_sealed_run
from tests.test_client_selected_controller import (
    _execute_two_member_panel_catalog,
    _librarian_envelope,
)


def _panel_script() -> dict[str, list[Any]]:
    quote = "The official policy names the current pipeline architecture."
    sibling = "Sibling paper remains the official policy."
    return {
        "branch:roster:librarian": [
            _librarian_envelope(
                "https://example.test/pub-policy",
                quote,
                source_id="official",
                claim_id="policy",
            )
        ],
        "branch:roster:red-team": [
            _librarian_envelope(
                "https://example.test/pub-sibling",
                sibling,
                source_id="sibling",
                claim_id="sibling-claim",
            )
        ],
    }


def _seal_live_panel(tmp_path: Path) -> tuple[Any, Any, str, Path, str]:
    result, _provider, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path,
        suffix="pub-live-replay",
        script=_panel_script(),
    )
    service = ResearchService(
        root=tmp_path / "catalog",
        owner_id="owner",
        client_id="client",
        catalog=catalog,
        launcher=lambda _: None,
    )
    lease = catalog.acquire_lease(run_id, "test-supervisor")
    catalog.update_run(
        run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="client",
    )
    assert result.contract_ready, {
        "state": result.state,
        "n_claims": len(result.claims),
        "n_sources": len(result.sources),
        "n_evidence": len(result.evidence),
        "n_branches": len(result.branches),
    }
    archive_path = catalog.archive(run_id).path
    retention_root = tmp_path / "retention"
    if retention_root.is_dir():
        for src in retention_root.rglob("*"):
            if src.is_file():
                dest = archive_path / src.relative_to(retention_root)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
    service._finalize(run_id, result.state, result.to_dict(), lease.fencing_token)
    record = catalog.get_run(run_id, "owner", "client")
    recorded = record.seal_sha256
    assert isinstance(recorded, str) and recorded
    archive_path = catalog.archive(run_id).path
    return service, catalog, run_id, archive_path, recorded


def _publication_view(
    *,
    contract_emitted: bool,
    omitted_claims: list[Any],
    omitted_packets: list[Any],
    downgraded: list[Any],
    synthesis_claims: int,
) -> dict[str, Any]:
    """Comparable publication surface. Variable fields (timestamps, engine,
    event hashes, generated ids) are excluded by construction.
    """

    packet_reasons = sorted(
        {
            str(row.get("reason") or "")
            for row in omitted_packets
            if isinstance(row, dict)
        }
    )
    return {
        "contract_emitted": contract_emitted,
        "omitted_claim_count": len(omitted_claims),
        "omitted_packet_reasons": packet_reasons,
        "downgraded_reasons": sorted(
            str(row.get("reason") or "")
            for row in downgraded
            if isinstance(row, dict)
        ),
        "synthesis_claims": synthesis_claims,
    }


def test_replay_requires_external_recorded_seal_digest(tmp_path: Path) -> None:
    _service, _catalog, _run_id, archive_path, _recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-no-digest"
    shutil.copytree(archive_path, copy)
    with pytest.raises((TypeError, ValueError)):
        replay_sealed_run(copy, out_dir=tmp_path / "out-no-digest", verify_artifacts=False)


def test_finalize_and_replay_agree_on_publication_ledger_path(tmp_path: Path) -> None:
    service, catalog, run_id, archive_path, recorded = _seal_live_panel(tmp_path)
    live_receipt = json.loads(
        base64.b64decode(service.read_artifact(run_id, "run-receipt-v1")["data_base64"])
    )
    live_record = json.loads(
        base64.b64decode(
            service.read_artifact(run_id, "research-record-v1")["data_base64"]
        )
    )
    assert live_receipt.get("state") == "COMPLETED", live_receipt.get("error")
    assert "derived_from_seal" not in live_receipt
    assert "derived_from_seal" not in live_record

    copy = tmp_path / "replay-copy"
    shutil.copytree(archive_path, copy)
    original_final = archive_path / "final" / "run-receipt.v1.json"
    original_mtime = original_final.stat().st_mtime
    original_bytes = original_final.read_bytes()

    out_dir = tmp_path / "replay-out"
    report = replay_sealed_run(
        copy,
        out_dir=out_dir,
        verify_artifacts=False,
        recorded_seal_sha256=recorded,
    )
    assert original_final.stat().st_mtime == original_mtime
    assert original_final.read_bytes() == original_bytes

    replay_receipt = json.loads((out_dir / "run-receipt.v1.json").read_text(encoding="utf-8"))
    replay_record = json.loads(
        (out_dir / "research-record.v1.json").read_text(encoding="utf-8")
    )
    derived = replay_receipt["derived_from_seal"]
    assert derived["seal_sha256"] == recorded
    assert derived.get("origin_kind") != "copy_local_manifest"
    assert "engine" in derived
    assert replay_record["derived_from_seal"]["seal_sha256"] == recorded
    assert "engine" in replay_receipt

    live_view = _publication_view(
        contract_emitted=bool(live_receipt.get("contract_emitted")),
        omitted_claims=list(live_receipt.get("omitted_claims") or []),
        omitted_packets=list(live_receipt.get("omitted_packets") or []),
        downgraded=list(live_receipt.get("downgraded_claims") or []),
        synthesis_claims=len(live_record.get("claims") or []),
    )
    replay_view = _publication_view(
        contract_emitted=bool(report.get("contract_emitted")),
        omitted_claims=list((report.get("subset_omitted") or {}).get("omitted_claims") or []),
        omitted_packets=list((report.get("subset_omitted") or {}).get("omitted_packets") or []),
        downgraded=list((report.get("subset_omitted") or {}).get("downgraded_claims") or []),
        synthesis_claims=int(report.get("n_synthesis_claims") or 0),
    )
    assert live_view == replay_view
    assert live_view["contract_emitted"] is True


def test_replay_does_not_write_original_final(tmp_path: Path) -> None:
    _service, _catalog, _run_id, archive_path, recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-final"
    shutil.copytree(archive_path, copy)
    before = {
        path.relative_to(copy / "final"): path.read_bytes()
        for path in (copy / "final").glob("*")
        if path.is_file()
    }
    replay_sealed_run(
        copy,
        out_dir=tmp_path / "replay-out-final",
        verify_artifacts=False,
        recorded_seal_sha256=recorded,
    )
    after = {
        path.relative_to(copy / "final"): path.read_bytes()
        for path in (copy / "final").glob("*")
        if path.is_file()
    }
    assert after == before
