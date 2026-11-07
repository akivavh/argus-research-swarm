"""TEAM publication must remain distinct and preserve legacy contracts."""

from __future__ import annotations

import hashlib
import json
import base64
from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.archive import RunArchive
from research_swarm.controller import ResearchController
from research_swarm.contracts.compiler import CompilationError, compile_shared_contract
from research_swarm.contracts.shared_v1 import CONTRACT_VERSION
from research_swarm.publication import publish_controller_result
from research_swarm.models import ArchiveError
from research_swarm.provider import ScriptedProvider
from research_swarm.retention import RetentionStore
from research_swarm.roster import build_roster
from research_swarm.service import ResearchService
from research_swarm.team_board_mcp_server import (
    MAX_ENTRIES, MAX_LINE_CHARS, TEAM_BOARD_RELATIVE_PATH, post_coverage,
)
from research_swarm.capability_usage import CapabilityAuditError, team_board_snapshot
from scripts.shared_research_contract import (
    ContractValidationError, project_research_result_v0, run_adapter, validate_contract,
)
from tests.test_client_selected_controller import _librarian_envelope, _lookup, _member_from_snapshot
from tests.test_dynamic_controller import request
from tests.test_issue_60_team_topology import _two_members
from tests.test_issue_87_contract_compiler import (
    _inject_unbound_claims,
    _two_member_clean_result,
    _as_v1_0_0,
)


def _team_result(root: Path):
    # The fixture supplies an independently valid two-member compiler input.
    # The existing TEAM controller test covers the actual TEAM dispatch path.
    result = _two_member_clean_result(root, suffix="team-publication")
    result.route_mode = "TEAM"
    result.executed_topology = "TEAM"
    result.request["mode"] = "TEAM"
    return result


def _post(root: Path) -> Path:
    board = root / TEAM_BOARD_RELATIVE_PATH
    post_coverage(
        board,
        host_member_id="librarian",
        url="https://example.test/policy",
        finding="Policy retrieved.",
        next_direction="counter evidence",
    )
    return board


