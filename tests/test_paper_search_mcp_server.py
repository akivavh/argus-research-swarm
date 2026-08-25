from __future__ import annotations

import pytest

from research_swarm.paper_search_mcp_server import (
    disable_sci_hub_fetchers,
    install_fastmcp_shim,
    require_sci_hub_off,
)


def test_require_sci_hub_off_rejects_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPER_SEARCH_MCP_SCI_HUB", "1")
    with pytest.raises(SystemExit, match="Sci-Hub"):
        require_sci_hub_off()


def test_require_sci_hub_off_accepts_explicit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPER_SEARCH_MCP_SCI_HUB", "0")
    require_sci_hub_off()


def test_disable_sci_hub_fetchers_raises_before_any_download() -> None:
    install_fastmcp_shim()
    disable_sci_hub_fetchers()
    from paper_search_mcp.academic_platforms.sci_hub import SciHubFetcher

    with pytest.raises(RuntimeError, match="Sci-Hub is disabled"):
        SciHubFetcher.download_pdf(object(), "10.1000/xyz")


def test_fastmcp_shim_is_mcp_server_and_vendor_imports() -> None:
    from mcp.server.mcpserver import MCPServer

    install_fastmcp_shim()
    from paper_search_mcp.server import mcp as vendor_mcp

    assert vendor_mcp.__class__ is MCPServer
    assert vendor_mcp.name == "paper_search_server"
