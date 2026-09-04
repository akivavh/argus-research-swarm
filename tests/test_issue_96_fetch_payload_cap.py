"""Issue #96: no sealed fetch-cap field; count every attempt envelope.

grok CLI 1.0.5 [toolset.web_fetch].proxy_endpoint is a CONNECT egress proxy.
HTTPS WebFetch is TLS to origin after CONNECT, so the host cannot return a
capped body. The worker-facing projection and sealed cap field are gone; the
system-prompt instruction is the live mitigation. attempts_by_stop_reason
still counts every attempt envelope.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import research_swarm.host_fetch as host_fetch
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
from tests.test_runtime_contract_policy import invocation
from tests.test_tool_policy_source_origin import _seal_receipt

TRUNCATED_MARKER = "TRUNCATED"


def test_projection_helper_is_not_exported() -> None:
    assert not hasattr(host_fetch, "project_web_fetch_payload_for_worker")


def test_cap_constants_are_not_exported() -> None:
    assert not hasattr(host_fetch, "DEFAULT_WEB_FETCH_PAYLOAD_CAP_BYTES")
    assert not hasattr(host_fetch, "WEB_FETCH_TRUNCATED_MARKER")


def test_request_rejects_payload_cap_field() -> None:
    with pytest.raises(IntakeError, match="unsupported fields"):
        validate_research_request(request(web_fetch_payload_cap_bytes=4096))


def test_parsed_request_omits_payload_cap() -> None:
    parsed = validate_research_request(request())
    assert not hasattr(parsed, "web_fetch_payload_cap_bytes")
    assert "web_fetch_payload_cap_bytes" not in parsed.to_dict()


def test_receipt_omits_payload_cap(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "q", "deliverable": "d"},
    )
    archived = json.loads(
        (tmp_path / "runs" / receipt["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert "web_fetch_payload_cap_bytes" not in archived
    assert "web_fetch_payload_cap_bytes" not in receipt


def test_service_has_no_receipt_cap_helper() -> None:
    import research_swarm.service as service

    assert not hasattr(service, "_receipt_web_fetch_payload_cap_bytes")


def test_system_prompt_forbids_second_full_fetch(tmp_path: Path) -> None:
    assert TRUNCATED_MARKER in PROVIDER_SYSTEM_PROMPT
    assert "never a second full fetch" in PROVIDER_SYSTEM_PROMPT
    assert "section" in PROVIDER_SYSTEM_PROMPT.lower()
    assert TRUNCATED_MARKER in ASSIGNED_SYSTEM_PROMPT
    assert "never a second full fetch" in ASSIGNED_SYSTEM_PROMPT
    web = _system_prompt_for(invocation(tmp_path))
    assert TRUNCATED_MARKER in web
    assigned = _system_prompt_for(
        replace(
            invocation(tmp_path),
            tool_contract=TOOL_CONTRACT_ASSIGNED,
            assigned_urls=("https://example.com/item",),
        )
    )
    assert TRUNCATED_MARKER in assigned


def test_command_override_carries_truncated_fetch_instruction(tmp_path: Path) -> None:
    command = GrokCLIProvider().build_command(
        invocation(tmp_path), tmp_path / "prompt.md"
    )
    override = command[command.index("--system-prompt-override") + 1]
    assert TRUNCATED_MARKER in override
    assert "never a second full fetch" in override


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
    assert "web_fetch_payload_cap_bytes" not in receipt
