"""MCP clients find Argus under the config key argus."""

from __future__ import annotations

from pathlib import Path

from research_swarm.mcp_server import create_server
from scripts.measure_mcp_surface import measure
from tests.test_cli_mcp import FakeService

REPO = Path(__file__).resolve().parents[1]


def _mcp_blocks(*roots: Path) -> list[str]:
    blocks: list[str] = []
    for root in roots:
        files = [root] if root.is_file() else sorted(root.rglob("*.md"))
        for path in files:
            parts = path.read_text(encoding="utf-8").split("```")
            for index, part in enumerate(parts):
                if index % 2 == 0 or "mcpServers" not in part:
                    continue
                body = part.split("\n", 1)[1] if "\n" in part else ""
                blocks.append(body)
    return blocks


def test_initialize_names_argus_and_keeps_the_package_name() -> None:
    server = create_server(service=FakeService())  # type: ignore[arg-type]
    options = server._lowlevel_server.create_initialization_options()
    assert options.server_name == "research-swarm"
    assert options.title == "Argus Research Swarm"
    assert "Argus" in (options.title or "")
    text = options.instructions or ""
    assert text.startswith("Argus (research-swarm)")
    assert "Argus" in text
    measured = measure(advanced=False)
    assert measured["total_bytes"] <= 8000


def test_readme_and_docs_register_the_server_as_argus() -> None:
    blocks = _mcp_blocks(REPO / "README.md", REPO / "docs")
    assert len(blocks) >= 2
    for body in blocks:
        assert '"argus"' in body
        assert '"research-swarm":' not in body
        assert '"command": "research-swarm"' in body
