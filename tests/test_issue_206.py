"""Issue #206: Grok search_tool is tool discovery, not an MCP call.

BATCHES run rs_01M3YVSK71H2PP3V2KKNB2ZSCN, attempt
attempt-b9b9cf4d0ed8ba3767d39ad2, contract ASSIGNED. The trace has web_fetch
calls plus search_tool calls. search_tool matches the paper-search allow
prefix search_, so the lens was rejected as a blocked MCP call and its
evidence was discarded. The message did not name the tool.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from research_swarm.provider import (
    ProviderError,
    _tool_names_from_trace,
    _tool_receipts_from_trace,
)

_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "issue206_assigned_search_tool.json"
)
_CATALOG_TOOL = "paper-search-mcp__download_biorxiv"


def _payload() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text(encoding="utf-8"))


def _documents() -> list[dict[str, Any]]:
    return list(_payload()["documents"])


def test_assigned_trace_keeps_web_fetch_and_ignores_search_tool() -> None:
    payload = _payload()
    documents = payload["documents"]
    assert payload["source_run"] == "rs_01M3YVSK71H2PP3V2KKNB2ZSCN"
    assert _CATALOG_TOOL in json.dumps(documents)
    # ASSIGNED and NONE pass paper_search_search_allowed=False. WEB passes True.
    for allowed in (False, True):
        names = _tool_names_from_trace(
            documents, paper_search_search_allowed=allowed
        )
        assert names == {"WebFetch"}
        receipts = _tool_receipts_from_trace(
            documents, paper_search_search_allowed=allowed
        )
        assert {row["tool_name"] for row in receipts} == {"WebFetch"}
        assert payload["search_tool_call_id"] not in {
            row["call_id"] for row in receipts
        }
        assert payload["web_fetch_call_id"] in {row["call_id"] for row in receipts}


@pytest.mark.parametrize(
    "tool_name",
    (
        f"mcp__{_CATALOG_TOOL}",
        _CATALOG_TOOL,
    ),
)
def test_real_mcp_call_still_fails_and_names_the_tool(tool_name: str) -> None:
    documents = _documents() + [
        {"type": "tool_started", "tool_name": tool_name},
    ]
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents, paper_search_search_allowed=False)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"
    assert tool_name in captured.value.message
