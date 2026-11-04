"""Issue #90: per-run tool policy and source origin on receipts."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.controller import ResearchController
from research_swarm.intake import validate_research_request
from research_swarm.models import IntakeError
from research_swarm.provider import (
    GrokCLIProvider,
    PAPER_SEARCH_MCP_ALLOW,
    PAPER_SEARCH_MCP_DENY,
    ProviderArtifact,
    ProviderError,
    ProviderInvocation,
    ScriptedProvider,
    X_SEARCH_TOOL,
    _build_prompt,
)
from research_swarm.research_record import build_research_record
from research_swarm.retention import RetentionStore
from research_swarm.service import ResearchService, ServiceError
from research_swarm.source_origin import source_origin, summarize_sources_by_origin
from research_swarm.tool_policy import (
    NATIVE_RESEARCH_TOOLS,
    resolve_allowed_native_tools,
)
from tests.roster_fixtures import minimal_qualified_roster
from tests.test_batches_lots import _bundle
from tests.test_dynamic_controller import claim, output, request, source
from tests.test_runtime_contract_policy import invocation


def _artifact(source_id: str, url: str, text: str, **kwargs: Any) -> ProviderArtifact:
    return ProviderArtifact(
        source_id=source_id,
        url=url,
        media_type="text/plain",
        raw_bytes=(text + "\n").encode(),
        payload_kind="host_http_response",
        raw_http_response_verified=True,
        **kwargs,
    )


def _allow_list(command: list[str]) -> list[str]:
    return [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--allow"
    ]


def _deny_list(command: list[str]) -> list[str]:
    return [
        command[index + 1]
        for index, value in enumerate(command)
        if value == "--deny"
    ]


def test_intake_accepts_deny_xsearch_and_seals_it() -> None:
    parsed = validate_research_request(
        {
            "question": "What did practitioners say this month?",
            "deliverable": "Cited brief.",
            "tool_policy": {"deny": ["XSearch"]},
        }
    )
    assert parsed.tool_policy == {"deny": ["XSearch"]}
    sealed = parsed.to_dict()
    assert sealed["tool_policy"] == {"deny": ["XSearch"]}
    assert "allow" not in sealed["tool_policy"]


def test_intake_rejects_unknown_tool_name() -> None:
    with pytest.raises(IntakeError, match="WebSearch"):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "tool_policy": {"deny": ["Bash"]},
            }
        )


def test_intake_rejects_empty_tool_policy_object() -> None:
    with pytest.raises(IntakeError, match="allow, deny, or members"):
        validate_research_request(
            {
                "question": "q",
                "deliverable": "d",
                "tool_policy": {},
            }
        )


def test_start_rejects_tool_policy_member_not_on_roster(tmp_path: Path) -> None:
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="client",
        launcher=lambda _: None,
    )
    with pytest.raises(ServiceError) as failure:
        service.start_research(
            {
                "question": "q",
                "deliverable": "d",
                "tool_policy": {
                    "deny": ["XSearch"],
                    "members": {"ghost": {"deny": ["WebSearch"]}},
                },
            },
            idempotency_key="unknown-member-policy",
            roster=minimal_qualified_roster(),
        )
    assert failure.value.code == "TOOL_POLICY_UNKNOWN_MEMBER"


def test_resolve_deny_xsearch_keeps_web_tools() -> None:
    allowed = resolve_allowed_native_tools("WEB", {"deny": ["XSearch"]})
    assert allowed == frozenset({"WebSearch", "WebFetch"})
    assert X_SEARCH_TOOL not in allowed
    assert resolve_allowed_native_tools("WEB", None) is None


def test_deny_xsearch_command_does_not_give_the_worker_xsearch(tmp_path: Path) -> None:
    base = invocation(tmp_path)
    bound = replace(
        base,
        allowed_native_tools=("WebFetch", "WebSearch"),
        request={
            **base.request,
            "tool_policy": {"deny": ["XSearch"]},
        },
    )
    command = GrokCLIProvider().build_command(bound, tmp_path / "prompt.md")
    assert command[command.index("--tools") + 1] == "WebSearch,WebFetch"
    assert _allow_list(command) == [
        "WebSearch",
        "WebFetch",
        *PAPER_SEARCH_MCP_ALLOW,
    ]
    assert X_SEARCH_TOOL not in _allow_list(command)
    assert X_SEARCH_TOOL in _deny_list(command)
    assert PAPER_SEARCH_MCP_DENY[0] in _deny_list(command)
    override = command[command.index("--system-prompt-override") + 1]
    assert "XSearch" not in override
    prompt = _build_prompt(bound)
    assert "WebSearch, WebFetch, XSearch, or paper-search-mcp" not in prompt


def test_simulated_xsearch_under_deny_is_tool_policy_violation(tmp_path: Path) -> None:
    url = "https://example.test/primary"
    quote = "The page states the finding."

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        assert invocation.allowed_native_tools == ("WebFetch", "WebSearch")
        assert X_SEARCH_TOOL not in invocation.allowed_native_tools
        return {
            "output": output(
                sources=[
                    source(
                        "page",
                        url,
                        kind="material",
                        authority="primary_publisher",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("finding", "page", quote, quote)],
            ),
            "tool_names": ["XSearch"],
            "num_turns": 3,
        }

    provider = ScriptedProvider(worker)
    result = ResearchController(provider, RetentionStore(tmp_path)).execute(
        request(tool_policy={"deny": ["XSearch"]}),
        "run-deny-xsearch",
    )

    assert any(
        row["code"] == "TOOL_POLICY_VIOLATION" for row in result.failed_branches
    )
    assert any(
        event["event_type"] == "tool_policy_violation"
        and event["payload"]["code"] == "TOOL_POLICY_VIOLATION"
        for event in result.journal_events
    )
    assert result.sources == []
    assert provider.invocations
    assert X_SEARCH_TOOL not in provider.invocations[0].allowed_native_tools


def test_scripted_provider_raises_before_accepting_denied_tool(tmp_path: Path) -> None:
    invocation_value = replace(
        invocation(tmp_path),
        allowed_native_tools=("WebFetch", "WebSearch"),
    )
    with pytest.raises(ProviderError) as failure:
        ScriptedProvider(
            [{"output": output(), "tool_names": ["XSearch"], "num_turns": 2}]
        ).invoke(invocation_value)
    assert failure.value.code == "TOOL_POLICY_VIOLATION"
    assert "XSearch" in failure.value.message


def test_request_without_policy_keeps_existing_artifact_shape(tmp_path: Path) -> None:
    url = "https://docs.example.test/policy"
    quote = "The official policy requires exact retained evidence."
    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "official",
                                url,
                                kind="material",
                                authority="primary_publisher",
                                access_state="retrieved",
                            )
                        ],
                        claims=[claim("policy", "official", quote, quote)],
                    ),
                    "artifacts": [_artifact("official", url, quote)],
                    "num_turns": 3,
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(request(), "run-no-policy")

    assert result.state == "COMPLETED"
    assert "tool_policy" not in result.request
    assert result.failed_branches == []
    manifest = result.coverage_manifest
    assert manifest["bounded_to"] == "provider_visible_result_set"
    assert manifest["completeness_claim"] is False
    assert "item_count" in manifest
    assert "counts" in manifest
    assert "sources_by_origin" in manifest
    official = next(item for item in result.sources if item.get("url") == url)
    assert official["origin"] == "web"
    assert official["access_state"] == "retrieved"


def test_source_origin_classifies_x_web_local_and_resolved_tco() -> None:
    assert source_origin("https://x.com/user/status/1") == "x"
    assert source_origin("https://twitter.com/user/status/1") == "x"
    assert source_origin("https://t.co/abc") == "x"
    assert (
        source_origin(
            "https://t.co/abc",
            final_url="https://x.com/user/status/1",
        )
        == "x"
    )
    assert source_origin("https://www.x.com/user/status/1") == "x"
    assert source_origin("https://example.com/article") == "web"
    assert source_origin(None, declaration_kind="local_source") == "local"
    assert source_origin(None) == "local"


def test_ledger_with_x_web_and_local_sources_reports_origin(
    tmp_path: Path,
) -> None:
    x_url = "https://x.com/builder/status/9"
    web_url = "https://example.com/writeup"
    x_quote = "Builders reported the swarm stall on X."
    web_quote = "The write-up restates the stall."
    bundle = _bundle([("note.md", "Local note: the stall was observed here.")])

    result = ResearchController(
        ScriptedProvider(
            [
                {
                    "output": output(
                        sources=[
                            source(
                                "xpost",
                                x_url,
                                kind="material",
                                authority="primary_publisher",
                                access_state="retrieved",
                            ),
                            source(
                                "page",
                                web_url,
                                kind="material",
                                authority="primary_publisher",
                                access_state="retrieved",
                            ),
                        ],
                        claims=[
                            claim("x-finding", "xpost", x_quote, x_quote),
                            claim("web-finding", "page", web_quote, web_quote),
                        ],
                    ),
                    "artifacts": [
                        _artifact("xpost", x_url, x_quote, tool_name="XSearch"),
                        _artifact("page", web_url, web_quote, tool_name="WebFetch"),
                    ],
                    "tool_names": ["XSearch", "WebSearch", "WebFetch"],
                    "num_turns": 4,
                }
            ]
        ),
        RetentionStore(tmp_path),
    ).execute(
        request(
            local_sources=["note.md"],
            seed_urls=["https://example.com/seed"],
        ),
        "run-origins",
        local_source_bundle=bundle,
    )

    assert result.state == "COMPLETED"
    by_origin = {item["origin"]: item for item in result.sources if item.get("origin")}
    origins = {item.get("origin") for item in result.sources}
    assert "x" in origins
    assert "web" in origins
    assert "local" in origins
    x_row = next(item for item in result.sources if item.get("url") == x_url)
    web_row = next(item for item in result.sources if item.get("url") == web_url)
    local_row = next(
        item
        for item in result.sources
        if item.get("declaration_kind") == "local_source"
    )
    assert x_row["origin"] == "x"
    assert web_row["origin"] == "web"
    assert local_row["origin"] == "local"
    for row in result.coverage:
        assert row.get("origin") in {"x", "web", "local"}
    summary = result.coverage_manifest["sources_by_origin"]
    assert summary["x"]["retained"] == 1
    assert summary["x"]["single_origin"] == 1
    assert summary["web"]["retained"] >= 1
    assert summary["local"]["retained"] == 1
    assert summary["local"]["single_origin"] == 1
    assert summary["tool_calls"]["XSearch"] >= 1
    assert summary["tool_calls"]["WebFetch"] >= 1
    record = build_research_record(
        result.to_dict(),
        state="COMPLETED",
        contract_document=None,
        failure_notice="",
        inaccessible_audit_notice="",
    )
    record_origins = {item.get("origin") for item in record["sources"]}
    assert {"x", "web", "local"} <= record_origins
    assert by_origin  # used above; keep the map live for regressions


def test_summarize_sources_by_origin_counts_exclusive_mixed_locators() -> None:
    summary = summarize_sources_by_origin(
        [
            {
                "source_id": "x-only",
                "url": "https://x.com/a/status/1",
                "access_state": "retrieved",
                "origin": "x",
            },
            {
                "source_id": "mixed",
                "url": "https://x.com/a/status/2",
                "observed_urls": [
                    "https://x.com/a/status/2",
                    "https://news.example.com/story",
                ],
                "access_state": "retrieved",
                "origin": "x",
            },
            {
                "source_id": "page",
                "url": "https://example.com/a",
                "access_state": "retrieved",
                "origin": "web",
            },
            {
                "source_id": "local",
                "url": None,
                "declaration_kind": "local_source",
                "access_state": "retrieved",
                "origin": "local",
            },
            {
                "source_id": "seed",
                "url": "https://example.com/seed",
                "access_state": "observed",
                "origin": "web",
            },
        ],
        {"XSearch": 2, "WebSearch": 1, "WebFetch": 3},
    )
    zeros = {
        "leads": 0,
        "verified_via": 0,
        "supporting_claims": 0,
        "contradicting_claims": 0,
    }
    assert summary["x"] == {"retained": 2, "single_origin": 1, **zeros}
    assert summary["web"] == {"retained": 1, "single_origin": 1, **zeros}
    assert summary["local"] == {"retained": 1, "single_origin": 1, **zeros}
    assert summary["tool_calls"] == {
        "XSearch": 2,
        "WebSearch": 1,
        "WebFetch": 3,
    }


def _seal_receipt(
    tmp_path: Path,
    *,
    request_body: dict[str, Any],
    result_extra: dict[str, Any] | None = None,
    idempotency_key: str = "seal-policy",
) -> dict[str, Any]:
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    started = service.start_research(
        {"search_plan": {"default": "web_first"}, **request_body},
        idempotency_key=idempotency_key,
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
    archived = json.loads(
        (tmp_path / "runs" / run_id / "request.v1.json").read_text(encoding="utf-8")
    )
    result: dict[str, Any] = {
        "run_id": run_id,
        "request": archived,
        "state": "COMPLETED",
        "route_mode": "SINGLE",
        "route_reason": "No material expansion was useful.",
        "selection_mode": "CLIENT_SELECTED",
        "branches": [],
        "attempts": [],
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
        ],
        "claims": [],
        "evidence": [],
        "followups": [],
        "coverage": [
            {
                "item_id": "source-x",
                "state": "processed",
                "url": "https://x.com/a/status/1",
                "origin": "x",
            }
        ],
        "retained_artifacts": [],
        "source_aliases": {},
        "staged_results": {},
        "provider_receipts": [
            {
                "attempt_id": "attempt:1",
                "tool_receipts": [
                    {"call_id": "c1", "tool_name": "WebSearch"},
                    {"call_id": "c2", "tool_name": "WebFetch"},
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
        ],
        "coverage_manifest": {},
        "summaries": [],
        "warnings": [],
        "stop_reason": "No useful next action.",
        "error": None,
    }
    if result_extra:
        result.update(result_extra)
    service._finalize(run_id, "COMPLETED", result, lease.fencing_token)
    return catalog.archive(run_id).read_json("final/run-receipt.v1.json")


def test_receipt_echoes_applied_tool_policy(tmp_path: Path) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={
            "question": "What did X say?",
            "deliverable": "Cited brief.",
            "tool_policy": {"deny": ["XSearch"]},
        },
    )
    assert receipt["tool_policy"]["deny"] == ["XSearch"]
    assert set(receipt["tool_policy"]["applied_native_tools"]) == {
        "WebSearch",
        "WebFetch",
    }
    assert X_SEARCH_TOOL not in receipt["tool_policy"]["applied_native_tools"]
    assert set(receipt["tool_policy"]["applied_native_tools"]) <= set(
        NATIVE_RESEARCH_TOOLS
    )
    archived = json.loads(
        (tmp_path / "runs" / receipt["run_id"] / "request.v1.json").read_text(
            encoding="utf-8"
        )
    )
    assert archived["tool_policy"]["deny"] == ["XSearch"]


def test_receipt_without_policy_omits_tool_policy_and_adds_origin_fields(
    tmp_path: Path,
) -> None:
    receipt = _seal_receipt(
        tmp_path,
        request_body={"question": "q", "deliverable": "d"},
    )
    assert "tool_policy" not in receipt
    assert "sources_by_origin" in receipt
    assert receipt["sources_by_origin"]["x"]["retained"] == 1
    assert receipt["sources_by_origin"]["web"]["retained"] == 1
    assert receipt["sources_by_origin"]["local"]["retained"] == 0
    assert receipt["sources_by_origin"]["tool_calls"] == {
        "XSearch": 0,
        "WebSearch": 1,
        "WebFetch": 1,
    }
    assert receipt["schema_version"] == "run-receipt.v1"
    assert receipt["contract_emitted"] is False
