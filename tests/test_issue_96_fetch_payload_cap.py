"""Issue #96: cap worker-facing WebFetch text; count every attempt envelope."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from research_swarm.host_fetch import (
    DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES,
    WEB_FETCH_TRUNCATED_HINT,
    WEB_FETCH_TRUNCATED_MARKER,
    HostSourceFetcher,
    project_web_fetch_payload_for_worker,
)
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    ASSIGNED_SYSTEM_PROMPT,
    PROVIDER_SYSTEM_PROMPT,
    GrokCLIProvider,
    TOOL_CONTRACT_ASSIGNED,
    _system_prompt_for,
)
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_dynamic_controller import request
from tests.test_host_fetch import Response, traced
from tests.test_runtime_contract_policy import invocation
from tests.test_tool_policy_source_origin import _seal_receipt


def test_fetch_over_cap_returns_head_marker_and_retains_full_origin() -> None:
    cap = 256
    body = ("Heading\n" + ("clause text \u00a7 five. " * 80)).encode("utf-8")
    assert len(body) > cap
    fetcher = HostSourceFetcher(
        resolver=lambda *_: ["93.184.216.34"],
        opener=lambda request, _timeout: Response(
            url=request.full_url,
            body=body,
            content_type="text/html; charset=utf-8",
        ),
    )
    artifact = fetcher(traced("https://public.test/wcag"))
    assert artifact.raw_bytes == body
    assert artifact.payload_kind == "host_http_response"
    projected = project_web_fetch_payload_for_worker(
        body.decode("utf-8"), cap_bytes=cap
    )
    assert WEB_FETCH_TRUNCATED_MARKER in projected
    assert "section" in projected.lower() or "anchor" in projected.lower()
    assert WEB_FETCH_TRUNCATED_HINT in projected
    head, marker, _rest = projected.partition("\n" + WEB_FETCH_TRUNCATED_MARKER)
    assert marker
    assert len(head.encode("utf-8")) <= cap
    assert body.decode("utf-8").startswith(head)
    assert projected.encode("utf-8") != body
    assert body not in projected.encode("utf-8")


def test_fetch_at_or_under_cap_is_not_truncated() -> None:
    text = "short page"
    assert (
        project_web_fetch_payload_for_worker(text, cap_bytes=64) == text
    )
    assert WEB_FETCH_TRUNCATED_MARKER not in text


def test_projection_does_not_split_multibyte_utf8() -> None:
    text = "\u00a7" * 80
    projected = project_web_fetch_payload_for_worker(text, cap_bytes=10)
    assert WEB_FETCH_TRUNCATED_MARKER in projected
    head = projected.partition(WEB_FETCH_TRUNCATED_MARKER)[0]
    head.encode("utf-8").decode("utf-8")
    assert "\ufffd" not in head


def test_system_prompt_forbids_second_full_fetch(tmp_path: Path) -> None:
    assert WEB_FETCH_TRUNCATED_MARKER in PROVIDER_SYSTEM_PROMPT
    assert "never a second full fetch" in PROVIDER_SYSTEM_PROMPT
    assert "section" in PROVIDER_SYSTEM_PROMPT.lower()
    assert WEB_FETCH_TRUNCATED_MARKER in ASSIGNED_SYSTEM_PROMPT
    assert "never a second full fetch" in ASSIGNED_SYSTEM_PROMPT
    web = _system_prompt_for(invocation(tmp_path))
    assert WEB_FETCH_TRUNCATED_MARKER in web
    assigned = _system_prompt_for(
        replace(
            invocation(tmp_path),
            tool_contract=TOOL_CONTRACT_ASSIGNED,
            assigned_urls=("https://example.com/item",),
        )
    )
    assert WEB_FETCH_TRUNCATED_MARKER in assigned


def test_command_override_carries_truncated_fetch_instruction(tmp_path: Path) -> None:
    command = GrokCLIProvider().build_command(
        invocation(tmp_path), tmp_path / "prompt.md"
    )
    override = command[command.index("--system-prompt-override") + 1]
    assert WEB_FETCH_TRUNCATED_MARKER in override
    assert "never a second full fetch" in override


def test_default_cap_is_sealed_and_echoed(tmp_path: Path) -> None:
    parsed = validate_research_request(request())
    assert parsed.web_fetch_payload_cap_bytes == DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES
    assert (
        parsed.to_dict()["web_fetch_payload_cap_bytes"]
        == DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES
    )
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "q", "deliverable": "d"},
    )
    archived = json.loads(
        (tmp_path / "runs" / receipt["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert archived["web_fetch_payload_cap_bytes"] == DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES
    assert receipt["web_fetch_payload_cap_bytes"] == DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES


def test_request_cap_is_sealed_and_echoed(tmp_path: Path) -> None:
    parsed = validate_research_request(
        request(web_fetch_payload_cap_bytes=4096)
    )
    assert parsed.web_fetch_payload_cap_bytes == 4096
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "q",
            "deliverable": "d",
            "web_fetch_payload_cap_bytes": 4096,
        },
    )
    archived = json.loads(
        (tmp_path / "runs" / receipt["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert archived["web_fetch_payload_cap_bytes"] == 4096
    assert receipt["web_fetch_payload_cap_bytes"] == 4096


def test_invalid_cap_is_rejected() -> None:
    with pytest.raises(IntakeError, match="web_fetch_payload_cap_bytes"):
        validate_research_request(request(web_fetch_payload_cap_bytes=0))
    with pytest.raises(IntakeError, match="web_fetch_payload_cap_bytes"):
        validate_research_request(request(web_fetch_payload_cap_bytes=-1))
    with pytest.raises(IntakeError, match="web_fetch_payload_cap_bytes"):
        validate_research_request(request(web_fetch_payload_cap_bytes=True))
    with pytest.raises(IntakeError, match="web_fetch_payload_cap_bytes"):
        validate_research_request(request(web_fetch_payload_cap_bytes="4096"))


def test_all_failed_attempts_count_stdout_envelopes(tmp_path: Path) -> None:
    from research_swarm.catalog import Catalog
    from research_swarm.service import ResearchService

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    started = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="seal-envelopes",
        roster=minimal_qualified_roster(),
    )
    run_id = started["run_id"]
    lease = catalog.acquire_lease(run_id, "test-supervisor")
    catalog.update_run(
        run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    run_root = tmp_path / "runs" / run_id
    first = run_root / "provider" / "attempt-failed-a"
    second = run_root / "provider" / "attempt-failed-b"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "stdout.retry-1.json").write_text(
        json.dumps({"stopReason": "cancelled", "num_turns": 2}),
        encoding="utf-8",
    )
    (first / "stdout.json").write_text(
        json.dumps({"stopReason": "cancelled", "num_turns": 3}),
        encoding="utf-8",
    )
    (second / "stdout.json").write_text(
        json.dumps({"stopReason": "end_turn", "structuredOutput": None}),
        encoding="utf-8",
    )
    archived = json.loads((run_root / "request.v1.json").read_text(encoding="utf-8"))
    result: dict[str, Any] = {
        "run_id": run_id,
        "request": archived,
        "state": "BLOCKED",
        "route_mode": "PANEL",
        "route_reason": "Client-selected panel.",
        "selection_mode": "CLIENT_SELECTED",
        "branches": [],
        "attempts": [
            {
                "attempt_id": "attempt:a",
                "status": "FAILED",
                "outcome": {"code": "WORKER_CANCELLED"},
            },
            {
                "attempt_id": "attempt:b",
                "status": "FAILED",
                "outcome": {"code": "WORKER_OUTPUT_MISSING"},
            },
        ],
        "sources": [],
        "claims": [],
        "evidence": [],
        "followups": [],
        "coverage": [],
        "retained_artifacts": [],
        "source_aliases": {},
        "staged_results": {},
        "provider_receipts": [],
        "journal_events": [],
        "coverage_manifest": {},
        "summaries": [],
        "warnings": [],
        "stop_reason": "Both members failed.",
        "error": {"code": "PARTIAL_MEMBER_FAILURE", "message": "both failed"},
    }
    service._finalize(run_id, "BLOCKED", result, lease.fencing_token)
    receipt = catalog.archive(run_id).read_json("final/run-receipt.v1.json")
    assert receipt["provider_receipts"] == []
    assert receipt["attempts_by_stop_reason"] == {
        "cancelled": 2,
        "end_turn": 1,
    }
