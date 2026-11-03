"""Issue #259: an ASSIGNED lot must retain a query-string JSON seed body.

Offline replay of rs_01M4XWH7ZSSA41WCJXVPCP8V55: the split web_fetch
tool_result is a JSON document (`servers` / `metadata`), not an envelope
with content/body/text/markdown. Artifact binding dropped that string, the
seed stayed observed, and every claim on it kept retrieved false.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research_swarm.controller import ResearchController
from research_swarm.lots import BATCHES_SYNTHESIS_BRANCH_ID
from research_swarm.provider import (
    TOOL_CONTRACT_ASSIGNED,
    TOOL_CONTRACT_NONE,
    ProviderInvocation,
    ScriptedProvider,
    WorkerOutput,
    _artifacts_from_trace,
    _tool_receipts_from_trace,
)
from research_swarm.retention import RetentionStore
from tests.test_batches_lots import _batches_roster, _lookup
from tests.test_client_selected_controller import profile_sink
from tests.test_dynamic_controller import claim, output, source

def _body(name: str, quote: str) -> str:
    return json.dumps(
        {
            "servers": [{"name": name, "description": quote}],
            "metadata": {"count": 1},
        },
        separators=(",", ":"),
    )


# Two members: a BATCHES roster rejects a single lens. Each lot keeps one
# query-string JSON seed, the shape that rs_01M4XWH7ZSSA41WCJXVPCP8V55 dropped.
LOTS = (
    {
        "member_id": "eval_search",
        "lot_id": "lot_search",
        "url": "https://registry.example.test/v0/servers?search=search",
        "quote": "quant-research owns the trial count",
        "name": "ai.example/quant-research",
        "claim_id": "page-search",
    },
    {
        "member_id": "eval_fetch",
        "lot_id": "lot_fetch",
        "url": "https://registry.example.test/v0/servers?search=fetch",
        "quote": "clawfetch renders the assigned page",
        "name": "ai.example/clawfetch",
        "claim_id": "page-fetch",
    },
)


def _trace(url: str, body: str) -> list[dict[str, Any]]:
    return [
        {
            "id": "fetch-json-1",
            "name": "web_fetch",
            "arguments": json.dumps({"url": url}),
        },
        {
            "type": "tool_result",
            "tool_call_id": "fetch-json-1",
            "content": body,
        },
        {
            "sessionUpdate": "tool_call_update",
            "toolCallId": "fetch-json-1",
            "status": "completed",
            "kind": "fetch",
            "rawOutput": {
                "type": "WebFetch",
                "Content": {
                    "url": url,
                    "content": body,
                    "content_type": "application/json",
                    "status_code": 200,
                    "bytes": len(body.encode("utf-8")),
                },
            },
        },
    ]


def _extracted(
    url: str, body: str, *, quote: str, claim_id: str
) -> tuple[dict[str, Any], list[Any], list[dict[str, Any]]]:
    payload = output(
        sources=[
            source(
                "registry-page",
                url,
                kind="material",
                authority="primary_publisher",
                access_state="retrieved",
            )
        ],
        claims=[
            claim(
                claim_id,
                "registry-page",
                "The assigned registry page names one server.",
                quote,
            )
        ],
    )
    documents = _trace(url, body)
    worker_output = WorkerOutput.from_mapping(payload)
    receipts = _tool_receipts_from_trace(documents)
    artifacts = list(
        _artifacts_from_trace(documents, worker_output, tool_receipts=receipts)
    )
    return payload, artifacts, receipts


def test_assigned_json_seed_with_query_is_retained_and_claims_retrieved(
    tmp_path: Path,
) -> None:
    prepared: dict[str, dict[str, Any]] = {}
    for lot in LOTS:
        body = _body(lot["name"], lot["quote"])
        payload, artifacts, receipts = _extracted(
            lot["url"], body, quote=lot["quote"], claim_id=lot["claim_id"]
        )
        assert len(artifacts) == 1
        assert artifacts[0].url == lot["url"]
        assert "?" in artifacts[0].url
        assert artifacts[0].media_type == "application/json"
        assert artifacts[0].raw_bytes == body.encode("utf-8")
        prepared[lot["url"]] = {
            "payload": payload,
            "artifacts": artifacts,
            "receipts": receipts,
            "quote": lot["quote"],
        }

    roster, tracer = _batches_roster(*(lot["member_id"] for lot in LOTS))
    seen: dict[str, str] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        seen[branch_id] = invocation.tool_contract
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            assert invocation.tool_contract == TOOL_CONTRACT_NONE
            assert invocation.assigned_urls == ()
            return output(
                claims=[
                    claim(
                        "synthesis",
                        None,
                        "Each assigned page stands on its own retained body.",
                        None,
                    )
                ]
            )
        assert invocation.tool_contract == TOOL_CONTRACT_ASSIGNED
        assert len(invocation.assigned_urls) == 1
        url = invocation.assigned_urls[0]
        bound = prepared[url]
        return {
            "output": bound["payload"],
            "artifacts": bound["artifacts"],
            "tool_names": ["WebFetch"],
            "tool_receipts": bound["receipts"],
        }

    result = ResearchController(
        ScriptedProvider(worker),
        RetentionStore(tmp_path),
        profile_selection_sink=profile_sink,
        profile_lookup=_lookup(
            {(tracer["profile_id"], tracer["version"]): tracer}
        ),
        capacity_profile={"status": "CALIBRATED", "chosen_max_concurrency": 2},
    ).execute(
        {
            "question": "What do the assigned registry pages list?",
            "deliverable": "Servers named on each assigned page.",
            "mode": "BATCHES",
            "seed_urls": [lot["url"] for lot in LOTS],
            "lots": [
                {
                    "lot_id": lot["lot_id"],
                    "member_id": lot["member_id"],
                    "seed_urls": [lot["url"]],
                }
                for lot in LOTS
            ],
        },
        "run-issue-259-json-seed",
        roster=roster,
    )

    assert result.state == "COMPLETED"
    for lot in LOTS:
        assert seen[f"branch:roster:{lot['member_id']}"] == TOOL_CONTRACT_ASSIGNED
    quotes = {lot["quote"] for lot in LOTS}
    seed_ids = {f"source:seed:{index}" for index in range(1, len(LOTS) + 1)}
    for index, lot in enumerate(LOTS, start=1):
        seed = next(
            row for row in result.sources if row["source_id"] == f"source:seed:{index}"
        )
        assert seed["url"] == lot["url"]
        assert seed["access_state"] == "retrieved"
        assert seed["artifact_ref"]
        retained = next(
            item
            for item in result.retained_artifacts
            if item.get("canonical_sha256") == seed["artifact_ref"]["sha256"]
        )
        canonical = (tmp_path / retained["canonical_path"]).read_text(encoding="utf-8")
        assert lot["quote"] in canonical
    matched = [
        packet for packet in result.evidence if packet.get("source_id") in seed_ids
    ]
    assert len(matched) == len(LOTS)
    assert all(packet["retrieved"] is True for packet in matched)
    cited = {
        (packet.get("citation") or {}).get("quote")
        for packet in matched
    }
    assert cited == quotes