def test_team_contract_binds_board_and_effective_version(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    board = _post(tmp_path)
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    document = contract.document
    version = "shared-research-contract.v1.3.0"
    assert document["schema_version"] == version
    assert document["router_decision"]["mode"] == "COORDINATED_TEAM"
    assert document["intake"]["human_override"]["pinned_mode"] == "COORDINATED_TEAM"
    assert document["router_decision"]["human_override"]["pinned_mode"] == "COORDINATED_TEAM"
    assert document["audit"]["adapters"][0]["target_schema"] == version
    assert document["intake"]["source_contract"].endswith(version)
    assert {
        "path": TEAM_BOARD_RELATIVE_PATH,
        "sha256": hashlib.sha256(board.read_bytes()).hexdigest(),
    } in document["audit"]["input_artifacts"]
    assert any("not reproducible" in row for row in document["audit"]["warnings"])
    assert len(document["claims"]) == len(result.claims)
    assert CONTRACT_VERSION == "shared-research-contract.v1.2.0"


@pytest.mark.parametrize("mode", ["SINGLE", "BATCHES", "PANEL"])
def test_legacy_topologies_keep_v1_2_default(tmp_path: Path, mode: str) -> None:
    result = _two_member_clean_result(tmp_path, suffix=f"legacy-{mode.lower()}")
    result.route_mode = mode
    result.request["mode"] = mode
    contract = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert contract.document["schema_version"] == "shared-research-contract.v1.2.0"
    assert all(
        row["path"] != TEAM_BOARD_RELATIVE_PATH
        for row in contract.document["audit"]["input_artifacts"]
    )


def test_team_compiler_rejects_missing_board(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    with pytest.raises(CompilationError) as caught:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert caught.value.code == "TEAM_BOARD_MISSING"


def test_team_compiler_rejects_malformed_board(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    board = tmp_path / TEAM_BOARD_RELATIVE_PATH
    board.parent.mkdir(parents=True, exist_ok=True)
    board.write_text("not-json\n", encoding="utf-8")
    with pytest.raises(CompilationError) as caught:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert caught.value.code == "TEAM_BOARD_INVALID"


def test_team_compiler_translates_archive_path_rejection(tmp_path: Path, monkeypatch) -> None:
    result = _team_result(tmp_path)

    def reject(_archive, _relative):
        raise ArchiveError("archive path escapes run")

    monkeypatch.setattr(RunArchive, "_safe_relative", reject)
    with pytest.raises(CompilationError) as caught:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert caught.value.code == "TEAM_BOARD_INVALID"


def test_team_subset_preserves_board_and_only_bound_claims(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    _post(tmp_path)
    unbound = set(_inject_unbound_claims(result, 1))
    published = publish_controller_result(
        result, artifact_root=tmp_path, verify_artifacts=False
    )
    assert published.contract_kind == "subset"
    assert published.contract_document is not None
    document = published.contract_document
    assert document["schema_version"] == "shared-research-contract.v1.3.0"
    assert unbound.isdisjoint(row["claim_id"] for row in document["claims"])
    assert any(
        row["path"] == TEAM_BOARD_RELATIVE_PATH
        for row in document["audit"]["input_artifacts"]
    )


def test_team_receipt_reports_observed_posts_without_asserting_reads(tmp_path: Path) -> None:
    result = _team_result(tmp_path / "fixture")
    # These synthetic selection refs are deliberately not real provider captures.
    # This test exercises receipt finalization, not successful source publication.
    result.retained_artifacts.clear()
    catalog = Catalog(tmp_path / "catalog")
    run = catalog.create_run(result.request, owner_id="owner", client_id="client")
    lease = catalog.acquire_lease(run.run_id, "offline-test")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        client_id="client",
        fencing_token=lease.fencing_token,
    )
    archive = catalog.archive(run.run_id)
    board = _post(archive.path)
    payload = result.to_dict()
    payload["run_id"] = run.run_id
    service = ResearchService(
        root=catalog.root,
        owner_id="owner",
        client_id="client",
        catalog=catalog,
        launcher=lambda _: None,
    )
    service._finalize(run.run_id, "COMPLETED", payload, lease.fencing_token)
    receipt = json.loads((archive.path / "final/run-receipt.v1.json").read_text(encoding="utf-8"))
    snapshot = receipt["team_board"]
    assert snapshot["entry_count"] == 1
    assert snapshot["posting_member_count"] == 1
    assert snapshot["sha256"] == hashlib.sha256(board.read_bytes()).hexdigest()
    assert "read_count" not in snapshot
    assert receipt["capability_usage"]["team_topology"]["used"] is True
    assert archive.verify().valid


def test_v1_3_does_not_silently_gain_legacy_projection(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    _post(tmp_path)
    document = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    ).document
    with pytest.raises(ContractValidationError) as caught:
        run_adapter("shared-research-contract.v1.3.0", "research-result.v0", document)
    assert caught.value.code == "unregistered_adapter"


def test_team_board_digest_is_verified_by_existing_validator(tmp_path: Path) -> None:
    result = _team_result(tmp_path)
    board = _post(tmp_path)
    document = compile_shared_contract(
        result, artifact_root=tmp_path, verify_artifacts=False
    ).to_dict()
    # Source/profile refs in this fixture are synthetic; the existing validator
    # independently verifies the board using the exact audit artifact it emits.
    document["audit"]["input_artifacts"] = [
        row for row in document["audit"]["input_artifacts"]
        if row["path"] == TEAM_BOARD_RELATIVE_PATH
    ]
    from research_swarm.shared_research_contract import _verify_artifact

    artifact = document["audit"]["input_artifacts"][0]
    _verify_artifact(tmp_path, artifact, "$.audit.input_artifacts[0]")
    board.write_text("changed\n", encoding="utf-8")
    with pytest.raises(ContractValidationError) as caught:
        _verify_artifact(tmp_path, artifact, "$.audit.input_artifacts[0]")
    assert caught.value.code == "artifact_hash_mismatch"


def _completed_team_catalog(
    root: Path, *, topology: str = "TEAM", board_override: bytes | None = None,
    request_mode: str | None = None,
):
    """Use real Catalog/Controller/Service paths with retained fixture bytes."""
    librarian, critic = _two_members()
    roster = build_roster(
        roster_id="offline-team-publication",
        topology=topology,
        selecting_client={"client_kind": "CLI", "client_name": "offline-test"},
        members=[
            _member_from_snapshot(librarian, member_id="librarian"),
            _member_from_snapshot(critic, member_id="critic"),
        ],
        selection_reason=f"{topology} publication boundary regression.",
        panel_non_substitutability_reason="Discovery and counterevidence have different methods.",
    )
    catalog = Catalog(root)
    payload = request(mode=request_mode or topology)
    run = catalog.create_run(payload, owner_id="owner", client_id="client", roster=roster)
    archive = catalog.archive(run.run_id)
    lease = catalog.acquire_lease(run.run_id, "offline-finalization")
    catalog.update_run(
        run.run_id, state="RUNNING", owner_id="owner", client_id="client",
        fencing_token=lease.fencing_token,
    )

    def selection_sink(run_id, branch_id, attempt_id, snapshot, reason):
        return dict(catalog.archive_profile_selection(
            run_id, branch_id, attempt_id, snapshot, reason, "owner", "client"
        ))

    quote = "The official policy names the current pipeline architecture."
    provider = ScriptedProvider([
        _librarian_envelope(
            "https://example.test/team-policy", quote, source_id="policy", claim_id="policy"
        ),
        _librarian_envelope(
            "https://example.test/team-counter", quote, source_id="counter", claim_id="counter"
        ),
    ])
    result = ResearchController(
        provider,
        RetentionStore(archive.path),
        profile_selection_sink=selection_sink,
        profile_lookup=_lookup({
            (row["profile_id"], row["version"]): row for row in (librarian, critic)
        }),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(payload, run.run_id, roster=roster)
    if topology == "TEAM":
        board = _post(archive.path)
        if board_override is not None:
            board.write_bytes(board_override)
    service = ResearchService(
        root=catalog.root, owner_id="owner", client_id="client", catalog=catalog,
        launcher=lambda _: None,
    )
    service._write_mode_resolution(
        run.run_id, service._mode_resolution_note(payload, roster)
    )
    service._finalize(run.run_id, result.state, result.to_dict(), lease.fencing_token)
    return service, catalog, run.run_id, result


def test_team_real_finalization_readback_and_seal(tmp_path: Path) -> None:
    service, catalog, run_id, result = _completed_team_catalog(tmp_path / "catalog")
    contract = json.loads(base64.b64decode(
        service.read_artifact(run_id, "shared-research-contract-v1")["data_base64"]
    ))
    receipt = json.loads(base64.b64decode(
        service.read_artifact(run_id, "run-receipt-v1")["data_base64"]
    ))
    from research_swarm.contracts.shared_v1 import SharedResearchContract

    SharedResearchContract.validate(
        contract, artifact_root=catalog.archive(run_id).path, verify_artifacts=True
    )
    assert str(catalog.get_run(run_id, "owner", "client").state) == "COMPLETED"
    assert receipt["contract_emitted"] is True
    assert contract["schema_version"] == "shared-research-contract.v1.3.0"
    assert contract["router_decision"]["mode"] == "COORDINATED_TEAM"
    assert len(contract["claims"]) == len(result.claims) == 2
    assert receipt["team_board"]["entry_count"] == 1
    assert receipt["capability_usage"]["team_topology"]["used"] is True
    assert service.verify_run(run_id)["valid"] is True


def test_auto_request_keeps_explicit_host_selected_team_roster(tmp_path: Path) -> None:
    service, catalog, run_id, result = _completed_team_catalog(
        tmp_path / "catalog", request_mode="AUTO"
    )
    assert result.request["mode"] == "AUTO"
    assert result.selection_mode == "CLIENT_SELECTED"
    assert result.executed_topology == "TEAM"
    assert catalog.load_roster(run_id)["topology"] == "TEAM"
    receipt = json.loads(base64.b64decode(
        service.read_artifact(run_id, "run-receipt-v1")["data_base64"]
    ))
    assert receipt["mode_resolution"]["requested"] == "AUTO"
    assert receipt["mode_resolution"]["effective"] == "TEAM"
    assert receipt["team_board"]["entry_count"] == 1
    assert _read_contract(service, run_id)["schema_version"] == "shared-research-contract.v1.3.0"
    assert service.verify_run(run_id)["valid"] is True


def _read_contract(service, run_id):
    return json.loads(base64.b64decode(
        service.read_artifact(run_id, "shared-research-contract-v1")["data_base64"]
    ))


def _projection_plan(document):
    document["synthesis"]["implementation_actions"] = ["Review the fixture evidence."]
    document["synthesis"]["verification_plan"] = ["Validate the retained fixture hashes."]
    return document


def test_direct_public_projection_rejects_valid_team_v1_3(tmp_path: Path) -> None:
    service, catalog, run_id, _ = _completed_team_catalog(tmp_path / "catalog")
    document = _projection_plan(_read_contract(service, run_id))
    archive = catalog.archive(run_id)
    assert validate_contract(document, artifact_root=archive.path)["ok"] is True
    assert service.verify_run(run_id)["valid"] is True
    with pytest.raises(ContractValidationError) as registered:
        run_adapter("shared-research-contract.v1.3.0", "research-result.v0", document)
    assert registered.value.code == "unregistered_adapter"
    with pytest.raises(ContractValidationError) as direct:
        project_research_result_v0(document, artifact_root=archive.path)
    assert direct.value.code == "unregistered_adapter"


@pytest.mark.parametrize("version", ["1.0.0", "1.1.0", "1.2.0"])
def test_direct_public_projection_preserves_legacy_versions(tmp_path: Path, version: str) -> None:
    service, catalog, run_id, _ = _completed_team_catalog(
        tmp_path / "catalog", topology="PANEL"
    )
    document = _projection_plan(_read_contract(service, run_id))
    if version != "1.2.0":
        document = _as_v1_0_0(document)
        old = "shared-research-contract.v1.0.0"
        selected = f"shared-research-contract.v{version}"
        document["schema_version"] = selected
        document["intake"]["source_contract"] = document["intake"]["source_contract"].replace(old, selected)
        document["audit"]["adapters"][0]["target_schema"] = selected
    archive = catalog.archive(run_id)
    before = json.dumps(document, sort_keys=True)
    projected = project_research_result_v0(document, artifact_root=archive.path)
    assert projected["result"]["schema_version"] == "research-result.v0"
    assert json.dumps(document, sort_keys=True) == before


@pytest.mark.parametrize("malformation", [
    "member_only", "finding_list", "invalid_timestamp", "missing_locator",
    "both_locators", "unknown_field", "oversized_finding", "next_direction_list",
    "missing_timestamp", "naive_timestamp", "numeric_member", "missing_finding",
])
def test_snapshot_rejects_rows_the_board_producer_cannot_emit(
    tmp_path: Path, malformation: str
) -> None:
    result = _team_result(tmp_path)
    board = _post(tmp_path)
    row = json.loads(board.read_text(encoding="utf-8"))
    if malformation == "member_only":
        row = {"member_id": row["member_id"]}
    elif malformation == "finding_list":
        row["finding"] = ["not-a-text-line"]
    elif malformation == "invalid_timestamp":
        row["ts"] = "not-a-timestamp"
    elif malformation == "missing_locator":
        row.pop("url")
    elif malformation == "both_locators":
        row["source_id"] = "second-locator"
    elif malformation == "unknown_field":
        row["disposition"] = "adopt"
    elif malformation == "oversized_finding":
        row["finding"] = "x" * (MAX_LINE_CHARS + 1)
    elif malformation == "next_direction_list":
        row["next_direction"] = ["not-a-text-line"]
    elif malformation == "missing_timestamp":
        row.pop("ts")
    elif malformation == "naive_timestamp":
        row["ts"] = row["ts"].split("+")[0]
    elif malformation == "numeric_member":
        row["member_id"] = 1
    elif malformation == "missing_finding":
        row.pop("finding")
    invalid = (json.dumps(row) + "\n").encode("utf-8")
    board.write_bytes(invalid)
    with pytest.raises(CapabilityAuditError) as snapshot:
        team_board_snapshot(RunArchive.from_run_dir(tmp_path))
    assert snapshot.value.code == "TEAM_BOARD_INVALID"
    with pytest.raises(CompilationError) as publication:
        compile_shared_contract(result, artifact_root=tmp_path, verify_artifacts=False)
    assert publication.value.code == "TEAM_BOARD_INVALID"
    assert board.read_bytes() == invalid


def test_snapshot_reuses_the_existing_board_entry_cap(tmp_path: Path) -> None:
    board = _post(tmp_path)
    valid = board.read_bytes()
    board.write_bytes(valid * (MAX_ENTRIES + 1))
    with pytest.raises(CapabilityAuditError) as snapshot:
        team_board_snapshot(RunArchive.from_run_dir(tmp_path))
    assert snapshot.value.code == "TEAM_BOARD_INVALID"


def test_invalid_board_is_preserved_without_proved_posts_or_contract(tmp_path: Path) -> None:
    invalid = b'{"member_id":"librarian"}\n'
    service, catalog, run_id, result = _completed_team_catalog(
        tmp_path / "catalog", board_override=invalid
    )
    receipt = json.loads(base64.b64decode(
        service.read_artifact(run_id, "run-receipt-v1")["data_base64"]
    ))
    payload = json.loads(base64.b64decode(
        service.read_artifact(run_id, "controller-result-v1")["data_base64"]
    ))
    assert receipt["contract_emitted"] is False
    assert receipt["team_board"] == {"error": "TEAM_BOARD_INVALID"}
    assert receipt["capability_usage"]["team_topology"]["used"] is False
    assert len(payload["claims"]) == len(result.claims) == 2
    assert (catalog.archive(run_id).path / TEAM_BOARD_RELATIVE_PATH).read_bytes() == invalid
    assert service.verify_run(run_id)["valid"] is True
