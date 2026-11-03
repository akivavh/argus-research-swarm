"""PyPI package metadata and the MCP registry server file. Refs #186."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from scripts.validate_server_json import validate_server_json

REPO = Path(__file__).resolve().parents[1]
README = REPO / "README.md"
SERVER = REPO / "server.json"
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"
SCHEMA_ID = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
MCP_NAME = "io.github.akivavh/argus-research-swarm"
OVERRIDE_ENV = (
    "RESEARCH_SWARM_GROK_ISOLATION_ROOT",
    "RESEARCH_SWARM_GROK_AUTH_PATH",
)


def _project() -> dict:
    return tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def _install_section() -> str:
    text = README.read_text(encoding="utf-8")
    return text.split("## Install\n", 1)[1].split("\n## ", 1)[0]


def test_readme_carries_the_registry_name_and_pypi_install_first() -> None:
    text = README.read_text(encoding="utf-8")
    assert text.startswith(f"<!-- mcp-name: {MCP_NAME} -->\n")
    name = _project()["name"]
    assert name == "research-swarm"
    assert _project()["readme"] == "README.md"
    section = _install_section()
    pypi_line = f"uv tool install {name}"
    assert "available after the first release" in section
    assert section.index("available after the first release") < section.index(pypi_line)
    assert section.index(pypi_line) < section.index("uv sync")
    assert section.index(pypi_line) < section.index("uv tool install .")


def test_server_json_matches_the_registry_schema_and_optional_env() -> None:
    errors = validate_server_json()
    assert errors == []
    document = json.loads(SERVER.read_text(encoding="utf-8"))
    project = _project()
    assert document["$schema"] == SCHEMA_ID
    assert document["name"] == MCP_NAME
    assert document["version"] == project["version"]
    assert len(document["description"]) <= 100
    package = document["packages"][0]
    assert "environment_variables" not in package
    assert package["registryType"] == "pypi"
    assert package["registryBaseUrl"] == "https://pypi.org"
    assert package["identifier"] == project["name"]
    assert package["version"] == project["version"]
    assert package["transport"] == {"type": "stdio"}
    arguments = package["packageArguments"]
    assert arguments[0]["type"] == "positional"
    assert arguments[0]["value"] == "mcp"
    declared = {item["name"]: item for item in package["environmentVariables"]}
    assert tuple(declared) == OVERRIDE_ENV
    for name in OVERRIDE_ENV:
        item = declared[name]
        assert isinstance(item["description"], str) and item["description"].strip()
        assert item["isRequired"] is False


def test_release_workflow_publishes_with_trusted_publishing() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "\non:\n  push:\n    tags:\n      - \"v*\"\n" in text
    assert "uv build" in text
    assert "pypa/gh-action-pypi-publish@dc37677b2e1c63e2034f94d8a5b11f265b73ba33" in text
    assert "id-token: write" in text
    assert "name: pypi" in text
    assert "secrets." not in text
    assert "password:" not in text
    assert "PYPI_API_TOKEN" not in text
