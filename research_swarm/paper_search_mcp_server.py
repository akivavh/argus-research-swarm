"""Stdio launcher for paper-search-mcp with Sci-Hub physically disabled.

paper-search-mcp 0.1.4 does ``from mcp.server.fastmcp import FastMCP``
(the mcp 1.x path). This runtime pins ``mcp==2.0.0``, which has no that
submodule. Standalone ``fastmcp`` 2.14 still imports ``McpError`` from
mcp 1.x and cannot load here. The launcher aliases ``FastMCP`` to
``mcp.server.mcpserver.MCPServer``, which has the same ``tool()`` /
``run(transport='stdio')`` surface the vendor server uses.

Sci-Hub stays off even if a worker names ``download_scihub`` or
``download_with_fallback(..., use_scihub=True)``: the fetcher method raises.
The env gate is defense in depth, not the only control.
"""

from __future__ import annotations

import os
import sys
import types

_SCI_HUB_OFF = frozenset({"", "0", "false", "off", "no"})
_SCI_HUB_DISABLED = "Sci-Hub is disabled for this research-swarm runtime"


def require_sci_hub_off() -> None:
    raw = os.environ.get("PAPER_SEARCH_MCP_SCI_HUB", "")
    if raw.strip().casefold() not in _SCI_HUB_OFF:
        raise SystemExit(
            "paper-search-mcp: Sci-Hub is disabled for this research-swarm runtime"
        )
    os.environ["PAPER_SEARCH_MCP_SCI_HUB"] = "0"


def install_fastmcp_shim() -> None:
    """Make ``from mcp.server.fastmcp import FastMCP`` resolve to mcp 2.0 MCPServer."""

    from mcp.server.mcpserver import MCPServer

    shim = types.ModuleType("mcp.server.fastmcp")
    shim.FastMCP = MCPServer
    sys.modules["mcp.server.fastmcp"] = shim
    mcp_server = sys.modules.get("mcp.server")
    if mcp_server is not None:
        setattr(mcp_server, "fastmcp", shim)


def _blocked_sci_hub_download(self, identifier: str) -> None:
    raise RuntimeError(_SCI_HUB_DISABLED)


def disable_sci_hub_fetchers() -> None:
    from paper_search_mcp.academic_platforms import sci_hub as sci_hub_mod

    sci_hub_mod.SciHubFetcher.download_pdf = _blocked_sci_hub_download
    server = sys.modules.get("paper_search_mcp.server")
    if server is not None and hasattr(server, "SciHubFetcher"):
        server.SciHubFetcher.download_pdf = _blocked_sci_hub_download


def main() -> None:
    require_sci_hub_off()
    install_fastmcp_shim()
    from paper_search_mcp.server import main as vendor_main

    disable_sci_hub_fetchers()
    vendor_main()


if __name__ == "__main__":
    main()
