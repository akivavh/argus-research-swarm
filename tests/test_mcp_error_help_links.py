"""Every emitted MCP error-help link resolves to a checked-in heading."""

from pathlib import Path
import re

import pytest

from research_swarm.mcp_readiness import MCP_FAILURE_CODES
from research_swarm.service import _build_issue_packet_markdown


@pytest.mark.parametrize("code", sorted(MCP_FAILURE_CODES))
def test_generated_mcp_packet_help_link_has_a_troubleshooting_destination(code):
    packet = _build_issue_packet_markdown("rs_mcp_help_fixture", [{
        "code": code, "branch_id": "branch:fixture", "attempt_id": "attempt:fixture",
        "message": "Native MCP proof failed.",
    }])
    anchors = re.findall(r"\.\./docs/TROUBLESHOOTING\.md#([a-z0-9_-]+)", packet)
    documentation = (Path(__file__).resolve().parents[1] / "docs/TROUBLESHOOTING.md").read_text(encoding="utf-8")
    headings = re.findall(r"^#{1,6}\s+(.+)$", documentation, re.MULTILINE)
    slugs = {re.sub(r"[^\w\s-]", "", text.lower()).strip().replace(" ", "-")
             for text in headings}

    assert anchors == [code.lower()]
    assert set(anchors) <= slugs, f"Missing generated MCP help destination: {anchors}"
