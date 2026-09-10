"""Issue #121: one publication path for live finalize and replay.

Publication tests hit the real callsites (``ResearchService._finalize`` and
``replay_sealed_run``) on the same sealed ledger. Replay input is read through
``read_path_against_recorded_seal`` (#118): external catalog digest, inventory
membership, and the hash of the bytes actually returned. A copy's own
recomputed manifest is never the expected digest.
"""

from __future__ import annotations

import base64
import json
import shutil
from copy import deepcopy
from pathlib import Path
from collections.abc import Mapping
from typing import Any

import pytest

from research_swarm.models import ArchiveError
from research_swarm.service import ResearchService
from scripts.replay_sealed_run import replay_sealed_run
from tests.test_client_selected_controller import (
    _execute_two_member_panel_catalog,
    _librarian_envelope,
)

MISMATCH_SHA = "f" * 64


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


def _tree_file_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _inject_citation_mismatch(result: Any) -> str:
    packet = next(
        row
        for row in result.evidence
        if isinstance(row, dict)
        and row.get("source_id")
        and isinstance(row.get("citation"), dict)
        and row["citation"].get("artifact_sha256")
    )
    packet["citation"]["artifact_sha256"] = MISMATCH_SHA
    return str(packet["claim_id"])


def _subset_leaves_citation_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reproduce the historical subset gap: it did not drop citation mismatches.

    ``publish_controller_result`` must then unbind and compile a tighter subset.
    """

    from research_swarm import publication as publication_mod
    from research_swarm.contracts.compiler import (
        client_selected_representable_result as real_subset,
    )

    def wrapper(result):
        sources = {
            str(row["source_id"]): row
            for row in result.sources
            if isinstance(row, dict) and row.get("source_id")
        }
        for packet in result.evidence:
            if not isinstance(packet, dict) or packet.get("source_id") is None:
                continue
            citation = packet.get("citation")
            if not isinstance(citation, dict):
                continue
            cited = citation.get("artifact_sha256")
            source = sources.get(str(packet["source_id"]))
            artifact = source.get("artifact_ref") if isinstance(source, dict) else None
            actual = artifact.get("sha256") if isinstance(artifact, dict) else None
            if cited and cited != actual:
                empty = {
                    "omitted_claims": [],
                    "omitted_packets": [],
                    "omitted_sources": [],
                    "rebound_packets": [],
                    "downgraded_claims": [],
                }
                return deepcopy(result), empty
        return real_subset(result)

    monkeypatch.setattr(
        publication_mod, "client_selected_representable_result", wrapper
    )


def _keep_sealed_ledger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replay remarge rebuilds from attempt_outputs; this test needs the sealed ledger."""

    import scripts.replay_sealed_run as replay_mod

    monkeypatch.setattr(replay_mod, "rebuild_premerge_ledger", lambda result, request: {})
    monkeypatch.setattr(replay_mod, "restage_attempt_outputs", lambda result: 0)
    monkeypatch.setattr(
        replay_mod, "merge_restaged", lambda result, run_dir, **kwargs: None
    )


