from __future__ import annotations

import hashlib
import io
import json
import tarfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import research_swarm.catalog as catalog_module
from research_swarm.catalog import Catalog
from research_swarm.provider import (
    EXPECTED_BACKEND_MODEL,
    ProviderError,
    ProviderReceipt,
    REQUESTED_MODEL,
    ResourceEnvelope,
    ScriptedProvider,
    TOOL_CONTRACT_WEB,
    load_durable_completed_attempt,
    physical_attempt_slug,
)
from research_swarm.service import ResearchService
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_checkpoint_recovery import _empty_output, _InjectedProcessDeath


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_durable_attempt(
    run_root: Path,
    *,
    run_id: str,
    attempt_id: str,
    session_id: str,
    output: dict[str, Any] | None = None,
    cli_stop_reasons: tuple[str, ...] = ("end_turn",),
    terminal_state: str = "completed",
    exit_code: int = 0,
    provider: str = "scripted",
    total_tokens: int | None = 154724,
    prompt_sha256: str | None = None,
    include_grok_cli_files: bool = False,
    trace_bytes: bytes | None = None,
    tool_names: tuple[str, ...] = (),
) -> Path:
    payload = output if output is not None else _empty_output()
    directory = run_root / "provider" / physical_attempt_slug(attempt_id)
    directory.mkdir(parents=True, exist_ok=True)
    stdout_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    prompt_bytes = b"durable-prompt"
    schema_bytes = b"{}"
    command_bytes = b"[]"
    stderr_bytes = b""
    terminal = {
        "state": terminal_state,
        "exit_code": exit_code,
        "finished_at": "2026-09-11T00:00:00.000000Z",
        "stdout_sha256": _sha256(stdout_bytes),
        "stderr_sha256": _sha256(stderr_bytes),
    }
    terminal_bytes = _canonical_bytes(terminal)
    binding = {
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
        "resume": False,
        "tool_contract": TOOL_CONTRACT_WEB,
        "frozen_corpus_sha256": None,
        "frozen_corpus_payload_sha256": None,
    }
    (directory / "stdout.json").write_bytes(stdout_bytes)
    (directory / "stderr.txt").write_bytes(stderr_bytes)
    (directory / "prompt.md").write_bytes(prompt_bytes)
    (directory / "schema.json").write_bytes(schema_bytes)
    (directory / "command.json").write_bytes(command_bytes)
    (directory / "terminal.json").write_bytes(terminal_bytes)
    (directory / "session-binding.json").write_bytes(_canonical_bytes(binding))
    receipt = ProviderReceipt(
        provider=provider,
        requested_model=REQUESTED_MODEL,
        expected_backend_model=EXPECTED_BACKEND_MODEL,
        resolved_model=REQUESTED_MODEL,
        observed_backend_model=EXPECTED_BACKEND_MODEL,
        session_id=session_id,
        attempt_id=attempt_id,
        started_at="2026-09-11T00:00:00.000000Z",
        finished_at="2026-09-11T00:01:00.000000Z",
        exit_code=exit_code,
        prompt_sha256=prompt_sha256 or _sha256(prompt_bytes),
        prompt_bytes=len(prompt_bytes),
        schema_sha256=_sha256(schema_bytes),
        command_sha256=_sha256(command_bytes),
        tool_names=tool_names,
        tool_receipts=(),
        trace_sha256=_sha256(trace_bytes or b""),
        preflight_sha256=_sha256(b"scripted-preflight"),
        tool_contract=TOOL_CONTRACT_WEB,
        duration_ms=1000,
        total_tokens=total_tokens,
        usage_missing_reason=None if total_tokens is not None else "unobserved",
        stdout_sha256=_sha256(stdout_bytes),
        stderr_sha256=_sha256(stderr_bytes),
        terminal_sha256=_sha256(terminal_bytes),
        physical_attempt_slug=physical_attempt_slug(attempt_id),
        cli_stop_reasons=cli_stop_reasons,
        termination_reason="completed" if terminal_state == "completed" else terminal_state,
    )
    if include_grok_cli_files:
        preflight_bytes = b"{}"
        grok_trace_bytes = b"trace"
        authorization = {
            "run_id": run_id,
            "attempt_id": attempt_id,
            "session_id": session_id,
            "requested_model": REQUESTED_MODEL,
            "tool_contract": TOOL_CONTRACT_WEB,
            "authorization_state": None,
        }
        (directory / "preflight.json").write_bytes(preflight_bytes)
        (directory / "trace.tar.gz").write_bytes(grok_trace_bytes)
        (directory / "authorization.json").write_bytes(_canonical_bytes(authorization))
        receipt = replace(
            receipt,
            provider="grok-cli",
            preflight_sha256=_sha256(preflight_bytes),
            trace_sha256=_sha256(grok_trace_bytes),
        )
    if trace_bytes is not None:
        (directory / "trace.tar.gz").write_bytes(trace_bytes)
        receipt = replace(receipt, trace_sha256=_sha256(trace_bytes))
    (directory / "receipt.json").write_bytes(_canonical_bytes(receipt.to_dict()))
    return directory


