import json
import hashlib
import os
import subprocess
import threading
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import jsonschema
import pytest

import research_swarm.catalog as catalog_module
from research_swarm.archive import ArchiveError
from research_swarm.catalog import (
    Catalog,
    capacity_benchmark_pack_sha256,
)
from research_swarm.intake import validate_research_request
from research_swarm.models import (
    AccessDeniedError,
    BranchAttempt,
    BranchStatus,
    Capability,
    CatalogError,
    EvidenceBranch,
    IdempotencyConflict,
    IntakeError,
    ResearchMode,
    RouteValidationError,
    RunState,
    StaleFencingToken,
    specialist_profile_content_sha256,
    validate_branch_attempt,
    validate_evidence_branch,
    validate_specialist_profile_snapshot,
)
from research_swarm.routing import choose_route, validate_route


ROOT = Path(__file__).resolve().parents[1]


def request(**overrides):
    value = {
        "schema_version": "research-request.v1",
        "question": "What does the primary documentation establish?",
        "deliverable": "A cited report with explicit gaps.",
    }
    value.update(overrides)
    return value


def test_schemas_are_valid_and_intake_rejects_prefill():
    schema_dir = ROOT / "schemas"
    if schema_dir.is_dir():
        for name in (
            "research-request.v1.schema.json",
            "evidence-branch.v1.schema.json",
            "branch-attempt.v1.schema.json",
            "runtime-event.v1.schema.json",
            "pending-input-request.v1.schema.json",
            "research-input-binding.v1.schema.json",
            "specialist-profile-snapshot.v1.schema.json",
            "specialist-profile-evaluation.v1.schema.json",
            "specialist-profile-promotion-receipt.v1.schema.json",
            "capacity-benchmark-pack.v1.schema.json",
        ):
            path = schema_dir / name
            if not path.is_file():
                continue
            jsonschema.Draft202012Validator.check_schema(
                json.loads(path.read_text(encoding="utf-8"))
            )
    normalized = validate_research_request(request(social_scope=["X", "Reddit"]))
    assert normalized.mode is ResearchMode.AUTO
    assert normalized.social_scope == ("X", "Reddit")
    with pytest.raises(IntakeError, match="prefilled"):
        validate_research_request(request(work_units=[{"objective": "already routed"}]))
    with pytest.raises(IntakeError, match="prefilled"):
        validate_research_request(request(constraints=[{"gold_facts": ["answer"]}]))
    with pytest.raises(IntakeError, match="local machine"):
        validate_research_request(request(seed_urls=["http://localhost/admin"]))
    with pytest.raises(IntakeError, match="private or special-use"):
        validate_research_request(request(seed_urls=["http://127.0.0.1/admin"]))


def branch(branch_id, capability, objective=None, **kwargs):
    return EvidenceBranch(
        branch_id,
        None,
        capability,
        objective or branch_id,
        idempotency_key=f"key-{branch_id}",
        **kwargs,
    )


def profile_snapshot(state="CANDIDATE", capability="SCIENTIFIC_METHOD"):
    value = {
        "schema_version": "specialist-profile-snapshot.v1",
        "profile_id": "systematic-reviewer",
        "version": "1.0.0",
        "content_sha256": "",
        "qualification_state": state,
        "domain": "scientific literature",
        "capability": capability,
        "mission": "Assess study methods against a reproducible checklist.",
        "verifiable_deliverables": ["method assessment"],
        "method_checklist": ["identify design", "check limitations"],
        "source_hierarchy": ["primary study", "registered protocol"],
        "limits": ["does not infer missing data"],
        "contraindications": ["non-scientific claim"],
        "stop_rules": ["no novel action remains"],
        "required_tools": ["WebSearch", "WebFetch"],
        "required_inputs": ["root claim"],
        "output_schema": {"type": "object", "required": ["assessment"]},
        "provenance": {
            "origin": "clean-room local profile",
            "license": "internal",
            "upstream_commit": None,
            "upstream_path": None,
            "upstream_sha256": None,
        },
        "qualification": {
            "workload_ids": [],
            "run_ids": [],
            "metrics": {},
            "known_failures": [],
            "decision_reason": "Awaiting controlled qualification.",
            "qualification_binding": None,
            "head_to_head_refs": [],
        },
    }
    if state in {"QUALIFIED", "PREFERRED"}:
        value["qualification"]["qualification_binding"] = {
            "kernel_sha256": "1" * 64,
            "requested_model": "grok-4.6",
            "resolved_model": "grok-4.6",
            "observed_backend_model": "grok-4.6-build",
            "tool_contract_version": "web-tools.v1",
            "tool_contract_sha256": "4" * 64,
            "output_schema_sha256": "2" * 64,
            "benchmark_pack": {
                "pack_id": "science-held-out",
                "version": "1",
                "content_sha256": "3" * 64,
            },
            "scope": {"domain": "scientific literature"},
        }
        if state == "PREFERRED":
            value["qualification"]["head_to_head_refs"] = ["benchmark:comparison:1"]
    value["content_sha256"] = specialist_profile_content_sha256(value)
    return value