def _contract_claim_surface(document: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(document, Mapping):
        return []
    synthesis = document.get("synthesis") if isinstance(document.get("synthesis"), dict) else {}
    claims = synthesis.get("claims") or []
    rows = []
    for claim in claims:
        if not isinstance(claim, dict):
            continue
        rows.append(
            {
                "claim_id": claim.get("claim_id"),
                "text": claim.get("text"),
                "disposition": claim.get("disposition"),
            }
        )
    rows.sort(key=lambda row: str(row["claim_id"]))
    return rows


def _omission_surface(omitted: Mapping[str, Any] | None) -> dict[str, Any]:
    payload = omitted if isinstance(omitted, Mapping) else {}
    packets = []
    for row in payload.get("omitted_packets") or []:
        if not isinstance(row, dict):
            continue
        packets.append(
            {
                "evidence_id": row.get("evidence_id"),
                "claim_id": row.get("claim_id"),
                "reason": row.get("reason"),
            }
        )
    packets.sort(
        key=lambda row: (str(row["claim_id"]), str(row["evidence_id"]), str(row["reason"]))
    )
    return {
        "omitted_claims": sorted(str(item) for item in payload.get("omitted_claims") or []),
        "omitted_packets": packets,
        "downgraded": sorted(
            (str(row.get("claim_id")), str(row.get("reason")))
            for row in payload.get("downgraded_claims") or []
            if isinstance(row, dict)
        ),
    }


def _seal_mismatched_panel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, Any, str, Path, str, str]:
    _subset_leaves_citation_mismatch(monkeypatch)
    result, _provider, catalog, run_id = _execute_two_member_panel_catalog(
        tmp_path,
        suffix="pub-unfrozen",
        script=_panel_script(),
    )
    mismatched_claim = _inject_citation_mismatch(result)
    from research_swarm.publication import unbind_citation_mismatches

    unbound = unbind_citation_mismatches(deepcopy(result))
    assert mismatched_claim in unbound
    catalog.save_controller_checkpoint(
        run_id,
        result.to_dict(),
        owner_id="owner",
        client_id="client",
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
    return service, catalog, run_id, catalog.archive(run_id).path, recorded, mismatched_claim


def test_replay_requires_external_recorded_seal_digest(tmp_path: Path) -> None:
    _service, _catalog, _run_id, archive_path, _recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-no-digest"
    shutil.copytree(archive_path, copy)
    with pytest.raises((TypeError, ValueError)):
        replay_sealed_run(copy, out_dir=tmp_path / "out-no-digest", verify_artifacts=False)


def test_finalize_and_replay_agree_on_unfrozen_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, _catalog, run_id, archive_path, recorded, mismatched_claim = (
        _seal_mismatched_panel(tmp_path, monkeypatch)
    )
    live_receipt = json.loads(
        base64.b64decode(service.read_artifact(run_id, "run-receipt-v1")["data_base64"])
    )
    live_record = json.loads(
        base64.b64decode(
            service.read_artifact(run_id, "research-record-v1")["data_base64"]
        )
    )
    live_contract = json.loads(
        base64.b64decode(
            service.read_artifact(run_id, "shared-research-contract-v1")["data_base64"]
        )
    )
    assert live_receipt.get("state") == "COMPLETED", live_receipt.get("error")
    assert live_receipt.get("contract_emitted") is True
    assert "derived_from_seal" not in live_receipt
    assert "derived_from_seal" not in live_record

    copy = tmp_path / "replay-copy"
    shutil.copytree(archive_path, copy)
    original_final = archive_path / "final" / "run-receipt.v1.json"
    original_mtime = original_final.stat().st_mtime
    original_bytes = original_final.read_bytes()
    _keep_sealed_ledger(monkeypatch)

    out_dir = tmp_path / "replay-out"
    report = replay_sealed_run(
        copy,
        out_dir=out_dir,
        verify_artifacts=True,
        recorded_seal_sha256=recorded,
    )
    assert original_final.stat().st_mtime == original_mtime
    assert original_final.read_bytes() == original_bytes

    replay_receipt = json.loads((out_dir / "run-receipt.v1.json").read_text(encoding="utf-8"))
    replay_record = json.loads(
        (out_dir / "research-record.v1.json").read_text(encoding="utf-8")
    )
    replay_contract = json.loads(
        (out_dir / "shared-research-contract.v1.json").read_text(encoding="utf-8")
    )
    derived = replay_receipt["derived_from_seal"]
    assert derived["seal_sha256"] == recorded
    assert derived.get("origin_kind") != "copy_local_manifest"
    assert "engine" in derived
    assert replay_record["derived_from_seal"]["seal_sha256"] == recorded
    assert "engine" in replay_receipt
    assert report.get("contract_emitted") is True

    live_claims = _contract_claim_surface(live_contract)
    replay_claims = _contract_claim_surface(replay_contract)
    assert live_claims == replay_claims
    assert live_claims, live_contract
    live_omitted = _omission_surface(
        {
            "omitted_claims": list(live_receipt.get("omitted_claims") or []),
            "omitted_packets": list(live_receipt.get("omitted_packets") or []),
            "downgraded_claims": list(live_receipt.get("downgraded_claims") or []),
        }
    )
    replay_omitted = _omission_surface(report.get("subset_omitted"))
    assert live_omitted == replay_omitted
    assert mismatched_claim in live_omitted["omitted_claims"]
    assert mismatched_claim not in {row["claim_id"] for row in live_claims}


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


def test_replay_rejects_out_dir_overwriting_sealed_trees(tmp_path: Path) -> None:
    _service, _catalog, _run_id, archive_path, recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-overwrite"
    shutil.copytree(archive_path, copy)
    before = {
        "final": _tree_file_bytes(copy / "final"),
        "runtime": _tree_file_bytes(copy / "runtime"),
        "provider": _tree_file_bytes(copy / "provider"),
    }
    for unsafe in (copy / "final", copy / "runtime", copy / "provider", copy):
        with pytest.raises(ValueError, match="sealed"):
            replay_sealed_run(
                copy,
                out_dir=unsafe,
                verify_artifacts=False,
                recorded_seal_sha256=recorded,
            )
    assert _tree_file_bytes(copy / "final") == before["final"]
    assert _tree_file_bytes(copy / "runtime") == before["runtime"]
    assert _tree_file_bytes(copy / "provider") == before["provider"]


def test_replay_reads_checkpoint_bytes_against_catalog_anchor(tmp_path: Path) -> None:
    _service, _catalog, _run_id, archive_path, recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-tamper"
    shutil.copytree(archive_path, copy)
    checkpoint = copy / "runtime" / "checkpoint.v1.json"
    checkpoint.write_bytes(checkpoint.read_bytes() + b"\n")
    with pytest.raises(ArchiveError, match="hash mismatch"):
        replay_sealed_run(
            copy,
            out_dir=tmp_path / "out-tamper",
            verify_artifacts=False,
            recorded_seal_sha256=recorded,
        )


def test_replay_rejects_recomputed_copy_manifest_as_anchor(tmp_path: Path) -> None:
    from research_swarm.archive import RunArchive

    _service, _catalog, _run_id, archive_path, recorded = _seal_live_panel(tmp_path)
    copy = tmp_path / "replay-copy-reseal"
    shutil.copytree(archive_path, copy)
    checkpoint = copy / "runtime" / "checkpoint.v1.json"
    checkpoint.write_bytes(checkpoint.read_bytes() + b"\n")
    archive = RunArchive.from_run_dir(copy)
    archive.seal_path.unlink()
    archive.seal()
    with pytest.raises(ArchiveError, match="SEAL_DIGEST_MISMATCH"):
        replay_sealed_run(
            copy,
            out_dir=tmp_path / "out-reseal",
            verify_artifacts=False,
            recorded_seal_sha256=recorded,
        )