QUOTE = "The retained document states the finding."
SOURCE_URL = "https://example.test/policy"


def _material_output() -> dict[str, Any]:
    payload = _empty_output()
    payload["sources"] = [
        {
            "source_id": "official",
            "parent_source_id": None,
            "kind": "material",
            "url": SOURCE_URL,
            "title": "Policy",
            "publisher": "Example",
            "authority": "primary_publisher",
            "scope": "about_the_world",
            "observed_at": "2026-08-13",
            "access_state": "retrieved",
            "exact_gap": None,
        }
    ]
    payload["claims"] = [
        {
            "claim_id": "finding",
            "parent_claim_id": None,
            "text": QUOTE,
            "claim_type": "material",
            "source_id": "official",
            "relation": "supports",
            "quote": QUOTE,
            "locator": None,
            "temporal_state": "current_snapshot",
            "exact_gap": None,
            "actionable_gap": False,
            "source_says": True,
            "evidence_supports": True,
            "semantic_rationale": "The retained text exactly states the claim.",
            "limitation_scope": None,
        }
    ]
    return payload


def _webfetch_trace_tar(
    *, session_id: str, payload: str = QUOTE, include_metadata: bool = False
) -> bytes:
    document = {
        "session_id": session_id,
        "requested_model": "grok-4.6",
        "resolved_model": "grok-4.6-build",
        "tool_name": "WebFetch",
        "call_id": "fetch-1",
        "arguments": {"url": SOURCE_URL},
        "result": {"content": payload, "final_url": SOURCE_URL},
    }
    encoded = json.dumps(document).encode("utf-8")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("trace/events.json")
        info.size = len(encoded)
        archive.addfile(info, io.BytesIO(encoded))
        if include_metadata:
            metadata = json.dumps({"session_id": session_id}).encode("utf-8")
            info = tarfile.TarInfo("trace/session_metadata.json")
            info.size = len(metadata)
            archive.addfile(info, io.BytesIO(metadata))
    return buffer.getvalue()


def _planned_identity(catalog: Catalog, run_id: str) -> tuple[str, str]:
    events = [
        json.loads(line)
        for line in catalog.archive(run_id).events_path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]
    planned = next(
        event for event in events if event["event_type"] == "attempt_planned"
    )
    return planned["payload"]["attempt_id"], planned["payload"]["session_id"]


def _crash_before_completed_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: ScriptedProvider
) -> tuple[Catalog, str]:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="cursor",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    run_id = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="durable-receipt-crash",
        roster=minimal_qualified_roster(),
    )["run_id"]
    original_atomic_write = catalog_module.atomic_write
    injected = False

    def die_before_staged_checkpoint(path: Path, content: bytes) -> None:
        nonlocal injected
        if not injected and path.name == "checkpoint.v1.json":
            checkpoint = json.loads(content).get("checkpoint", {})
            attempts = checkpoint.get("attempts", [])
            if attempts and attempts[0].get("status") == "COMPLETED" and checkpoint.get(
                "staged_results"
            ):
                injected = True
                raise _InjectedProcessDeath("receipt on disk, checkpoint still RUNNING")
        original_atomic_write(path, content)

    with monkeypatch.context() as fault:
        fault.setattr(catalog_module, "atomic_write", die_before_staged_checkpoint)
        with pytest.raises(_InjectedProcessDeath):
            service.supervise(run_id)
    assert injected is True
    return catalog, run_id