def capacity_pack(**config_overrides):
    config = {
        "tool_contract": {
            "version": "web-tools.v1",
            "allowed_tools": ["WebSearch", "WebFetch"],
        },
        "reasoning_effort": "provider_default",
        "subagents": False,
    }
    config.update(config_overrides)
    value = {
        "schema_version": "capacity-benchmark-pack.v1",
        "pack_id": "local-capacity",
        "version": "1",
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "workloads": [
            {
                "workload_id": f"work-{index}",
                "question": f"Find the official capacity fixture {index}.",
                "deliverable": "A source-first answer with explicit gaps.",
                "capability": "SOURCE_TRACE",
                "objective": f"Trace fixture {index} to primary material.",
            }
            for index in range(8)
        ],
        "config": config,
        "pack_sha256": "",
    }
    value["pack_sha256"] = capacity_benchmark_pack_sha256(value)
    return value


def capacity_result(level, pack, **overrides):
    config_hash = hashlib.sha256(
        json.dumps(pack["config"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    workloads_hash = hashlib.sha256(
        json.dumps(pack["workloads"], sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    value = {
        "concurrency": level,
        "provider": "grok-cli",
        "requested_model": "grok-4.6",
        "resolved_model": "grok-4.6",
        "observed_backend_model": "grok-4.6-build",
        "config_sha256": config_hash,
        "workloads_sha256": workloads_hash,
        "errors": [],
        "rate_limits": 0,
        "trace_integrity": True,
        "latency_ms": [10 + index for index in range(level)],
        "receipts": [
            {
                "session_id": f"session-{level}-{index}",
                "provider": "grok-cli",
                "requested_model": "grok-4.6",
                "resolved_model": "grok-4.6",
                "observed_backend_model": "grok-4.6-build",
            }
            for index in range(level)
        ],
        "traces": [
            {
                "session_id": f"session-{level}-{index}",
                "sha256": f"{index + 1:064x}",
                "integrity_valid": True,
            }
            for index in range(level)
        ],
    }
    value.update(overrides)
    return value


def test_routing_requires_operational_proof_and_deduplicates():
    one = branch("b1", Capability.SOURCE_TRACE, "trace lead")
    duplicate = branch("b2", Capability.SOURCE_TRACE, " trace   lead ")
    assert choose_route([one, duplicate]).mode is ResearchMode.SINGLE
    assert choose_route(
        [one, branch("b3", Capability.SOURCE_TRACE, "trace other lead")]
    ).mode is ResearchMode.BATCH
    with pytest.raises(RouteValidationError, match="same capability"):
        validate_route(
            [one, branch("b4", Capability.SCIENTIFIC_METHOD)], ResearchMode.BATCH
        )
    mixed = [
        replace(one, why_non_substitutable="Find the provenance chain."),
        branch(
            "b4",
            Capability.SCIENTIFIC_METHOD,
            why_non_substitutable="Evaluate methodology independently.",
        ),
    ]
    assert choose_route(mixed).mode is ResearchMode.PANEL


def test_attempt_model_resolution_is_exact_and_fail_closed():
    base = BranchAttempt(
        "a",
        "b",
        "session",
        status="COMPLETED",
        resolved_model="grok-4.6",
        receipt={"observed_backend_model": "grok-4.6-build"},
        finished_at="2026-08-13T00:00:00Z",
        outcome={"staged": False},
        idempotency_key="key",
    )
    assert validate_branch_attempt(base).resolved_model == "grok-4.6"
    with pytest.raises(RouteValidationError, match="model mismatch"):
        validate_branch_attempt(replace(base, resolved_model="grok-4.5"))
    blocked = replace(
        base,
        status="BLOCKED_MODEL_OR_TRACE",
        resolved_model="unexpected-backend",
        outcome={"gap": "model mismatch"},
    )
    assert validate_branch_attempt(blocked).status == "BLOCKED_MODEL_OR_TRACE"

    schema_dir = ROOT / "schemas"
    attempt_schema_path = schema_dir / "branch-attempt.v1.schema.json"
    if attempt_schema_path.is_file():
        attempt_schema = json.loads(attempt_schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(validate_branch_attempt(base).to_dict(), attempt_schema)
    branch_schema_path = schema_dir / "evidence-branch.v1.schema.json"
    if branch_schema_path.is_file():
        branch_schema = json.loads(branch_schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(
            validate_evidence_branch(branch("schema-branch", Capability.DISCOVERY)).to_dict(),
            branch_schema,
            format_checker=jsonschema.FormatChecker(),
        )


def test_specialist_profile_snapshot_binding_is_hash_bound_and_schema_valid():
    snapshot = profile_snapshot("QUALIFIED")
    assert validate_specialist_profile_snapshot(snapshot) == snapshot
    schema_path = ROOT / "schemas" / "specialist-profile-snapshot.v1.schema.json"
    if schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.validate(snapshot, schema)
    drifted = deepcopy(snapshot)
    drifted["qualification"]["qualification_binding"]["tool_contract_version"] = "web-tools.v2"
    with pytest.raises(RouteValidationError, match="content_sha256 mismatch"):
        validate_specialist_profile_snapshot(drifted)
    missing_binding = profile_snapshot("QUALIFIED")
    missing_binding["qualification"]["qualification_binding"] = None
    missing_binding["content_sha256"] = specialist_profile_content_sha256(missing_binding)
    with pytest.raises(RouteValidationError, match="require qualification_binding"):
        validate_specialist_profile_snapshot(missing_binding)
    preferred = profile_snapshot("PREFERRED")
    preferred["qualification"]["head_to_head_refs"] = []
    preferred["content_sha256"] = specialist_profile_content_sha256(preferred)
    with pytest.raises(RouteValidationError, match="head_to_head_refs"):
        validate_specialist_profile_snapshot(preferred)


def test_professional_profile_snapshot_selection_is_sealed_and_immutable(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(mode="PANEL"), "owner", "client", "run")
    specialist_branch = branch("science", Capability.SCIENTIFIC_METHOD)
    catalog.sync_execution_graph(run.run_id, [specialist_branch], [])
    snapshot = profile_snapshot()
    selected = catalog.archive_profile_selection(
        run.run_id,
        specialist_branch.branch_id,
        "attempt:science",
        snapshot,
        "The branch requires an explicit scientific-method checklist.",
        "owner",
        "client",
    )
    profile_ref = selected["profile_ref"]
    attempt = BranchAttempt(
        "attempt:science",
        specialist_branch.branch_id,
        "session:science",
        role="professional",
        topology_mode="PANEL",
        idempotency_key="attempt-key:science",
        profile_ref=profile_ref,
    )
    assert catalog.sync_execution_graph(run.run_id, [specialist_branch], [attempt])[
        "inserted_attempts"
    ] == 1
    # Selection and graph synchronization are both replay-safe.
    assert catalog.archive_profile_selection(
        run.run_id,
        specialist_branch.branch_id,
        "attempt:science",
        snapshot,
        profile_ref["selection_reason"],
        "owner",
        "client",
    )["profile_ref"] == profile_ref
    assert len(catalog.list_profile_selections(run.run_id, "owner", "client")) == 1
    events = [
        json.loads(line)
        for line in catalog.archive(run.run_id).events_path.read_text(encoding="utf-8").splitlines()
    ]
    assert sum(event["event_type"] == "PROFILE_SELECTED" for event in events) == 1
    artifacts = catalog.list_artifacts(run.run_id, "owner", "client")
    assert {
        "application/vnd.research-swarm.specialist-profile+json",
        "application/vnd.research-swarm.profile-selection-receipt+json",
    }.issubset({item["media_type"] for item in artifacts})
    with pytest.raises(RouteValidationError, match="require profile_ref"):
        validate_branch_attempt(replace(attempt, profile_ref=None))
    with pytest.raises(CatalogError, match="identity/model/session"):
        catalog.sync_execution_graph(
            run.run_id,
            [specialist_branch],
            [replace(attempt, profile_ref={**profile_ref, "version": "2.0.0"})],
        )
    catalog.complete_run(run.run_id, {"state": "COMPLETED"})
    assert catalog.verify_run(run.run_id, "owner", "client").valid
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(tmp_path / "catalog.sqlite") + suffix)
        if path.exists():
            path.unlink()
    rebuilt = Catalog.rebuild_from_archives(tmp_path)
    assert len(rebuilt.list_profile_selections(run.run_id, "owner", "client")) == 1


def test_specialist_profile_capability_mismatch_fails_closed(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(mode="PANEL"), "owner", "client", "run")
    scientific = branch("science", Capability.SCIENTIFIC_METHOD)
    catalog.sync_execution_graph(run.run_id, [scientific], [])
    selected = catalog.archive_profile_selection(
        run.run_id,
        scientific.branch_id,
        "attempt:science",
        profile_snapshot(capability="QUANTITATIVE_ANALYSIS"),
        "Try an incompatible method.",
    )
    attempt = BranchAttempt(
        "attempt:science",
        scientific.branch_id,
        "session:science",
        role="professional",
        topology_mode="PANEL",
        idempotency_key="attempt-key:science",
        profile_ref=selected["profile_ref"],
    )
    with pytest.raises(CatalogError, match="capability"):
        catalog.sync_execution_graph(run.run_id, [scientific], [attempt])


def test_cross_client_idempotency_privacy_lease_checkpoint_and_seal(tmp_path):
    catalog = Catalog(tmp_path)
    first = catalog.start_run(request(), "owner", "cursor", "same-key")
    replay = catalog.start_run(request(), "owner", "codex", "same-key")
    assert replay.run_id == first.run_id
    with pytest.raises(IdempotencyConflict):
        catalog.start_run(request(question="different"), "owner", "codex", "same-key")

    private = catalog.start_run(
        request(visibility="private"), "owner", "cursor", "private-key"
    )
    with pytest.raises(AccessDeniedError):
        catalog.get_run(private.run_id, "owner", "codex")
    assert catalog.get_run(private.run_id, "owner", "cursor").run_id == private.run_id
    assert {item.run_id for item in catalog.list_runs("owner", client_id="codex")} == {
        first.run_id
    }

    lease = catalog.acquire_lease(first.run_id, "supervisor", ttl_seconds=60)
    checkpoint = catalog.save_checkpoint(
        first.run_id, {"wave": 1}, fencing_token=lease.fencing_token
    )
    assert checkpoint["checkpoint"] == {"wave": 1}
    with pytest.raises(StaleFencingToken):
        catalog.save_checkpoint(first.run_id, {"wave": 2}, fencing_token=0)
    catalog.add_evidence(first.run_id, "evidence:claim:1", "primary evidence", "https://example.test", {})
    catalog.add_artifact(first.run_id, "doc", b"source bytes", "application/octet-stream")
    catalog.add_artifact(first.run_id, "doc", b"source bytes", "application/octet-stream")
    with pytest.raises((ArchiveError, IdempotencyConflict)):
        catalog.add_artifact(first.run_id, "doc", b"different", "application/octet-stream")
    assert (
        catalog.archive(first.run_id).path / "artifacts" / "doc"
    ).read_bytes() == b"source bytes"
    completed = catalog.complete_run(first.run_id, {"decision": "UNKNOWN"})
    assert completed.state is RunState.COMPLETED
    assert completed.lease_owner is None
    assert completed.lease_expires_at is None
    assert catalog.verify_run(first.run_id).valid
    artifact = catalog.archive(first.run_id).path / "artifacts" / "doc"
    artifact.write_bytes(b"tampered")
    verification = catalog.verify_run(first.run_id)
    assert not verification.valid
    assert any("hash mismatch" in value for value in verification.errors)


def test_controller_checkpoint_rolls_back_graph_when_archive_write_fails(
    tmp_path, monkeypatch
):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "cursor", "atomic-before-write")
    lease = catalog.acquire_lease(run.run_id, "supervisor")
    evidence_branch = branch("principal", Capability.DISCOVERY)
    attempt = BranchAttempt(
        "attempt:principal:1",
        evidence_branch.branch_id,
        "session-stable-before-write",
        idempotency_key="attempt-key:principal:1",
    )
    checkpoint = {
        "run_id": run.run_id,
        "request": request(),
        "state": "RUNNING",
        "branches": [evidence_branch.to_dict()],
        "attempts": [attempt.to_dict()],
    }
    original_atomic_write = catalog_module.atomic_write

    def fail_checkpoint_write(path, content):
        if path.name == "checkpoint.v1.json":
            raise OSError("injected checkpoint replacement failure")
        return original_atomic_write(path, content)

    with monkeypatch.context() as fault:
        fault.setattr(catalog_module, "atomic_write", fail_checkpoint_write)
        with pytest.raises(OSError, match="injected checkpoint"):
            catalog.save_controller_checkpoint(
                run.run_id,
                checkpoint,
                owner_id="owner",
                client_id="cursor",
                fencing_token=lease.fencing_token,
            )

    # The graph SQL happened before the injected fault but was never committed.
    assert catalog.list_branches(run.run_id, "owner", "cursor") == []
    assert catalog.list_attempts(run.run_id, "owner", "cursor") == []
    assert catalog.load_checkpoint(run.run_id, "owner", "cursor") is None

    catalog.save_controller_checkpoint(
        run.run_id,
        checkpoint,
        owner_id="owner",
        client_id="cursor",
        fencing_token=lease.fencing_token,
    )
    persisted = catalog.list_attempts(run.run_id, "owner", "cursor")
    assert len(persisted) == 1
    assert persisted[0].session_id == "session-stable-before-write"


def test_controller_checkpoint_replays_filesystem_ahead_of_sqlite_without_identity_drift(
    tmp_path, monkeypatch
):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "codex", "atomic-after-write")
    lease = catalog.acquire_lease(run.run_id, "supervisor")
    evidence_branch = branch("principal", Capability.DISCOVERY)
    attempt = BranchAttempt(
        "attempt:principal:1",
        evidence_branch.branch_id,
        "session-stable-after-write",
        idempotency_key="attempt-key:principal:1",
    )
    checkpoint = {
        "run_id": run.run_id,
        "request": request(),
        "state": "RUNNING",
        "branches": [evidence_branch.to_dict()],
        "attempts": [attempt.to_dict()],
    }
    original_outbox = catalog._outbox

    def fail_after_archive(connection, event_run_id, event_type, payload):
        if event_type == "CHECKPOINT_SAVED":
            raise RuntimeError("injected failure after checkpoint replacement")
        return original_outbox(connection, event_run_id, event_type, payload)

    with monkeypatch.context() as fault:
        fault.setattr(catalog, "_outbox", fail_after_archive)
        with pytest.raises(RuntimeError, match="after checkpoint"):
            catalog.save_controller_checkpoint(
                run.run_id,
                checkpoint,
                owner_id="owner",
                client_id="codex",
                fencing_token=lease.fencing_token,
            )

    # A hard crash at this boundary may leave the canonical archive one forward
    # transition ahead, but never leaves SQLite ahead of reconstructible bytes.
    assert catalog.list_branches(run.run_id, "owner", "codex") == []
    assert catalog.list_attempts(run.run_id, "owner", "codex") == []
    assert catalog.load_checkpoint(run.run_id, "owner", "codex") == checkpoint

    replay = catalog.save_controller_checkpoint(
        run.run_id,
        catalog.load_checkpoint(run.run_id, "owner", "codex"),
        owner_id="owner",
        client_id="codex",
        fencing_token=lease.fencing_token,
    )
    assert replay["checkpoint_sha256"]
    assert len(catalog.list_branches(run.run_id, "owner", "codex")) == 1
    persisted = catalog.list_attempts(run.run_id, "owner", "codex")
    assert len(persisted) == 1
    assert persisted[0].attempt_id == attempt.attempt_id
    assert persisted[0].session_id == attempt.session_id
    assert catalog.save_controller_checkpoint(
        run.run_id,
        checkpoint,
        owner_id="owner",
        client_id="codex",
        fencing_token=lease.fencing_token,
    )["checkpoint_sha256"] == replay["checkpoint_sha256"]

    checkpoint_path = catalog.archive(run.run_id).path / "runtime" / "checkpoint.v1.json"
    before_stale_write = checkpoint_path.read_bytes()
    assert catalog.release_lease(run.run_id, "supervisor", lease.token)
    replacement_lease = catalog.acquire_lease(run.run_id, "replacement-supervisor")
    assert replacement_lease.fencing_token > lease.fencing_token
    with pytest.raises(StaleFencingToken):
        catalog.save_controller_checkpoint(
            run.run_id,
            {**checkpoint, "warnings": ["stale writer must not persist this"]},
            owner_id="owner",
            client_id="codex",
            fencing_token=lease.fencing_token,
        )
    assert checkpoint_path.read_bytes() == before_stale_write


def test_load_checkpoint_rejects_hash_or_identity_drift(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "codex", "checkpoint-integrity")
    lease = catalog.acquire_lease(run.run_id, "supervisor")
    catalog.save_controller_checkpoint(
        run.run_id,
        {"run_id": run.run_id, "branches": [], "attempts": []},
        owner_id="owner",
        client_id="codex",
        fencing_token=lease.fencing_token,
    )
    checkpoint_path = catalog.archive(run.run_id).path / "runtime" / "checkpoint.v1.json"
    envelope = json.loads(checkpoint_path.read_text(encoding="utf-8"))
    envelope["checkpoint"]["warnings"] = ["tampered after persistence"]
    checkpoint_path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(ArchiveError, match="checkpoint hash mismatch"):
        catalog.load_checkpoint(run.run_id, "owner", "codex")


def test_concurrent_same_key_creates_exactly_one_shared_run(tmp_path):
    catalog = Catalog(tmp_path)
    barrier = threading.Barrier(2)
    results = []
    errors = []

    def start(client_id):
        try:
            barrier.wait()
            results.append(
                catalog.start_run(request(), "owner", client_id, "concurrent-key").run_id
            )
        except Exception as exc:  # captured for an assertion in the parent thread
            errors.append(exc)

    threads = [threading.Thread(target=start, args=(client,)) for client in ("cursor", "codex")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(set(results)) == 1
    assert len(catalog.list_runs("owner", client_id="codex")) == 1


def test_continue_uses_independent_operation_scope(tmp_path):
    catalog = Catalog(tmp_path)
    original = catalog.start_run(request(), "owner", "client", "same-key")
    continued = catalog.continue_run(
        request(question="Follow the remaining gap"),
        "owner",
        "client",
        "same-key",
        original.run_id,
    )
    assert continued.run_id != original.run_id
    assert continued.continuation_of == original.run_id


def test_run_lifecycle_is_forward_only_and_private_denial_does_not_poison_key(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(visibility="private"), "owner", "origin", "run")
    with pytest.raises(AccessDeniedError):
        catalog.request_cancel(run.run_id, "owner", "cancel-key", client_id="foreign")
    # The denied attempt did not reserve/poison this owner-scoped key.
    assert catalog.request_cancel(
        run.run_id, "owner", "cancel-key", client_id="origin"
    ).cancel_requested
    assert catalog.request_cancel(
        run.run_id, "owner", "cancel-key", client_id="origin"
    ).cancel_requested
    running = catalog.update_run(
        run.run_id, RunState.RUNNING, owner_id="owner", client_id="origin"
    )
    assert running.state is RunState.RUNNING
    with pytest.raises(CatalogError, match="invalid run lifecycle"):
        catalog.update_run(
            run.run_id, RunState.QUEUED, owner_id="owner", client_id="origin"
        )


def test_execution_graph_sync_is_forward_only_and_terminal_immutable(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "client", "run")
    initial_branch = branch("b1", Capability.DISCOVERY)
    initial_attempt = BranchAttempt(
        "a1", "b1", "session", idempotency_key="attempt-key"
    )
    first = catalog.sync_execution_graph(run.run_id, [initial_branch], [initial_attempt])
    assert first == {
        "inserted_branches": 1,
        "updated_branches": 0,
        "inserted_attempts": 1,
        "updated_attempts": 0,
    }
    assert catalog.sync_execution_graph(run.run_id, [initial_branch], [initial_attempt]) == {
        "inserted_branches": 0,
        "updated_branches": 0,
        "inserted_attempts": 0,
        "updated_attempts": 0,
    }
    running_branch = replace(initial_branch, status=BranchStatus.LEASED)
    running_attempt = replace(initial_attempt, status="RUNNING", started_at="2026-08-13T00:00:00Z")
    catalog.sync_execution_graph(run.run_id, [running_branch], [running_attempt])
    with pytest.raises(CatalogError, match="identity/lineage"):
        catalog.sync_execution_graph(
            run.run_id,
            [replace(running_branch, parent_branch_id="rewritten")],
            [running_attempt],
        )
    with pytest.raises(CatalogError, match="identity/model/session"):
        catalog.sync_execution_graph(
            run.run_id,
            [running_branch],
            [replace(running_attempt, session_id="rewritten")],
        )
    terminal_branch = replace(
        running_branch,
        status=BranchStatus.BLOCKED,
        stop_reason="The primary document is inaccessible.",
        next_possible_step="Request owner-provided access.",
    )
    terminal_attempt = replace(
        running_attempt,
        status="FAILED",
        resolved_model="grok-4.6",
        finished_at="2026-08-13T00:01:00Z",
        outcome={"gap": "403"},
    )
    catalog.sync_execution_graph(run.run_id, [terminal_branch], [terminal_attempt])
    with pytest.raises(CatalogError, match="terminal branch"):
        catalog.sync_execution_graph(run.run_id, [running_branch], [terminal_attempt])


def test_completed_retrieval_may_gain_merge_outcome_or_isolation_note(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "client", "run")
    initial_branch = branch("b1", Capability.DISCOVERY)
    planned = BranchAttempt("a1", "b1", "session", idempotency_key="attempt-key")
    catalog.sync_execution_graph(run.run_id, [initial_branch], [planned])
    running_branch = replace(initial_branch, status=BranchStatus.LEASED)
    running_attempt = replace(planned, status="RUNNING", started_at="2026-08-13T00:00:00Z")
    catalog.sync_execution_graph(run.run_id, [running_branch], [running_attempt])
    running_branch = replace(running_branch, status=BranchStatus.RUNNING)
    catalog.sync_execution_graph(run.run_id, [running_branch], [running_attempt])
    staged = replace(
        running_attempt,
        status="COMPLETED",
        resolved_model="grok-4.6",
        receipt={"observed_backend_model": "grok-4.6-build"},
        finished_at="2026-08-13T00:01:00Z",
        tool_receipts=({"call_id": "c1", "tool_name": "WebSearch"},),
        outcome={
            "staged": True,
            "summary": "retrieved",
            "stop_reason": "no further retrieval",
        },
    )
    catalog.sync_execution_graph(run.run_id, [running_branch], [staged])

    merged = replace(
        staged,
        outcome={
            "staged": False,
            "summary": "retrieved",
            "stop_reason": "no further retrieval",
            "branch_status": "STOPPED",
        },
    )
    stopped = replace(
        running_branch,
        status=BranchStatus.STOPPED,
        stop_reason="No further retrieval.",
        next_possible_step=None,
    )
    assert catalog.sync_execution_graph(run.run_id, [stopped], [merged])["updated_attempts"] == 1

    isolated_run = catalog.start_run(request(), "owner", "client", "isolation")
    isolated_branch = branch("b2", Capability.DISCOVERY)
    isolated_planned = BranchAttempt("a2", "b2", "session-2", idempotency_key="attempt-key-2")
    catalog.sync_execution_graph(isolated_run.run_id, [isolated_branch], [isolated_planned])
    isolated_leased = replace(isolated_branch, status=BranchStatus.LEASED)
    isolated_running_attempt = replace(
        isolated_planned, status="RUNNING", started_at="2026-08-13T00:00:00Z"
    )
    catalog.sync_execution_graph(
        isolated_run.run_id, [isolated_leased], [isolated_running_attempt]
    )
    isolated_running = replace(isolated_leased, status=BranchStatus.RUNNING)
    catalog.sync_execution_graph(
        isolated_run.run_id, [isolated_running], [isolated_running_attempt]
    )
    isolated_staged = replace(
        isolated_running_attempt,
        status="COMPLETED",
        resolved_model="grok-4.6",
        receipt={"observed_backend_model": "grok-4.6-build"},
        finished_at="2026-08-13T00:01:00Z",
        outcome={
            "staged": True,
            "summary": "retrieved",
            "stop_reason": "no further retrieval",
        },
    )
    catalog.sync_execution_graph(
        isolated_run.run_id, [isolated_running], [isolated_staged]
    )
    isolated_blocked = replace(
        isolated_running,
        status=BranchStatus.BLOCKED,
        stop_reason="Member output could not be merged.",
    )
    isolated_annotated = replace(
        isolated_staged,
        outcome={
            "staged": False,
            "summary": "retrieved",
            "stop_reason": "no further retrieval",
            "branch_status": "BLOCKED",
            "merge_error": {
                "code": "CLAIM_PARENT_MISSING",
                "message": "CLAIM_PARENT_MISSING: claim:ghost",
            },
        },
    )
    assert catalog.sync_execution_graph(
        isolated_run.run_id, [isolated_blocked], [isolated_annotated]
    )["updated_attempts"] == 1

    with pytest.raises(CatalogError, match="identity/model/session"):
        catalog.sync_execution_graph(
            isolated_run.run_id,
            [isolated_blocked],
            [replace(isolated_annotated, session_id="rewritten")],
        )
    rewritten_receipts = replace(
        merged,
        tool_receipts=({"call_id": "other", "tool_name": "WebSearch"},),
    )
    with pytest.raises(CatalogError, match="terminal attempt"):
        catalog.sync_execution_graph(run.run_id, [stopped], [rewritten_receipts])


def test_capacity_benchmark_green_prefix_and_profile_hash(tmp_path):
    catalog = Catalog(tmp_path)
    assert catalog.capacity_profile()["chosen_max_concurrency"] == 1
    pack = capacity_pack()
    calls = []

    def runner(level, received_pack):
        calls.append(level)
        result = capacity_result(level, received_pack)
        if level == 4:
            result["errors"] = ["provider failed under load"]
        return result

    profile = catalog.benchmark_capacity(pack, runner)
    assert calls == [1, 2, 4]
    assert [item["status"] for item in profile["levels"]] == [
        "PASS",
        "PASS",
        "FAIL",
        "NOT_RUN",
    ]
    assert profile["chosen_max_concurrency"] == 2
    assert profile["profile_sha256"]
    assert catalog.capacity_profile()["chosen_max_concurrency"] == 2
    evidence_path = tmp_path / profile["levels"][0]["evidence"]["path"]
    retained_evidence = evidence_path.read_bytes()
    evidence_path.write_bytes(b"tampered")
    with pytest.raises(CatalogError, match="evidence drift"):
        catalog.capacity_profile()
    evidence_path.write_bytes(retained_evidence)
    path = tmp_path / "capacity-profile.v1.json"
    value = json.loads(path.read_text())
    value["chosen_max_concurrency"] = 8
    path.write_text(json.dumps(value))
    with pytest.raises(CatalogError, match="hash mismatch"):
        catalog.capacity_profile()


@pytest.mark.parametrize("failure", ["error", "trace_loss"])
def test_capacity_benchmark_failure_at_two_stops_higher_levels(tmp_path, failure):
    catalog = Catalog(tmp_path)
    pack = capacity_pack()
    calls = []

    def runner(level, received_pack):
        calls.append(level)
        result = capacity_result(level, received_pack)
        if level == 2 and failure == "error":
            result["rate_limits"] = 1
        if level == 2 and failure == "trace_loss":
            result["traces"] = result["traces"][:-1]
            result["trace_integrity"] = False
        return result

    profile = catalog.benchmark_capacity(pack, runner)
    assert calls == [1, 2]
    assert profile["chosen_max_concurrency"] == 1
    assert [item["status"] for item in profile["levels"]] == [
        "PASS",
        "FAIL",
        "NOT_RUN",
        "NOT_RUN",
    ]
    if failure == "trace_loss":
        assert profile["levels"][1]["trace_integrity"] is False


@pytest.mark.parametrize(
    ("drift_field", "drift_value"),
    [
        ("resolved_model", "grok-4.5"),
        ("config_sha256", "f" * 64),
    ],
)
def test_capacity_benchmark_model_or_config_drift_never_calibrates(
    tmp_path, drift_field, drift_value
):
    catalog = Catalog(tmp_path)
    pack = capacity_pack()
    calls = []

    def runner(level, received_pack):
        calls.append(level)
        return capacity_result(level, received_pack, **{drift_field: drift_value})

    profile = catalog.benchmark_capacity(pack, runner)
    assert calls == [1]
    assert profile["status"] == "uncalibrated"
    assert profile["chosen_max_concurrency"] == 1
    assert profile["levels"][0]["status"] == "FAIL"
    assert catalog.capacity_profile()["chosen_max_concurrency"] == 1


def test_capacity_benchmark_cannot_claim_nonconsecutive_green_level(tmp_path):
    catalog = Catalog(tmp_path)
    pack = capacity_pack()
    calls = []

    def runner(level, received_pack):
        calls.append(level)
        result = capacity_result(level, received_pack)
        if level == 2:
            result["errors"] = ["stop"]
        return result

    profile = catalog.benchmark_capacity(pack, runner)
    assert calls == [1, 2]
    tampered = dict(profile)
    tampered.pop("profile_sha256")
    tampered["levels"] = [dict(value) for value in tampered["levels"]]
    tampered["levels"][2] = {
        **tampered["levels"][2],
        "status": "PASS",
        "errors": 0,
        "trace_integrity": True,
        "latency_ms": {"samples": 4, "min": 1, "p50": 1, "p95": 1, "max": 1},
    }
    with pytest.raises(CatalogError, match="first failure"):
        catalog.save_capacity_profile(tampered)


def test_external_index_has_no_copy_and_detects_drift(tmp_path):
    external_root = tmp_path / "legacy"
    external_root.mkdir()
    (external_root / "run.json").write_text('{"ok":true}', encoding="utf-8")
    store = tmp_path / "store"
    catalog = Catalog(store)
    record = catalog.index_external_archive(
        external_root,
        "owner",
        "client",
        "external-key",
        {"run.json": "internal"},
        [external_root],
    )
    assert record.external_path == str(external_root.resolve())
    assert not (store / "runs" / record.run_id).exists()
    assert catalog.verify_external_archive(record.run_id, "owner", "client").valid
    (external_root / "run.json").write_text('{"ok":false}', encoding="utf-8")
    with pytest.raises(ArchiveError, match="stale"):
        catalog.read_artifact(record.run_id, "external_000001", "owner", "client")
    assert not catalog.verify_external_archive(record.run_id, "owner", "client").valid
    assert catalog.get_run(record.run_id, "owner", "client").state is RunState.STALE_EXTERNAL_ARCHIVE


def test_external_unrelated_file_drift_blocks_all_reads(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    (external / "one.txt").write_text("one")
    (external / "two.txt").write_text("two")
    catalog = Catalog(tmp_path / "store")
    record = catalog.index_external_archive(
        external,
        "owner",
        "client",
        "key",
        {"one.txt": "internal", "two.txt": "internal"},
        [external],
    )
    (external / "two.txt").write_text("changed")
    with pytest.raises(ArchiveError, match="stale"):
        catalog.read_artifact(record.run_id, "external_000001", "owner", "client")


def test_archive_rejects_escape(tmp_path):
    store = tmp_path / "store"
    catalog = Catalog(store)
    run = catalog.start_run(request(), "owner", "client", "key")
    with pytest.raises(ArchiveError, match="unsafe archive path"):
        catalog.archive(run.run_id).write_atomic("../escape", b"bad")


def test_large_event_journal_keeps_a_valid_hash_chain(tmp_path):
    catalog = Catalog(tmp_path)
    run = catalog.start_run(request(), "owner", "client", "key")
    archive = catalog.archive(run.run_id)
    for number in range(1000):
        archive.append_event("ITEM_SCANNED", {"number": number})
    assert archive.verify_event_chain() == ()
    last = json.loads(archive._last_nonempty_line(archive.events_path))
    # RUN_CREATED plus one thousand scan events.
    assert last["sequence"] == 1001


def test_archive_rejects_symlink(tmp_path):
    store = tmp_path / "store"
    catalog = Catalog(store)
    run = catalog.start_run(request(), "owner", "client", "key")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    link = catalog.archive(run.run_id).path / "sources" / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation is not available")
    with pytest.raises(ArchiveError, match="symlink/reparse"):
        catalog.archive(run.run_id).seal()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction coverage")
def test_archive_rejects_windows_junction_without_symlink_privilege(tmp_path):
    catalog = Catalog(tmp_path / "store")
    run = catalog.start_run(request(), "owner", "client", "junction-key")
    archive = catalog.archive(run.run_id)
    target = tmp_path / "outside-junction-target"
    target.mkdir()
    sentinel = target / "must-survive.txt"
    sentinel.write_text("preserve target", encoding="utf-8")
    junction = archive.path / "sources" / "junction"
    junction.parent.mkdir(parents=True, exist_ok=True)
    created = subprocess.run(
        ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
        text=True,
        capture_output=True,
        check=False,
    )
    if created.returncode != 0:
        pytest.skip("junction creation is unavailable")
    try:
        assert not junction.is_symlink()
        assert archive._is_link_or_reparse(junction)
        with pytest.raises(ArchiveError, match="symlink/reparse"):
            archive.seal()
    finally:
        # os.rmdir removes the junction itself and never traverses/deletes its
        # target.  Keep both paths exact and under pytest's temporary root.
        if junction.exists():
            os.rmdir(junction)
    assert sentinel.read_text(encoding="utf-8") == "preserve target"


def test_rebuild_catalog_from_sealed_archives(tmp_path):
    store = tmp_path / "store"
    catalog = Catalog(store)
    run = catalog.start_run(request(), "owner", "client", "key")
    catalog.add_evidence(run.run_id, "ev", "recoverable evidence", None, {"kind": "primary"})
    catalog.add_artifact(run.run_id, "artifact", b"recoverable", "text/plain")
    catalog.complete_run(run.run_id, {"decision": "UNKNOWN"})
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(store / "catalog.sqlite") + suffix)
        if path.exists():
            path.unlink()
    rebuilt = Catalog.rebuild_from_archives(store)
    assert rebuilt.get_run(run.run_id, "owner", "client").state is RunState.COMPLETED
    assert rebuilt.search_evidence("recoverable", "owner", run.run_id, client_id="client")
    assert rebuilt.list_artifacts(run.run_id, "owner", "client")


def test_visibility_access_ledger_is_mutable_outside_seal_and_rebuildable(tmp_path):
    store = tmp_path / "store"
    catalog = Catalog(store)
    run = catalog.start_run(request(), "owner", "origin", "key")
    catalog.add_evidence(run.run_id, "ev", "sealed evidence", None, {})
    catalog.complete_run(run.run_id, {"state": "COMPLETED"})
    before = catalog.verify_run(run.run_id).seal_sha256
    changed = catalog.set_visibility(
        run.run_id, "owner", "origin", "private", "visibility-key"
    )
    assert changed.visibility.value == "private"
    assert catalog.verify_run(run.run_id).seal_sha256 == before
    assert catalog.verify_access_ledger().valid
    with pytest.raises(AccessDeniedError):
        catalog.get_run(run.run_id, "owner", "foreign")
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(store / "catalog.sqlite") + suffix)
        if path.exists():
            path.unlink()
    rebuilt = Catalog.rebuild_from_archives(store)
    with pytest.raises(AccessDeniedError):
        rebuilt.get_run(run.run_id, "owner", "foreign")
    assert rebuilt.get_run(run.run_id, "owner", "origin").visibility.value == "private"
