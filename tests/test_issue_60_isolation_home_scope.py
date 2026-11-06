"""A fixed operator isolation base must support per-run TEAM board configs."""
from pathlib import Path
import tomllib

import pytest

from research_swarm import provider as provider_module
from research_swarm.grok_isolation import prepare_isolated_grok
from research_swarm.provider import GrokCLIProvider
from tests.test_grok_isolation import FIXTURE_BINARY, fixture_pin


def providers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    binary = tmp_path / "fixture.exe"
    binary.write_bytes(FIXTURE_BINARY)
    auth = tmp_path / "auth.json"
    auth.write_text("unused fixture auth", encoding="utf-8")
    base = tmp_path / "operator-home"
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(base))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(auth))

    def prepare(**kwargs):
        return prepare_isolated_grok(**{**kwargs, "binary_pin": fixture_pin()})

    def forbidden(*args, **kwargs):
        raise AssertionError("Preparing homes must not launch a provider")

    monkeypatch.setattr(provider_module, "prepare_isolated_grok", prepare)

    def make(name, board=None):
        provider = GrokCLIProvider(executable=str(binary), cwd=tmp_path / name,
                                   team_board_path=board, runner=forbidden,
                                   catalog_runner=forbidden)
        context = provider._ensure_isolation_context()
        assert context is not None
        return context

    return base.resolve(), make


def test_team_home_does_not_overwrite_existing_panel_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, make = providers(tmp_path, monkeypatch)
    panel = make("panel")
    original = (panel.home / "config.toml").read_bytes()

    team = make("team", tmp_path / "run-a/runtime/team-board.v1.jsonl")

    assert panel.home == base
    assert team.home != panel.home and team.home.is_relative_to(base)
    assert (panel.home / "config.toml").read_bytes() == original
    assert panel.allowlisted_mcp_servers == ("paper-search-mcp",)
    assert team.allowlisted_mcp_servers == ("paper-search-mcp", "team-board")


def test_each_team_board_has_an_immutable_reusable_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base, make = providers(tmp_path, monkeypatch)
    first_board = tmp_path / "run-a/runtime/team-board.v1.jsonl"
    second_board = tmp_path / "run-b/runtime/team-board.v1.jsonl"
    first = make("first", first_board)
    original = (first.home / "config.toml").read_bytes()

    second = make("second", second_board)
    repeated = make("first-again", first_board)

    assert first.home != second.home
    assert first.home.is_relative_to(base) and second.home.is_relative_to(base)
    assert repeated.home == first.home
    assert (first.home / "config.toml").read_bytes() == original
    assert repeated.config_sha256 == first.config_sha256
    config = tomllib.loads((second.home / "config.toml").read_text(encoding="utf-8"))
    assert config["mcp_servers"]["team-board"]["env"]["TEAM_BOARD_PATH"] == str(second_board.resolve())
