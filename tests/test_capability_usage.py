"""Issue #102: capability_usage on receipts and campaign audit CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.archive import RunArchive
from research_swarm.capability_usage import (
    capability_usage_for_archive,
    derive_capability_usage,
)
from research_swarm.cli import main
from tests.test_tool_policy_source_origin import _seal_receipt


def _mixed_extra() -> dict[str, Any]:
    return {
        "selection_mode": "CLIENT_SELECTED",
        "executed_topology": "SINGLE",
        "sources": [
            {
                "source_id": "source-x",
                "url": "https://x.com/a/status/1",
                "access_state": "retrieved",
                "origin": "x",
            },
            {
                "source_id": "source-web",
                "url": "https://example.com/a",
                "access_state": "retrieved",
                "origin": "web",
            },
            {
                "source_id": "source-pdf",
                "url": "local://brief.pdf",
                "access_state": "retrieved",
                "origin": "local",
                "declaration_kind": "local_source",
                "media_type": "application/pdf",
            },
        ],
        "provider_receipts": [
            {
                "attempt_id": "attempt:1",
                "tool_contract": "WEB",
                "tool_receipts": [
                    {
                        "call_id": "c1",
                        "tool_name": "WebSearch",
                        "result_urls": [
                            "https://example.com/a",
                            "https://example.com/b",
                            "https://example.com/a",
                        ],
                    },
                    {"call_id": "c2", "tool_name": "WebFetch"},
                    {
                        "call_id": "c3",
                        "tool_name": "XSearch",
                        "result_urls": ["https://x.com/a/status/1"],
                    },
                    {
                        "call_id": "c4",
                        "tool_name": "paper-search-mcp__search_arxiv",
                    },
                ],
            }
        ],
        "journal_events": [
            {
                "event_type": "tool_called",
                "payload": {"tool_name": "WebSearch"},
            },
            {
                "event_type": "tool_called",
                "payload": {"tool_name": "WebFetch"},
            },
            {
                "event_type": "tool_called",
                "payload": {"tool_name": "XSearch"},
            },
            {
                "event_type": "tool_called",
                "payload": {"tool_name": "paper-search-mcp__search_arxiv"},
            },
            {
                "event_type": "research_input_requested",
                "payload": {"request_id": "input-request:1"},
            },
            {
                "event_type": "research_input_bound",
                "payload": {"request_id": "input-request:1"},
            },
        ],
        "retained_artifacts": [
            {"source_id": "source-web", "tool_name": "WebFetch"},
            {"source_id": "source-x", "tool_name": "XSearch"},
            {
                "source_id": "source-pdf",
                "tool_name": "local_source",
                "media_type": "application/pdf",
            },
        ],
        "attempt_outputs": {
            "attempt:1": {
                "branch_proposals": [
                    {"branch_id": "p1", "objective": "follow the lead"},
                    {"branch_id": "p2", "objective": "second lead"},
                ]
            }
        },
        "pending_input_requests": [
            {
                "request_id": "input-request:1",
                "kind": "FOLLOWUP_RESPONSE",
                "state": "BOUND",
                "branch_id": "branch:roster:principal",
                "attempt_id": "attempt:1",
                "followup_id": "followup:1",
                "prompt": "Confirm the next source.",
                "bound_input_id": "input:1",
                "bound_at": "2026-09-04T00:00:00Z",
            }
        ],
        "prior_research_record": {"schema_version": "research-record.v1"},
        "warnings": [
            "CLIENT_SELECTED roster ignored worker branch_proposals; "
            "topology is client-owned."
        ],
    }


def test_receipt_capability_usage_on_mixed_scripted_run(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "What did X say?",
            "deliverable": "Cited brief.",
            "mode": "SINGLE",
        },
        result_extra=_mixed_extra(),
        idempotency_key="cap-mixed",
    )
    block = receipt["capability_usage"]
    assert block["schema_version"] == "capability-usage.v1"
    assert "derived_from_events" not in block

    websearch = block["tools"]["WebSearch"]
    webfetch = block["tools"]["WebFetch"]
    xsearch = block["tools"]["XSearch"]
    assert websearch["authorized"] is True
    assert webfetch["authorized"] is True
    assert xsearch["authorized"] is True
    assert websearch["calls"] == receipt["sources_by_origin"]["tool_calls"]["WebSearch"]
    assert webfetch["calls"] == receipt["sources_by_origin"]["tool_calls"]["WebFetch"]
    assert xsearch["calls"] == receipt["sources_by_origin"]["tool_calls"]["XSearch"]
    assert websearch["calls"] == 1
    assert webfetch["calls"] == 1
    assert xsearch["calls"] == 1
    assert webfetch["retained_sources"] == 1
    assert xsearch["retained_sources"] == 1
    assert websearch["used"] is True
    assert block["search_result_urls_seen"] == 3

    paper = block["paper_search"]
    assert paper["authorized"] is True
    assert paper["calls"] == 1

    proposals = block["branch_proposals"]
    assert proposals["emitted"] == 2
    assert proposals["executed"] == 0
    assert proposals["skipped"] == 2

    assert block["prior_rounds"]["available"] is True
    assert block["prior_rounds"]["used"] is True
    assert block["owner_questions"] == {"asked": 1, "answered": 1}
    assert block["tool_policy_applied"] is False
    assert block["mode"]["requested"] == "SINGLE"
    assert block["mode"]["auto_used"] is False
    assert block["source_kinds"]["pdf_local"] is True
    assert block["source_kinds"]["x"] is True
    assert block["source_kinds"]["web"] is True
    assert block["source_kinds"]["local"] is True
    assert block["team_topology"] == {
        "designed": True,
        "available": False,
        "used": False,
    }


def test_receipt_capability_usage_echoes_tool_policy_without_duplicating_it(
    tmp_path: Path,
) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "web only",
            "deliverable": "brief",
            "tool_policy": {"deny": ["XSearch"]},
        },
        idempotency_key="cap-deny-x",
    )
    block = receipt["capability_usage"]
    assert block["tool_policy_applied"] is True
    assert receipt["tool_policy"]["deny"] == ["XSearch"]
    assert block["tools"]["XSearch"]["authorized"] is False
    assert block["tools"]["WebSearch"]["authorized"] is True
    assert "deny" not in block
    assert "applied_native_tools" not in block


def test_cli_audit_aggregates_two_runs_and_flags_unused_authorised_tool(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _seal_receipt(
        tmp_path,
        request_body={"question": "q1", "deliverable": "d"},
        idempotency_key="audit-a",
    )
    second = _seal_receipt(
        tmp_path,
        request_body={"question": "q2", "deliverable": "d"},
        idempotency_key="audit-b",
    )
    code = main(
        [
            "--root",
            str(tmp_path),
            "campaign",
            "audit",
            first["run_id"],
            second["run_id"],
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["schema_version"] == "campaign-audit.v1"
    assert payload["run_count"] == 2
    assert "| capability |" in payload["table"]
    assert "WebFetch" in payload["table"]
    unused = {row["capability"]: row for row in payload["unused_capabilities"]}
    assert "XSearch" in unused
    assert set(unused["XSearch"]["authorised_run_ids"]) == {
        first["run_id"],
        second["run_id"],
    }
    assert unused["XSearch"]["used_run_ids"] == []
    assert "WebFetch" not in unused
    assert "WebSearch" not in unused
    rows = {row["capability"]: row for row in payload["rows"]}
    assert rows["WebFetch"]["authorised_runs"] == 2
    assert rows["WebFetch"]["calls"] == 2
    assert rows["XSearch"]["authorised_runs"] == 2
    assert rows["XSearch"]["calls"] == 0


def test_audit_derives_capability_usage_from_events_when_receipt_lacks_block(
    tmp_path: Path,
) -> None:
    run_id = "rs_old_without_block"
    archive = RunArchive(tmp_path, run_id)
    archive.path.mkdir(parents=True)
    (archive.path / "runtime").mkdir()
    (archive.path / "final").mkdir()
    request = {"question": "old", "deliverable": "d", "mode": "PANEL"}
    (archive.path / "request.v1.json").write_text(
        json.dumps(request), encoding="utf-8"
    )
    receipt = {
        "schema_version": "run-receipt.v1",
        "run_id": run_id,
        "sources_by_origin": {
            "x": {"retained": 0, "single_origin": 0},
            "web": {"retained": 1, "single_origin": 1},
            "local": {"retained": 0, "single_origin": 0},
            "tool_calls": {"XSearch": 0, "WebSearch": 2, "WebFetch": 1},
        },
    }
    (archive.path / "final" / "run-receipt.v1.json").write_text(
        json.dumps(receipt), encoding="utf-8"
    )
    events = [
        {
            "event_type": "tool_called",
            "payload": {"tool_name": "WebSearch"},
        },
        {
            "event_type": "tool_called",
            "payload": {"tool_name": "WebSearch"},
        },
        {
            "event_type": "tool_called",
            "payload": {"tool_name": "WebFetch"},
        },
        {
            "event_type": "tool_called",
            "payload": {
                "tool_name": "MCPTool(paper-search-mcp__search_arxiv)"
            },
        },
        {
            "event_type": "branch_promoted",
            "payload": {"branch_id": "branch:child"},
        },
        {
            "event_type": "research_input_requested",
            "payload": {"request_id": "input-request:9"},
        },
    ]
    (archive.path / "runtime" / "events.v1.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in events),
        encoding="utf-8",
    )
    block = capability_usage_for_archive(archive)
    assert block["derived_from_events"] is True
    assert block["tools"]["WebSearch"]["calls"] == 2
    assert block["tools"]["WebFetch"]["calls"] == 1
    assert block["tools"]["XSearch"]["calls"] == 0
    assert block["tools"]["XSearch"]["used"] is False
    assert block["paper_search"]["calls"] == 1
    assert block["branch_proposals"]["executed"] == 1
    assert block["owner_questions"]["asked"] == 1
    assert block["owner_questions"]["answered"] == 0
    assert block["mode"]["requested"] == "PANEL"


def test_derive_reuses_sources_by_origin_tool_calls_without_recounting() -> None:
    origin = {
        "x": {"retained": 0, "single_origin": 0},
        "web": {"retained": 1, "single_origin": 1},
        "local": {"retained": 0, "single_origin": 0},
        "tool_calls": {"XSearch": 9, "WebSearch": 4, "WebFetch": 7},
    }
    block = derive_capability_usage(
        result={
            "request": {"question": "q", "mode": "SINGLE"},
            "journal_events": [
                {
                    "event_type": "tool_called",
                    "payload": {"tool_name": "WebSearch"},
                }
            ],
            "provider_receipts": [],
            "sources": [],
        },
        sources_by_origin=origin,
    )
    assert block["tools"]["XSearch"]["calls"] == 9
    assert block["tools"]["WebSearch"]["calls"] == 4
    assert block["tools"]["WebFetch"]["calls"] == 7
