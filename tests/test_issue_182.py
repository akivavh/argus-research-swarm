"""Issue #182: a preset is not the TEAM topology, and the modes table says where each mode is reached."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from research_swarm.catalog import Catalog
from research_swarm.cli import main
from research_swarm.mcp_server import create_server
from research_swarm.service import ResearchService
from research_swarm.team_presets import TEAM_PRESET_SCHEMA
from tests.test_cli_mcp import FakeService

REPO = Path(__file__).resolve().parents[1]
README = REPO / "README.md"
OPERATING_MODEL = REPO / "docs" / "operating-model.md"
EVERYDAY_SHA256 = "db9c854a0ebb76232e72c8dddcec8a7806e05f60baec3d6e18a41ae29ad7430c"
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z])")


def _section(text: str, heading: str) -> str:
    return text.split(heading, 1)[1].split("\n## ", 1)[0]


def _paragraphs(section: str) -> list[str]:
    return [part.strip() for part in section.split("\n\n") if part.strip()]


def _sentences(paragraph: str) -> list[str]:
    flat = " ".join(paragraph.split())
    return [part for part in _SENTENCE_BREAK.split(flat) if part.strip()]


def test_docs_state_preset_is_not_the_team_topology() -> None:
    for path, heading in (
        (README, "## Team presets"),
        (OPERATING_MODEL, "## Team presets"),
    ):
        section = _section(path.read_text(encoding="utf-8"), heading)
        intro = _paragraphs(section)[0]
        sentences = _sentences(intro)
        assert len(sentences) == 1, sentences
        sentence = sentences[0]
        assert "frozen roster" in sentence
        assert "request skeleton" in sentence
        assert "PANEL" in sentence
        assert "team-preset.v1" in sentence
        assert re.search(r"\bTEAM\b", sentence)
        assert "unrelated" in sentence
        assert "#60" in sentence


def test_start_and_presets_help_say_preset(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["start", "--help"])
    assert caught.value.code == 0
    start_help = capsys.readouterr().out
    preset_line = next(line for line in start_help.splitlines() if line.strip().startswith("--preset"))
    assert "team-preset id" not in preset_line
    assert "preset id" in preset_line

    with pytest.raises(SystemExit) as caught:
        main(["estimate", "--help"])
    assert caught.value.code == 0
    estimate_help = capsys.readouterr().out
    estimate_line = next(
        line for line in estimate_help.splitlines() if line.strip().startswith("--preset")
    )
    assert "team-preset id" not in estimate_line
    assert "preset id" in estimate_line

    with pytest.raises(SystemExit) as caught:
        main(["--help"])
    assert caught.value.code == 0
    root_help = capsys.readouterr().out
    preset_lines = [line for line in root_help.splitlines() if "preset" in line.casefold()]
    assert preset_lines
    assert all("team-preset id" not in line for line in preset_lines)
    assert all("team preset" not in line.casefold() for line in preset_lines)

    for argv in (["presets", "--help"], ["presets", "list", "--help"], ["presets", "show", "--help"]):
        with pytest.raises(SystemExit) as caught:
            main(argv)
        assert caught.value.code == 0
        text = capsys.readouterr().out
        assert "team-preset id" not in text
        assert "preset" in text.casefold()


def test_presets_list_and_show_keep_schema_name_and_hash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert TEAM_PRESET_SCHEMA == "team-preset.v1"
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="cli",
        catalog=Catalog(root),
        launcher=lambda _: None,
    )
    assert main(["--root", str(root), "presets", "list"], service=service) == 0
    listed = json.loads(capsys.readouterr().out)
    row = next(item for item in listed["presets"] if item["preset_id"] == "everyday-decision")
    assert row["schema_version"] == "team-preset.v1"
    assert row["content_sha256"] == EVERYDAY_SHA256
    assert "team-preset id" not in json.dumps(listed)

    assert main(["--root", str(root), "presets", "show", "everyday-decision"], service=service) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["preset"]["schema_version"] == "team-preset.v1"
    assert shown["preset"]["content_sha256"] == EVERYDAY_SHA256
    assert "team-preset id" not in json.dumps(shown)


def test_mcp_preset_tools_say_preset() -> None:
    server = create_server(service=FakeService())  # type: ignore[arg-type]
    tools = asyncio.run(server.list_tools())
    by_name = {tool.name: tool for tool in tools}
    for name in ("list_presets", "get_preset", "start_research"):
        description = by_name[name].description or ""
        assert "team-preset id" not in description
        assert "team preset" not in description.casefold()
        assert "preset" in description.casefold()


def test_modes_table_names_reachability_and_required_lots() -> None:
    section = _section(README.read_text(encoding="utf-8"), "## What the runtime does")
    prose = "\n".join(
        line for line in section.splitlines() if not line.strip().startswith("![")
    )
    assert "Verify the decided" not in section
    assert "poster" in prose.casefold()
    assert "Argus Panoptes" in prose

    rows = [line for line in section.splitlines() if line.startswith("|")]
    header = rows[0]
    assert "Reachable from" in header
    batches = next(line for line in rows if "BATCHES" in line)
    assert "LOTS_REQUIRED" in batches
    assert "#181" in batches
    assert "MCP" in batches and "CLI" in batches
    auto = next(line for line in rows if "AUTO" in line)
    assert "Python API" in auto
    for mode in ("SINGLE", "PANEL"):
        row = next(line for line in rows if f"**{mode}**" in line)
        assert "MCP" in row and "CLI" in row and "Python API" in row

    table_end = section.rfind(rows[-1])
    after = section[table_end + len(rows[-1]) :]
    paragraph = _paragraphs(after)[0]
    assert len(_sentences(paragraph)) <= 2
    assert "MCP" in paragraph and "CLI" in paragraph
    assert "operating-model.md" in paragraph