def _expire_lease(catalog: Catalog, run_id: str) -> None:
    with catalog._transaction() as connection:
        connection.execute(
            "UPDATE runs SET lease_expires_at='2000-01-01T00:00:00Z' WHERE run_id=?",
            (run_id,),
        )


class _ForbidReconcile:
    def __init__(self, inner: ScriptedProvider) -> None:
        self.inner = inner

    @property
    def invocations(self) -> list[Any]:
        return self.inner.invocations

    def invoke(self, invocation: Any) -> Any:
        raise AssertionError("provider.invoke must not run after durable disk adoption")

    def reconcile(self, session_id: str, *, trace_dir: Path | None = None) -> Any:
        raise AssertionError(
            "provider.reconcile must not run when stdout/terminal/receipt proofs pass"
        )


def test_service_adopts_durable_disk_receipt_after_crash_before_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    catalog, run_id = _crash_before_completed_checkpoint(tmp_path, monkeypatch, inner)
    assert len(inner.invocations) == 1
    checkpoint = catalog.load_checkpoint(run_id, "owner", "cursor")
    assert checkpoint is not None
    assert checkpoint["attempts"][0]["status"] == "RUNNING"
    assert not checkpoint["staged_results"]

    attempt_id, session_id = _planned_identity(catalog, run_id)
    _write_durable_attempt(
        catalog.archive(run_id).path,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    _expire_lease(catalog, run_id)
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: _ForbidReconcile(inner),
    )
    recovered.supervise(run_id)

    terminal = recovered.get_research(run_id)
    assert terminal["state"] == "COMPLETED", terminal.get("result")
    assert len(inner.invocations) == 1
    sealed = catalog.load_checkpoint(run_id, "owner", "codex")
    assert sealed is not None
    assert sealed["attempts"][0]["status"] == "COMPLETED"
    assert sealed["attempts"][0]["attempt_id"] == attempt_id
    # Merge pops staged_results before the terminal checkpoint, same as a
    # live retrieve. The durable output must still be accounted once.
    matching = [
        row
        for row in sealed["provider_receipts"]
        if row.get("attempt_id") == attempt_id
    ]
    assert len(matching) == 1
    assert matching[0]["total_tokens"] == 154724
    assert matching[0]["cli_stop_reasons"] == ["end_turn"]
    outcome = sealed["attempts"][0].get("outcome") or {}
    assert outcome.get("summary") == _empty_output()["summary"]


def test_service_durable_adoption_replay_does_not_duplicate_usage_or_invoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inner = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    catalog, run_id = _crash_before_completed_checkpoint(tmp_path, monkeypatch, inner)
    attempt_id, session_id = _planned_identity(catalog, run_id)
    _write_durable_attempt(
        catalog.archive(run_id).path,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    _expire_lease(catalog, run_id)
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: _ForbidReconcile(inner),
    )
    recovered.supervise(run_id)
    first = catalog.load_checkpoint(run_id, "owner", "codex")
    assert first is not None
    observed = (first.get("telemetry") or {}).get("budget_observed_tokens")
    _expire_lease(catalog, run_id)
    recovered.supervise(run_id)
    second = catalog.load_checkpoint(run_id, "owner", "codex")
    assert second is not None
    assert second["attempts"][0]["status"] == "COMPLETED"
    assert len(inner.invocations) == 1
    matching = [
        row
        for row in second["provider_receipts"]
        if row.get("attempt_id") == attempt_id
    ]
    assert len(matching) == 1
    assert (second.get("telemetry") or {}).get("budget_observed_tokens") == observed


