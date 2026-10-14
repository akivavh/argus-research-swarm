"""Issue #262: an off-lot WebFetch must not discard an ASSIGNED lens.

Option 2: drop off-lot fetches from evidence and merge when in-lot evidence
remains. Option 3: pagination of an assigned URL (same origin and path, same
query plus cursor/page) counts as in-lot. Retry text names the offending URL
and the assigned URLs. Unexpected retrieval tools stay fatal.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from research_swarm.lots import BATCHES_SYNTHESIS_BRANCH_ID
from research_swarm.provider import (
    GrokCLIProvider,
    PAPER_SEARCH_MCP_DENY_ALL,
    ProviderError,
    ProviderInvocation,
    ScriptedProvider,
    TOOL_CONTRACT_ASSIGNED,
    WorkerOutput,
    _artifacts_from_trace,
    _tool_receipts_from_trace,
    apply_assigned_lot_contract,
    assigned_off_lot_retry_instruction,
    assigned_webfetch_permission_rules,
    classify_assigned_fetch,
    require_assigned_fetches,
)
from tests.test_batches_lots import _batches_roster, _controller
from tests.test_dynamic_controller import artifact, claim, output, source
from tests.test_runtime_contract_policy import frozen_invocation, invocation as web_invocation


ASSIGNED = "https://registry.example/v0/servers?search=research"
ASSIGNED_SIBLING = "https://registry.example/v0/servers?search=search"
PAGINATED = (
    "https://registry.example/v0/servers?search=research"
    "&cursor=io.github.example/research:1.0.0"
)
OFF_LOT = "https://www.fodda.example/docs"
IN_LOT_QUOTE = "INLOT registry row names the research server."
OFF_LOT_QUOTE = "OFFLOT secret must not become a claim."


def _lot_envelope(
    *,
    assigned_url: str = ASSIGNED,
    extra_url: str | None = OFF_LOT,
    extra_quote: str = OFF_LOT_QUOTE,
    in_lot_quote: str = IN_LOT_QUOTE,
) -> dict[str, Any]:
    sources = [
        source(
            "lot-page",
            assigned_url,
            kind="material",
            authority="primary_publisher",
            access_state="retrieved",
        )
    ]
    artifacts = [artifact("lot-page", assigned_url, in_lot_quote)]
    claims = [claim("lot-claim", "lot-page", in_lot_quote, in_lot_quote)]
    if extra_url is not None:
        sources.append(
            source(
                "off-page",
                extra_url,
                kind="material",
                authority="primary_publisher",
                access_state="retrieved",
            )
        )
        artifacts.append(artifact("off-page", extra_url, extra_quote))
        claims.append(claim("off-claim", "off-page", extra_quote, extra_quote))
    return {
        "output": output(sources=sources, claims=claims),
        "artifacts": artifacts,
        "num_turns": 2,
    }


def test_classify_pagination_of_assigned_url_is_in_lot() -> None:
    assert classify_assigned_fetch(ASSIGNED, (ASSIGNED,)) == "in_lot"
    assert classify_assigned_fetch(PAGINATED, (ASSIGNED,)) == "pagination"
    assert classify_assigned_fetch(OFF_LOT, (ASSIGNED,)) == "off_lot"
    assert (
        classify_assigned_fetch(
            "https://registry.example/v0/servers?search=research&utm=1",
            (ASSIGNED,),
        )
        == "off_lot"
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


def _assigned_invocation(
    tmp_path: Path, assigned_urls: tuple[str, ...]
) -> ProviderInvocation:
    return ProviderInvocation(
        run_id="run-assigned",
        attempt_id="attempt:assigned",
        session_id=str(uuid.uuid4()),
        branch={"branch_id": "branch:lot-a", "capability": "DISCOVERY"},
        request={"question": "Digest this lot.", "deliverable": "Notes."},
        tool_contract=TOOL_CONTRACT_ASSIGNED,
        assigned_urls=assigned_urls,
        trace_dir=tmp_path,
    )


def test_assigned_permission_rules_come_from_lot_hosts() -> None:
    allows, denies = assigned_webfetch_permission_rules((ASSIGNED, ASSIGNED_SIBLING))
    assert allows == ("WebFetch(domain:registry.example)",)
    assert denies == ("WebFetch(*)",)
    allows, denies = assigned_webfetch_permission_rules(
        (ASSIGNED, "https://docs.other.example/readme")
    )
    assert allows == (
        "WebFetch(domain:registry.example)",
        "WebFetch(domain:docs.other.example)",
    )
    assert denies == ("WebFetch(*)",)


def test_assigned_command_allows_lot_hosts_and_denies_other_webfetch(
    tmp_path: Path,
) -> None:
    command = GrokCLIProvider().build_command(
        _assigned_invocation(tmp_path, (ASSIGNED,)),
        tmp_path / "prompt.md",
    )
    assert command[command.index("--tools") + 1] == "WebFetch"
    assert _allow_list(command) == ["WebFetch(domain:registry.example)"]
    assert _deny_list(command) == ["WebFetch(*)", PAPER_SEARCH_MCP_DENY_ALL]
    assert "WebSearch" not in command
    assert "XSearch" not in command


def test_none_and_web_commands_do_not_gain_assigned_host_rules(
    tmp_path: Path,
) -> None:
    none_command = GrokCLIProvider().build_command(
        frozen_invocation(tmp_path), tmp_path / "prompt.md"
    )
    assert "--allow" not in none_command
    assert "WebFetch(domain:" not in " ".join(none_command)
    web_command = GrokCLIProvider().build_command(
        web_invocation(tmp_path), tmp_path / "prompt.md"
    )
    assert "WebFetch(domain:" not in " ".join(web_command)
    assert "WebFetch(*)" not in _deny_list(web_command)


def test_denied_off_host_webfetch_is_not_counted_as_a_fetch() -> None:
    documents = [
        {
            "type": "tool_started",
            "tool_name": "WebFetch",
            "call_id": "call-in-lot",
            "arguments": {"url": ASSIGNED},
        },
        {
            "type": "tool_completed",
            "tool_name": "WebFetch",
            "call_id": "call-in-lot",
            "status": "completed",
            "outcome": "success",
            "result": {"content": IN_LOT_QUOTE, "url": ASSIGNED},
        },
        {
            "type": "tool_started",
            "tool_name": "WebFetch",
            "call_id": "call-off-host",
            "arguments": {"url": OFF_LOT},
        },
        {
            "type": "permission_resolved",
            "tool_name": "WebFetch",
            "call_id": "call-off-host",
            "decision": "deny",
        },
    ]
    receipts = _tool_receipts_from_trace(
        documents, paper_search_search_allowed=False
    )
    assert {row["call_id"] for row in receipts} == {"call-in-lot"}
    worker = WorkerOutput.from_mapping(
        output(
            sources=[
                source(
                    "lot-page",
                    ASSIGNED,
                    kind="material",
                    authority="primary_publisher",
                    access_state="retrieved",
                )
            ],
            claims=[claim("lot-claim", "lot-page", IN_LOT_QUOTE, IN_LOT_QUOTE)],
        )
    )
    artifacts = tuple(
        _artifacts_from_trace(documents, worker, tool_receipts=receipts)
    )
    assert {item.url for item in artifacts} == {ASSIGNED}
    _, _, audit = apply_assigned_lot_contract(worker, artifacts, (ASSIGNED,))
    assert OFF_LOT not in audit["dropped_off_lot"]
    assert ASSIGNED in audit["kept_in_lot"]


def test_omitted_webfetch_url_still_fails_closed() -> None:
    with pytest.raises(ProviderError) as failure:
        require_assigned_fetches(
            ({"tool_name": "WebFetch", "url": ""},),
            assigned_urls=(ASSIGNED,),
        )
    assert failure.value.code == "TRACE_ASSIGNED_URL_VIOLATION"


def test_apply_keeps_pagination_of_assigned_url() -> None:
    envelope = _lot_envelope(extra_url=PAGINATED, extra_quote="next registry page")
    output_value, artifacts, audit = apply_assigned_lot_contract(
        WorkerOutput.from_mapping(envelope["output"]),
        envelope["artifacts"],
        (ASSIGNED,),
    )
    urls = {item.url for item in artifacts}
    assert ASSIGNED in urls
    assert PAGINATED in urls
    source_urls = {row["url"] for row in output_value.sources}
    assert ASSIGNED in source_urls
    assert PAGINATED in source_urls
    claim_ids = {row["claim_id"] for row in output_value.claims}
    assert "lot-claim" in claim_ids
    assert "off-claim" in claim_ids
    assert audit["dropped_off_lot"] == []
    assert any(row["url"] == PAGINATED for row in audit["pagination_continuations"])
    assert ASSIGNED in audit["kept_in_lot"]


def test_apply_keeps_in_lot_source_without_matching_artifact() -> None:
    output_value, artifacts, audit = apply_assigned_lot_contract(
        WorkerOutput.from_mapping(
            output(
                sources=[
                    source(
                        "lot-page",
                        ASSIGNED,
                        kind="material",
                        authority="primary_publisher",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("lot-claim", "lot-page", IN_LOT_QUOTE, IN_LOT_QUOTE)],
            )
        ),
        (),
        (ASSIGNED,),
    )
    assert artifacts == ()
    assert {row["url"] for row in output_value.sources} == {ASSIGNED}
    assert ASSIGNED in audit["kept_in_lot"]
    assert audit["dropped_off_lot"] == []


def test_apply_records_and_drops_cross_host_fetch() -> None:
    envelope = _lot_envelope()
    output_value, artifacts, audit = apply_assigned_lot_contract(
        WorkerOutput.from_mapping(envelope["output"]),
        envelope["artifacts"],
        (ASSIGNED,),
    )
    assert [item.url for item in artifacts] == [ASSIGNED]
    assert all(row["url"] != OFF_LOT for row in output_value.sources)
    assert all(row["claim_id"] != "off-claim" for row in output_value.claims)
    assert all(OFF_LOT_QUOTE not in row["text"] for row in output_value.claims)
    assert OFF_LOT in audit["dropped_off_lot"]
    assert ASSIGNED in audit["kept_in_lot"]
    causes = [row["cause"] for row in output_value.gaps]
    assert any(OFF_LOT in cause for cause in causes)


def _batches_request() -> dict[str, Any]:
    return {
        "question": "Digest the assigned registry page.",
        "deliverable": "Notes from the assigned page.",
        "mode": "BATCHES",
        "seed_urls": [ASSIGNED, ASSIGNED_SIBLING],
        "lots": [
            {"lot_id": "eval_research", "seed_urls": [ASSIGNED]},
            {"lot_id": "eval_search", "seed_urls": [ASSIGNED_SIBLING]},
        ],
    }


def _sibling_envelope() -> dict[str, Any]:
    return _lot_envelope(assigned_url=ASSIGNED_SIBLING, extra_url=None, in_lot_quote="sibling lot page")


def test_assigned_in_lot_plus_off_lot_fetch_merges() -> None:
    roster, tracer = _batches_roster("eval_research", "eval_search")
    calls: dict[str, int] = {}

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        calls[branch_id] = calls.get(branch_id, 0) + 1
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[
                    claim("synthesis", None, "The assigned lot delivered in-lot evidence.", None)
                ]
            )
        assert invocation.tool_contract == "ASSIGNED"
        assert invocation.incomplete_retry is False
        if invocation.assigned_urls == (ASSIGNED,):
            return _lot_envelope()
        return _sibling_envelope()

    result = _controller(ScriptedProvider(worker), tracer).execute(
        _batches_request(),
        "run-262-in-lot-plus-off-lot",
        roster=roster,
    )

    assert result.state == "COMPLETED"
    lens = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:eval_research"
    )
    assert lens.status == "MERGED"
    assert calls["branch:roster:eval_research"] == 1
    assert not any(
        str(row.get("url") or "") == OFF_LOT for row in result.sources
    )
    assert not any(OFF_LOT_QUOTE in str(row.get("text") or "") for row in result.claims)
    assert any(IN_LOT_QUOTE in str(row.get("text") or "") for row in result.claims)
    audit = None
    for attempt in result.attempts:
        if attempt.branch_id != "branch:roster:eval_research":
            continue
        receipt = attempt.receipt or {}
        if isinstance(receipt, dict) and receipt.get("assigned_fetch_audit"):
            audit = receipt["assigned_fetch_audit"]
    assert audit is not None
    assert OFF_LOT in audit["dropped_off_lot"]
    assert ASSIGNED in audit["kept_in_lot"]


def test_assigned_pagination_merges_and_is_recorded_on_receipt() -> None:
    roster, tracer = _batches_roster("eval_research", "eval_search")

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        if str(invocation.branch["branch_id"]) == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[claim("synthesis", None, "Pagination stayed in the lot.", None)]
            )
        if invocation.assigned_urls == (ASSIGNED,):
            return _lot_envelope(
                extra_url=PAGINATED,
                extra_quote="next registry page of the assigned search",
            )
        return _sibling_envelope()

    result = _controller(ScriptedProvider(worker), tracer).execute(
        _batches_request(),
        "run-262-pagination",
        roster=roster,
    )

    assert result.state == "COMPLETED"
    lens = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:eval_research"
    )
    assert lens.status == "MERGED"
    source_urls = {str(row.get("url") or "") for row in result.sources}
    assert ASSIGNED in source_urls
    assert PAGINATED in source_urls
    audit = next(
        (attempt.receipt or {}).get("assigned_fetch_audit")
        for attempt in result.attempts
        if attempt.branch_id == "branch:roster:eval_research"
        and isinstance(attempt.receipt, dict)
        and attempt.receipt.get("assigned_fetch_audit")
    )
    assert any(row["url"] == PAGINATED for row in audit["pagination_continuations"])
    assert audit["dropped_off_lot"] == []


def test_off_lot_only_retries_naming_offending_and_assigned_urls() -> None:
    roster, tracer = _batches_roster("eval_research", "eval_search")
    retry_text: list[str] = []

    def worker(invocation: ProviderInvocation) -> dict[str, Any]:
        branch_id = str(invocation.branch["branch_id"])
        if branch_id == BATCHES_SYNTHESIS_BRANCH_ID:
            return output(
                claims=[claim("synthesis", None, "Retry fetched the assigned page.", None)]
            )
        if invocation.assigned_urls == (ASSIGNED_SIBLING,):
            return _sibling_envelope()
        if not invocation.incomplete_retry:
            return {
                "output": output(
                    sources=[
                        source(
                            "off-page",
                            OFF_LOT,
                            kind="material",
                            authority="primary_publisher",
                            access_state="retrieved",
                        )
                    ],
                    claims=[claim("off-claim", "off-page", OFF_LOT_QUOTE, OFF_LOT_QUOTE)],
                ),
                "artifacts": [artifact("off-page", OFF_LOT, OFF_LOT_QUOTE)],
                "num_turns": 2,
            }
        retry_text.append(str(invocation.retry_instruction or ""))
        return {
            "output": output(
                sources=[
                    source(
                        "lot-page",
                        ASSIGNED,
                        kind="material",
                        authority="primary_publisher",
                        access_state="retrieved",
                    )
                ],
                claims=[claim("lot-claim", "lot-page", IN_LOT_QUOTE, IN_LOT_QUOTE)],
            ),
            "artifacts": [artifact("lot-page", ASSIGNED, IN_LOT_QUOTE)],
            "num_turns": 2,
        }

    result = _controller(ScriptedProvider(worker), tracer).execute(
        _batches_request(),
        "run-262-off-lot-retry",
        roster=roster,
    )

    assert result.state == "COMPLETED"
    lens = next(
        branch
        for branch in result.branches
        if branch.branch_id == "branch:roster:eval_research"
    )
    assert lens.status == "MERGED"
    assert retry_text
    expected = assigned_off_lot_retry_instruction((OFF_LOT,), (ASSIGNED,))
    assert retry_text[0] == expected
    assert OFF_LOT in retry_text[0]
    assert ASSIGNED in retry_text[0]
    assert not any(OFF_LOT_QUOTE in str(row.get("text") or "") for row in result.claims)
