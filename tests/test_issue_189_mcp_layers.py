"""Issue #189 PR 1: two MCP tool layers, preset-first instructions, surface size."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.client_catalog import ClientCatalog
from research_swarm.mcp_server import create_server
from research_swarm.service import ResearchService
from research_swarm.team_presets import preset_content_sha256
from scripts.measure_mcp_surface import measure
from tests.test_cli_mcp import FakeService

REPO = Path(__file__).resolve().parents[1]
README = REPO / "README.md"
# 8 KB in the issue's own arithmetic: ≈ 2 000 tokens, 4 bytes each.
SURFACE_LIMIT_BYTES = 8000
INSTRUCTION_LIMIT_CHARS = 500
DESCRIPTION_LIMIT_CHARS = 400

DEFAULT_TOOLS = {
    "list_presets",
    "get_preset",
    "list_templates",
    "get_template",
    "start_research",
    "get_research",
    "provide_research_input",
    "resume_research",
    "continue_research",
    "verify_run",
    "cancel_research",
}
ADVANCED_TOOLS = DEFAULT_TOOLS | {
    "capabilities",
    "list_profiles",
    "get_profile",
    "get_profile_template",
    "create_profile",
    "adapt_profile",
    "list_panels",
    "get_panel",
    "create_panel",
    "adapt_panel",
    "resolve_roster",
    "list_runs",
    "search_evidence",
    "list_artifacts",
    "read_artifact",
    "save_template",
}


def _names(advanced: bool) -> set[str]:
    server = create_server(service=FakeService(), advanced=advanced)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    return {tool.name for tool in tools}


def _service(tmp_path: Path) -> ResearchService:
    root = tmp_path / "archive"
    return ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )


def test_default_mcp_exposes_exactly_the_first_contact_tools() -> None:
    assert _names(False) == DEFAULT_TOOLS
    assert len(DEFAULT_TOOLS) == 11


def test_advanced_mcp_exposes_the_full_tool_set() -> None:
    assert _names(True) == ADVANCED_TOOLS
    assert len(ADVANCED_TOOLS) == 27


def test_instructions_are_preset_first_and_within_500_characters() -> None:
    server = create_server(service=FakeService())  # type: ignore[arg-type]
    text = server.instructions or ""
    assert len(text) <= INSTRUCTION_LIMIT_CHARS
    assert "start_research(request, idempotency_key, preset=" in text
    assert "WAITING_FOR_INPUT" in text
    assert "provide_research_input" in text
    assert "resume_research" in text
    assert "verify_run" in text
    assert "--advanced" in text
    for token in (
        "owner_stated",
        "inferred_by_client",
        "derived_from_session",
        "source_ref",
    ):
        assert token in text
    assert text.count("owner_context") == 1


def test_start_and_resolve_descriptions_point_at_the_operating_model() -> None:
    server = create_server(service=FakeService(), advanced=True)  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    for name in ("start_research", "resolve_roster"):
        description = by_name[name].description or ""
        assert len(description) <= DESCRIPTION_LIMIT_CHARS
        assert "docs/operating-model.md" in description
    resolve = by_name["resolve_roster"].description or ""
    assert "profile_content_sha256" in resolve
    assert "ROSTER_FOCUS_REQUIRED" in resolve


def test_default_stdio_surface_stays_within_8kb() -> None:
    measured = measure(advanced=False)
    assert measured["tool_names"] == sorted(DEFAULT_TOOLS)
    assert measured["instructions_chars"] <= INSTRUCTION_LIMIT_CHARS
    assert measured["total_bytes"] <= SURFACE_LIMIT_BYTES


def test_advanced_stdio_surface_lists_every_tool() -> None:
    measured = measure(advanced=True)
    assert measured["tool_names"] == sorted(ADVANCED_TOOLS)


def test_measure_script_prints_the_default_surface() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "measure_mcp_surface.py")],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["tool_count"] == 11
    assert payload["total_bytes"] <= SURFACE_LIMIT_BYTES
    assert payload["approx_tokens"] == payload["total_bytes"] // 4


def test_capabilities_names_the_advanced_flag_and_use_when(tmp_path: Path) -> None:
    caps = _service(tmp_path).capabilities()
    assert caps["mcp_advanced_flag"] == "--advanced"
    use_when = caps["team_presets"]["use_when"]["everyday-decision"]
    assert use_when == " ".join(use_when.split())
    assert "\n" not in use_when
    assert len(use_when) <= 200


def test_list_presets_use_when_is_outside_the_content_hash() -> None:
    catalog = ClientCatalog(Path("unused-archive-does-not-need-to-exist"))
    listed = catalog.list_presets()
    row = next(item for item in listed["presets"] if item["preset_id"] == "everyday-decision")
    assert row["use_when"] == " ".join(row["use_when"].split())
    fetched = catalog.get_preset("everyday-decision")["preset"]
    assert "use_when" not in fetched
    body = dict(row)
    body.pop("use_when")
    assert body["content_sha256"] == preset_content_sha256(body)
    assert fetched["content_sha256"] == body["content_sha256"]


def test_mcp_help_names_the_advanced_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["mcp", "--help"])
    assert caught.value.code == 0
    assert "--advanced" in capsys.readouterr().out


def test_readme_quickstart_leads_with_the_preset_call() -> None:
    text = README.read_text(encoding="utf-8")
    quick = text.split("## Quickstart (MCP, 10 minutes)", 1)[1].split("\n## ", 1)[0]
    assert "preset=" in quick
    assert quick.index("preset=") < quick.index("uv tool install")
    assert "get_profile_template" not in quick
    advanced = text.split("## Advanced roster authoring", 1)[1].split("\n## ", 1)[0]
    assert "--advanced" in advanced
    assert "resolve_roster" in advanced
    assert "get_profile_template" in advanced
    mcp = text.split("## MCP\n", 1)[1].split("\n## ", 1)[0]
    assert "get_profile_template → create_profile → resolve_roster" not in mcp
    assert "list_presets" in mcp
    assert "--advanced" in mcp