@pytest.mark.parametrize(
    "mutator",
    ["no_end_turn", "tampered_stdout", "session_mismatch"],
)
def test_service_blocks_when_durable_proofs_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutator: str,
) -> None:
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    catalog, run_id = _crash_before_completed_checkpoint(tmp_path, monkeypatch, provider)
    attempt_id, session_id = _planned_identity(catalog, run_id)
    kwargs: dict[str, Any] = {
        "run_id": run_id,
        "attempt_id": attempt_id,
        "session_id": session_id,
    }
    if mutator == "no_end_turn":
        kwargs["cli_stop_reasons"] = ("cancelled",)
    elif mutator == "session_mismatch":
        kwargs["session_id"] = "00000000-0000-4000-8000-000000000000"
    directory = _write_durable_attempt(catalog.archive(run_id).path, **kwargs)
    if mutator == "tampered_stdout":
        (directory / "stdout.json").write_bytes(b'{"tampered":true}')
    _expire_lease(catalog, run_id)
    recovered = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: provider,
    )
    recovered.supervise(run_id)
    terminal = recovered.get_research(run_id)
    assert terminal["state"] == "BLOCKED", terminal.get("result")
    assert terminal["result"]["error"]["code"] == "AMBIGUOUS_PROVIDER_ATTEMPT"
    assert len(provider.invocations) == 1
    attempts = catalog.list_attempts(run_id, "owner", "codex")
    assert str(attempts[0].status) == "AMBIGUOUS"


def test_load_rejects_paths_outside_archive_and_cross_attempt(tmp_path: Path) -> None:
    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "11111111-1111-4111-8111-111111111111"
    archive = tmp_path / "runs" / run_id
    outside = tmp_path / "outside-stdout.json"
    outside.write_bytes(b'{"summary":"leaked"}')
    directory = _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    receipt_path = directory / "receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["provider_artifact_paths"] = {"stdout": str(outside)}
    receipt_path.write_bytes(_canonical_bytes(receipt))
    (directory / "stdout.json").unlink()
    loaded = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert loaded is None

    other_id = "attempt:branch:roster:m2:1"
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=other_id,
        session_id=session_id,
    )
    cross = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert cross is None


def test_load_rejects_zeroed_hashes_and_partial_grok_cli(tmp_path: Path) -> None:
    run_id = "rs_fixture"
    attempt_id = "attempt:branch:proposal:fitts-oa-body:1"
    session_id = "22222222-2222-4222-8222-222222222222"
    archive = tmp_path / "runs" / run_id
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
        prompt_sha256="0" * 64,
    )
    assert (
        load_durable_completed_attempt(
            archive_root=archive,
            run_id=run_id,
            attempt_id=attempt_id,
            session_id=session_id,
        )
        is None
    )

    grok_id = "attempt:branch:proposal:fitts-oa-body:cli"
    directory = _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=grok_id,
        session_id=session_id,
        provider="grok-cli",
        include_grok_cli_files=False,
    )
    assert (directory / "trace.tar.gz").exists() is False
    assert (
        load_durable_completed_attempt(
            archive_root=archive,
            run_id=run_id,
            attempt_id=grok_id,
            session_id=session_id,
        )
        is None
    )


def test_load_rejects_grok_cli_placeholder_preflight(tmp_path: Path) -> None:
    """A grok-cli tree with extra files is still incomplete if preflight is fake.

    The offline canary against the real fitts-oa-body:1 copy is the positive
    grok-cli case; this fixture must not mint a sealed preflight document.
    """

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:proposal:fitts-oa-body:1"
    session_id = "33333333-3333-4333-8333-333333333333"
    archive = tmp_path / "runs" / run_id
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
        provider="grok-cli",
        include_grok_cli_files=True,
    )
    loaded = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert loaded is None


