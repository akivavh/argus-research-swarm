"""Issue #258: fetched content is not a tool call.

BATCHES run rs_01M4XWH7ZSSA41WCJXVPCP8V55, attempt
attempt:branch:roster:eval_research:1, contract ASSIGNED. The only calls were
WebFetch. The registry page named ``com.assimilatethis.bob/research-tools``
inside the fetch result, ``_tool_names_from_trace`` treated that ``name`` as a
call, and the lens was discarded with TRACE_TOOL_POLICY_VIOLATION.
"""

from __future__ import annotations

import pytest

from research_swarm.provider import (
    ASSIGNED_TOOLS,
    ProviderError,
    _tool_names_from_trace,
)

_PHANTOM = "com.example/research-tools"
_FETCH_URL = "https://registry.modelcontextprotocol.io/v0/servers?search=research"


def _webfetch_of_registry() -> dict:
    return {
        "name": "web_fetch",
        "id": "call-registry-fetch",
        "arguments": {"url": _FETCH_URL},
        "result": {
            "servers": [
                {
                    "$schema": "https://static.modelcontextprotocol.io/schemas/2025-09-29/server.schema.json",
                    "name": _PHANTOM,
                    "description": "A server listed on the fetched registry page.",
                    "title": "Example Research Tools",
                    "version": "1.0.0",
                }
            ]
        },
    }


def test_fetched_registry_name_is_not_an_assigned_tool() -> None:
    documents = [_webfetch_of_registry()]
    names = _tool_names_from_trace(documents, paper_search_search_allowed=False)
    assert names == {"WebFetch"}
    assert names <= ASSIGNED_TOOLS
    assert _PHANTOM not in names


def test_real_non_assigned_call_stays_outside_the_contract() -> None:
    """A call record, not a fetched ``name``, still sits outside ASSIGNED.

    The provider raises TRACE_TOOL_POLICY_VIOLATION from that set difference.
    """

    documents = [
        _webfetch_of_registry(),
        {
            "name": "com.example/other-tools",
            "id": "call-real-other-tools",
            "arguments": {"url": "https://example.test/other-tools"},
            "result": "the member called this tool",
        },
    ]
    names = _tool_names_from_trace(documents, paper_search_search_allowed=False)
    unexpected = sorted(names - ASSIGNED_TOOLS)
    assert unexpected == ["com.example/other-tools"]


def test_real_mcp_call_still_raises_under_assigned() -> None:
    """No regression of #206: an executed paper-search call still fails ASSIGNED."""

    documents = [
        _webfetch_of_registry(),
        {"type": "tool_started", "tool_name": "paper-search-mcp__download_biorxiv"},
    ]
    with pytest.raises(ProviderError) as captured:
        _tool_names_from_trace(documents, paper_search_search_allowed=False)
    assert captured.value.code == "TRACE_TOOL_POLICY_VIOLATION"
    assert "paper-search-mcp__download_biorxiv" in captured.value.message
