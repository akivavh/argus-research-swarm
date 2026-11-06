"""Recovery uses host-retained payloads, rather than a native tool preview."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from research_swarm.archive import RunArchive
from research_swarm.provider import (
    ProviderArtifact,
    ProviderReceipt,
    ResourceEnvelope,
    _read_trace_documents,
    _tool_receipts_from_trace,
    load_durable_completed_attempt,
)
from research_swarm.retention import RetentionStore
from tests.test_durable_receipt_adoption import (
    QUOTE,
    SOURCE_URL,
    _canonical_bytes,
    _material_output,
    _webfetch_trace_tar,
    _write_durable_attempt,
)


def _retained_response(tmp_path: Path, *, wrong_certificate: str | None = None):
    root = tmp_path / "runs" / "rs_journal"
    attempt_id = "attempt:branch:roster:m1:1"
    session_id = "88888888-8888-4888-8888-888888888888"
    trace = _webfetch_trace_tar(session_id=session_id, payload=QUOTE)
    directory = _write_durable_attempt(
        root, run_id=root.name, attempt_id=attempt_id, session_id=session_id,
        output=_material_output(), trace_bytes=trace, tool_names=("WebFetch",),
    )
    tools = _tool_receipts_from_trace(_read_trace_documents(trace))
    assert len(tools) == 1
    receipt = replace(
        ProviderReceipt.from_mapping(json.loads((directory / "receipt.json").read_bytes())),
        tool_receipts=tuple(tools),
    )
    (directory / "receipt.json").write_bytes(_canonical_bytes(receipt.to_dict()))
    full = (QUOTE + "\nThe complete HTTP response also contains this section.\n").encode()
    original = ProviderArtifact(
        source_id="source:attempt:branch:roster:m1:1:official",
        url=SOURCE_URL, media_type="text/markdown", raw_bytes=full,
        final_url=SOURCE_URL, payload_kind="host_http_response",
        raw_http_response_verified=True, tool_call_id=tools[0]["call_id"],
        tool_result_sha256=tools[0]["result_sha256"],
    )
    retained = RetentionStore(root).retain(original)
    certificate = {
        **tools[0], "attempt_id":attempt_id, "session_id":session_id,
        "trace_sha256":receipt.trace_sha256, "artifact_source_id":"official",
        "artifact_sha256":retained.raw_sha256,
        "artifact_payload_kind":"host_http_response", "raw_http_response_verified":True,
    }
    if wrong_certificate:
        certificate[wrong_certificate] = "foreign" if wrong_certificate.endswith("id") else "a" * 64
    archive = RunArchive.from_run_dir(root)
    archive.append_event("tool_called", certificate)
    archive.append_event("source_retrieved", {
        "attempt_id":attempt_id, "source_id":retained.source_id,
        "artifact":retained.to_dict(),
    })
    return root, receipt, replace(original, source_id="official"), retained, archive


def _load(root, receipt, **kwargs):
    return load_durable_completed_attempt(
        archive_root=root, run_id=root.name, attempt_id=receipt.attempt_id,
        session_id=receipt.session_id, **kwargs,
    )


def test_recovery_restores_exact_host_response_from_its_journal(tmp_path: Path) -> None:
    root, receipt, expected, _, _ = _retained_response(tmp_path)
    loaded = _load(root, receipt)
    assert loaded is not None
    assert len(loaded.artifacts) == 1
    assert loaded.artifacts[0].raw_bytes == expected.raw_bytes
    assert loaded.artifacts[0].metadata() == expected.metadata()


@pytest.mark.parametrize("part", ["raw", "canonical", "journal"])
def test_recovery_rejects_changed_retained_proofs(tmp_path: Path, part: str) -> None:
    root, receipt, _, retained, archive = _retained_response(tmp_path)
    path = archive.events_path if part == "journal" else root / getattr(retained, part + "_path")
    path.write_bytes(path.read_bytes() + b"tampered")
    assert _load(root, receipt) is None


@pytest.mark.parametrize("field", ["attempt_id", "session_id", "trace_sha256", "call_id", "result_sha256"])
def test_recovery_rejects_a_foreign_capture_certificate(tmp_path: Path, field: str) -> None:
    root, receipt, _, _, _ = _retained_response(tmp_path, wrong_certificate=field)
    assert _load(root, receipt) is None


def test_recovered_host_payload_respects_artifact_limit(tmp_path: Path) -> None:
    root, receipt, expected, _, _ = _retained_response(tmp_path)
    exact = replace(ResourceEnvelope(), max_artifact_bytes=len(expected.raw_bytes))
    assert _load(root, receipt, resource_envelope=exact) is not None
    too_small = replace(exact, max_artifact_bytes=len(expected.raw_bytes) - 1)
    assert _load(root, receipt, resource_envelope=too_small) is None


def test_archive_validates_the_captured_journal_bytes(tmp_path: Path) -> None:
    _, _, _, _, archive = _retained_response(tmp_path)
    captured = archive.events_path.read_bytes()
    archive.events_path.write_bytes(captured + b"tampered")
    assert archive.verify_event_chain(raw_bytes=captured) == ()
    assert archive.verify_event_chain()


def test_recovery_hashes_and_parses_one_journal_snapshot(tmp_path: Path, monkeypatch) -> None:
    root, receipt, expected, _, archive = _retained_response(tmp_path)
    original_read = Path.read_bytes
    count = 0

    def read_then_change(path):
        nonlocal count
        raw = original_read(path)
        if path.resolve() == archive.events_path.resolve():
            count += 1
            path.write_bytes(raw + b"tampered")
        return raw

    monkeypatch.setattr(Path, "read_bytes", read_then_change)
    loaded = _load(root, receipt)
    assert loaded is not None
    assert loaded.artifacts[0].raw_bytes == expected.raw_bytes
    assert count == 1


@pytest.mark.parametrize("value", [None, 1, True, []])
def test_non_object_journal_records_are_rejected(tmp_path: Path, value) -> None:
    root, receipt, _, _, archive = _retained_response(tmp_path)
    archive.events_path.write_bytes(_canonical_bytes(value) + b"\n")
    assert archive.verify_event_chain()
    assert _load(root, receipt) is None


@pytest.mark.parametrize("field,value", [
    ("raw_path", "../outside.bin"),
    ("canonical_path", "sources/raw/foreign.bin"),
    ("raw_sha256", "a" * 64),
    ("canonical_sha256", "a" * 64),
    ("raw_byte_count", True),
    ("canonical_byte_count", True),
    ("trace_verified", False),
    ("tool_call_id", "foreign-call"),
    ("tool_result_sha256", "a" * 64),
])
def test_hash_valid_journal_cannot_bypass_artifact_proofs(
    tmp_path: Path, field: str, value,
) -> None:
    root, receipt, _, _, archive = _retained_response(tmp_path)
    events = [json.loads(line) for line in archive.events_path.read_bytes().splitlines()]
    events[-1]["payload"]["artifact"][field] = value
    archive.events_path.write_bytes(b"")
    for event in events:
        archive.append_event(event["event_type"], event["payload"])
    assert archive.verify_event_chain() == ()
    assert _load(root, receipt) is None