def test_load_raises_nothing_when_provider_would_fail(tmp_path: Path) -> None:
    class _Boom:
        def invoke(self, invocation: Any) -> Any:
            raise ProviderError("PROVIDER_FORBIDDEN", "stub")

        def reconcile(self, session_id: str, *, trace_dir: Path | None = None) -> Any:
            raise ProviderError("PROVIDER_FORBIDDEN", "stub")

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "44444444-4444-4444-8444-444444444444"
    archive = tmp_path / "runs" / run_id
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    loaded = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert loaded is not None
    boom = _Boom()
    with pytest.raises(ProviderError):
        boom.reconcile(session_id)


def test_load_parses_the_same_stdout_bytes_it_hashed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hash and parse must use one read. A second read returning other valid
    WorkerOutput must not become the adopted summary (PR142 same-bytes)."""

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "55555555-5555-4555-8555-555555555555"
    archive = tmp_path / "runs" / run_id
    directory = _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    stdout_path = directory / "stdout.json"
    hashed = stdout_path.read_bytes()
    swapped = json.dumps(
        {**_empty_output(), "summary": "bytes from a later read"},
        ensure_ascii=False,
    ).encode("utf-8")
    reads = {"n": 0}
    original_bytes = Path.read_bytes
    original_text = Path.read_text

    def once_bytes(self: Path) -> bytes:
        if self.name == "stdout.json":
            reads["n"] += 1
            if reads["n"] > 1:
                return swapped
            return hashed
        return original_bytes(self)

    def forbid_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name == "stdout.json":
            raise AssertionError("stdout.json parsed from a second read_text")
        return original_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", once_bytes)
    monkeypatch.setattr(Path, "read_text", forbid_text)
    loaded = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert loaded is not None
    assert loaded.output.summary == _empty_output()["summary"]
    assert reads["n"] == 1


def test_load_rejects_receipt_terminal_stdout_hash_mismatch(tmp_path: Path) -> None:
    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "66666666-6666-4666-8666-666666666666"
    archive = tmp_path / "runs" / run_id
    directory = _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    terminal = json.loads((directory / "terminal.json").read_text(encoding="utf-8"))
    terminal["stdout_sha256"] = "a" * 64
    terminal_bytes = _canonical_bytes(terminal)
    (directory / "terminal.json").write_bytes(terminal_bytes)
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))
    receipt["terminal_sha256"] = _sha256(terminal_bytes)
    (directory / "receipt.json").write_bytes(_canonical_bytes(receipt))
    assert (
        load_durable_completed_attempt(
            archive_root=archive,
            run_id=run_id,
            attempt_id=attempt_id,
            session_id=session_id,
        )
        is None
    )


def test_load_rejects_retrieved_sources_without_trace_packets(tmp_path: Path) -> None:
    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "77777777-7777-4777-8777-777777777777"
    archive = tmp_path / "runs" / run_id
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
        output=_material_output(),
        tool_names=("WebFetch",),
    )
    assert (
        load_durable_completed_attempt(
            archive_root=archive,
            run_id=run_id,
            attempt_id=attempt_id,
            session_id=session_id,
        )
        is None
    )


@pytest.mark.parametrize("entrypoint", ["adopt_and_merge", "execute"])
def test_load_reconstructs_trace_artifacts_and_merge_keeps_eligible_packets(
    tmp_path: Path, entrypoint: str,
) -> None:
    from research_swarm.contracts.eligibility import packet_supports_adopt
    from research_swarm.controller import (
        ControllerResult,
        DynamicAttempt,
        DynamicBranch,
        ResearchController,
        _request_mapping,
    )
    from research_swarm.retention import RetentionStore
    from tests.test_dynamic_controller import request

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "88888888-8888-4888-8888-888888888888"
    archive = tmp_path / "runs" / run_id
    trace = _webfetch_trace_tar(session_id=session_id)
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
        output=_material_output(),
        tool_names=("WebFetch",),
        trace_bytes=trace,
    )
    loaded = load_durable_completed_attempt(
        archive_root=archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    assert loaded is not None
    assert [item.source_id for item in loaded.artifacts] == ["official"]
    assert QUOTE.encode("utf-8") in loaded.artifacts[0].raw_bytes

    branch = DynamicBranch(
        branch_id="branch:roster:m1",
        parent_branch_id=None,
        capability="SOURCE_TRACE",
        objective="o",
        status="RUNNING",
    )
    attempt = DynamicAttempt(
        attempt_id=attempt_id,
        branch_id=branch.branch_id,
        session_id=session_id,
        status="RUNNING",
    )
    result = ControllerResult(
        run_id=run_id,
        request=request(mode="AUTO"),
        selection_mode="CLIENT_SELECTED",
        branches=[branch],
        attempts=[attempt],
    )
    provider = ScriptedProvider([])
    controller = ResearchController(
        provider,
        retention=RetentionStore(archive),
        checkpoint_sink=lambda _cp: None,
    )
    if entrypoint == "execute":
        result.request = _request_mapping(result.request)
        result = controller.execute(result.request, run_id, checkpoint=result.to_dict())
        assert result.state == "COMPLETED"
    else:
        controller._active_result = result
        assert controller._adopt_durable_disk_attempt(result, branch, attempt) is True
        assert attempt.status == "COMPLETED"
        assert attempt.attempt_id in result.staged_results
        assert result.retained_artifacts
        controller._merge_staged_results(
            result,
            {branch.branch_id: branch},
            {row["source_id"]: row for row in result.sources},
            {row["claim_id"]: row for row in result.claims},
            {row["source_id"]: row for row in result.retained_artifacts},
        )
    assert provider.invocations == []
    assert result.claims
    assert result.evidence
    source_by_id = {row["source_id"]: row for row in result.sources}
    eligible = [
        packet
        for packet in result.evidence
        if packet_supports_adopt(packet, source_by_id.get(str(packet.get("source_id")))).eligible
    ]
    assert eligible, result.evidence
    if entrypoint == "execute":
        assert len(result.provider_receipts) == 1
        assert result.telemetry["budget_observed_tokens"] == 154724
        reentry = controller.execute(result.request, run_id, checkpoint=result.to_dict())
        assert reentry.provider_receipts == result.provider_receipts
        assert reentry.telemetry["budget_observed_tokens"] == 154724
        assert reentry.evidence == result.evidence
        assert provider.invocations == []


@pytest.mark.parametrize(
    "limit_name",
    [
        "max_trace_compressed_bytes",
        "max_trace_uncompressed_bytes",
        "max_trace_members",
        "max_trace_member_bytes",
        "max_artifact_bytes",
    ],
)
@pytest.mark.parametrize("within_limit", [False, True])
def test_adopt_preserves_configured_resource_envelope(
    tmp_path: Path, limit_name: str, within_limit: bool
) -> None:
    from research_swarm.controller import (
        ControllerResult,
        DynamicAttempt,
        DynamicBranch,
        ResearchController,
    )
    from research_swarm.retention import RetentionStore
    from tests.test_dynamic_controller import request

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "77777777-7777-4777-8777-777777777777"
    archive = tmp_path / "runs" / run_id
    trace = _webfetch_trace_tar(session_id=session_id, include_metadata=True)
    with tarfile.open(fileobj=io.BytesIO(trace), mode="r:gz") as native_trace:
        members = [member for member in native_trace.getmembers() if member.isfile()]
    observed = {
        "max_trace_compressed_bytes": len(trace),
        "max_trace_uncompressed_bytes": sum(member.size for member in members),
        "max_trace_members": len(members),
        "max_trace_member_bytes": max(member.size for member in members),
        "max_artifact_bytes": len(QUOTE.encode("utf-8")),
    }[limit_name]
    envelope = replace(
        ResourceEnvelope(), **{limit_name: observed if within_limit else observed - 1}
    )

    class ConfiguredProvider(ScriptedProvider):
        def __init__(self) -> None:
            super().__init__([])
            self.resource_envelope = envelope

    provider = ConfiguredProvider()
    directory = _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
        output=_material_output(),
        tool_names=("WebFetch",),
        trace_bytes=trace,
    )
    original_hashes = {
        path: _sha256(path.read_bytes()) for path in directory.iterdir() if path.is_file()
    }
    branch = DynamicBranch(
        branch_id="branch:roster:m1",
        parent_branch_id=None,
        capability="SOURCE_TRACE",
        objective="o",
        status="RUNNING",
    )
    attempt = DynamicAttempt(
        attempt_id=attempt_id,
        branch_id=branch.branch_id,
        session_id=session_id,
        status="RUNNING",
    )
    result = ControllerResult(
        run_id=run_id,
        request=request(mode="AUTO"),
        selection_mode="CLIENT_SELECTED",
        branches=[branch],
        attempts=[attempt],
    )
    controller = ResearchController(
        provider, retention=RetentionStore(archive), checkpoint_sink=lambda _cp: None
    )
    controller._active_result = result
    assert controller._adopt_durable_disk_attempt(result, branch, attempt) is within_limit
    assert provider.invocations == []
    assert all(_sha256(path.read_bytes()) == sha for path, sha in original_hashes.items())
    if within_limit:
        assert attempt.status == "COMPLETED"
        assert attempt_id in result.staged_results
        assert result.retained_artifacts
    else:
        assert attempt.status == "RUNNING"
        assert attempt.receipt is None
        assert not result.staged_results
        assert not result.provider_receipts
        assert not result.retained_artifacts
        assert not result.telemetry.get("budget_counted_attempt_ids")


def test_adopt_exception_does_not_leave_duplicable_receipt_or_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from research_swarm.controller import (
        ControllerError,
        ControllerResult,
        DynamicAttempt,
        DynamicBranch,
        ResearchController,
    )
    from research_swarm.retention import RetentionStore
    from tests.test_dynamic_controller import request

    run_id = "rs_fixture"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "99999999-9999-4999-8999-999999999999"
    archive = tmp_path / "runs" / run_id
    _write_durable_attempt(
        archive,
        run_id=run_id,
        attempt_id=attempt_id,
        session_id=session_id,
    )
    branch = DynamicBranch(
        branch_id="branch:roster:m1",
        parent_branch_id=None,
        capability="SOURCE_TRACE",
        objective="o",
        status="RUNNING",
    )
    attempt = DynamicAttempt(
        attempt_id=attempt_id,
        branch_id=branch.branch_id,
        session_id=session_id,
        status="RUNNING",
    )
    result = ControllerResult(
        run_id=run_id,
        request=request(mode="AUTO"),
        selection_mode="CLIENT_SELECTED",
        branches=[branch],
        attempts=[attempt],
    )
    controller = ResearchController(
        ScriptedProvider([]),
        retention=RetentionStore(archive),
        checkpoint_sink=lambda _cp: None,
    )

    def boom(*_args: Any, **_kwargs: Any) -> None:
        result.provider_receipts.append(
            {"attempt_id": attempt_id, "total_tokens": 154724}
        )
        result.staged_results[attempt_id] = {
            "branch_id": branch.branch_id,
            "output": _empty_output(),
        }
        result.telemetry.setdefault("budget_counted_attempt_ids", []).append(attempt_id)
        result.telemetry["budget_observed_tokens"] = 154724
        attempt.status = "COMPLETED"
        attempt.receipt = {"attempt_id": attempt_id}
        raise ControllerError("STAGE_FAILED", "injected after partial mutation")

    monkeypatch.setattr(controller, "_stage_provider_result", boom)
    assert controller._adopt_durable_disk_attempt(result, branch, attempt) is False
    assert attempt.status == "RUNNING"
    assert attempt.receipt is None
    assert not any(row.get("attempt_id") == attempt_id for row in result.provider_receipts)
    assert attempt_id not in result.staged_results
    assert attempt_id not in (result.telemetry.get("budget_counted_attempt_ids") or [])
    assert result.telemetry.get("budget_observed_tokens") in {None, 0}
