from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from research_swarm.grok_isolation import (
    DEFAULT_UNPAYWALL_EMAIL,
    GrokBinaryPin,
    GrokIsolationError,
    preflight_grok_isolation,
    prepare_isolated_grok,
    verify_grok_binary,
)


FIXTURE_BINARY = b"sealed fixture executable"


def fixture_pin() -> GrokBinaryPin:
    return GrokBinaryPin(
        version="1.0.0",
        build="fixture-build",
        channel="stable",
        sha256=hashlib.sha256(FIXTURE_BINARY).hexdigest(),
    )


def compat_cells() -> list[dict[str, Any]]:
    return [
        {"vendor": vendor, "surface": surface, "enabled": False, "source": "env"}
        for vendor, surfaces in (
            (
                "cursor",
                ("skills", "rules", "agents", "mcps", "hooks", "sessions"),
            ),
            (
                "claude",
                ("skills", "rules", "agents", "mcps", "hooks", "sessions"),
            ),
            ("codex", ("sessions",)),
        )
        for surface in surfaces
    ]


def sterile_inspect(context) -> dict[str, Any]:
    # Grok 1.0.0 deliberately inventories disabled vendor content and has a
    # display-only plugin/hook defect.  The active registry fixture remains []
    # and is checked separately.
    return {
        "grokVersion": "1.0.0",
        "channel": "stable",
        "cwd": str(context.cwd),
        "projectRoot": None,
        "projectTrusted": True,
        "projectInstructions": [
            {
                "path": "redacted vendor instruction",
                "scope": "global",
                "fileType": "agents_md",
                "vendor": "claude",
                "disabled": True,
                "compatibilityStatus": "disabled",
            }
        ],
        "permissions": {
            "sources": [],
            "loaded": 0,
            "skipped": [],
            "mcpServerAllowlist": [],
            "marketplaceAllowlist": [],
            "managedSettingsExists": False,
            "managedSettingsActive": False,
        },
        "loginPolicy": {
            "disableApiKeyAuth": None,
            "forceLoginTeamUuid": None,
            "apiKeyAuthDisabled": False,
        },
        "hooks": [
            {
                "event": "(plugin)",
                "source": {"type": "plugin", "plugin_name": "display-only"},
            }
        ],
        "skills": [
            {
                "name": "disabled-vendor-skill",
                "source": {"type": "user"},
                "vendor": "claude",
                "disabled": True,
                "compatibilityStatus": "disabled",
            }
        ],
        "agents": [
            {"name": "general-purpose", "source": {"type": "builtin"}},
            {"name": "disabled-vendor-agent", "source": {"type": "user"}},
        ],
        "plugins": [
            {
                "name": "display-only",
                "scope": "user",
                "path": "redacted plugin path",
                "enabled": True,
                "provides": {"skills": 1, "agents": 0, "hooks": True, "mcpServers": 0},
            }
        ],
        "marketplaces": [],
        "mcpServers": [
            {
                "name": "paper-search-mcp",
                "transport": "stdio",
                "source": {"type": "configToml"},
                "disabled": False,
                "compatibilityStatus": "enabled",
            }
        ],
        "lspServers": [],
        "configSources": {
            "layers": [
                {"role": "user", "path": str(context.home / "config.toml")}
            ]
        },
        "externalCompat": {
            "remoteSettingsLoaded": False,
            "cells": compat_cells(),
        },
    }


class LocalPreflightRunner:
    def __init__(self, context, *, inspect=None, plugins=None, version=None) -> None:
        self.context = context
        self.inspect = inspect if inspect is not None else sterile_inspect(context)
        self.plugins = plugins if plugins is not None else []
        self.version = version or "grok 1.0.0 (fixture-build) [stable]\n"
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append((command, kwargs))
        if command[-1] == "--version":
            stdout = self.version
        elif "inspect" in command:
            stdout = json.dumps(self.inspect)
        elif "plugin" in command and "list" in command:
            stdout = json.dumps(self.plugins)
        else:  # pragma: no cover - catches an accidental provider command
            raise AssertionError(f"unexpected local preflight command: {command}")
        return subprocess.CompletedProcess(command, 0, stdout, "")


class MarketplaceInitRunner(LocalPreflightRunner):
    """Model the pinned Grok init migrations without network or inference."""

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        config_path = self.context.home / "config.toml"
        config = config_path.read_text(encoding="utf-8")
        changed = False
        if "default_skills_installs_purged = true" not in config:
            if "[marketplace]\n" not in config:
                config += "\n[marketplace]\n"
            config = config.replace(
                "[marketplace]\n",
                "[marketplace]\ndefault_skills_installs_purged = true\n",
                1,
            )
            changed = True
        remote_gate = str(
            kwargs["env"].get("GROK_OFFICIAL_MARKETPLACE_AUTO_REGISTER", "")
        ).lower()
        if remote_gate in {"1", "true", "yes", "on"} and (
            "official_marketplace_auto_installed = true" not in config
        ):
            config = config.replace(
                "[marketplace]\n",
                "[marketplace]\nofficial_marketplace_auto_installed = true\n",
                1,
            )
            config += (
                "\n[[marketplace.sources]]\n"
                'name = "xAI Official"\n'
                'git = "https://github.com/xai-org/plugin-marketplace.git"\n'
            )
            changed = True
        if changed:
            config_path.write_text(config, encoding="utf-8")
        return super().__call__(command, **kwargs)


def context_fixture(tmp_path: Path, inherited_env=None, team_board_path=None):
    binary = tmp_path / "grok-fixture.exe"
    binary.write_bytes(FIXTURE_BINARY)
    auth = tmp_path / "auth.json"
    auth.write_text("secret that must not enter a receipt", encoding="utf-8")
    return prepare_isolated_grok(
        root=tmp_path / "isolated-home",
        cwd=tmp_path / "sterile-cwd",
        executable=binary,
        auth_path=auth,
        inherited_env=inherited_env or {"PATH": "fixture", "KEEP_ME": "yes"},
        binary_pin=fixture_pin(),
        team_board_path=team_board_path,
    )


def test_prepare_is_process_scoped_immutable_and_does_not_run_grok(tmp_path: Path) -> None:
    context = context_fixture(
        tmp_path,
        inherited_env={
            "PATH": "fixture",
            "KEEP_ME": "yes",
            "GROK_AGENT": "must-disappear",
            "XAI_API_KEY": "must-disappear",
            "CLAUDE_CONFIG_DIR": "must-disappear",
        },
    )

    config = (context.home / "config.toml").read_text(encoding="utf-8")
    assert "[claude_compat]\nimported = true" in config
    assert "[plugins]\npaths = []\nenabled = []\ndisabled = []" in config
    assert "[marketplace]" in config
    assert "official_marketplace_auto_installed = true" in config
    assert "default_skills_installs_purged = true" in config
    assert "[[marketplace.sources]]" not in config
    assert "plugin-marketplace" not in config
    assert context.env["KEEP_ME"] == "yes"
    assert context.env["GROK_MEMORY"] == "0"
    assert context.env["GROK_SUBAGENTS"] == "0"
    assert context.env["GROK_CLAUDE_AGENTS_ENABLED"] == "false"
    assert context.env["GROK_CODEX_SESSIONS_ENABLED"] == "false"
    assert context.env["GROK_OFFICIAL_MARKETPLACE_AUTO_REGISTER"] == "false"
    assert context.env["NO_COLOR"] == "1"
    assert context.env["PAPER_SEARCH_MCP_SCI_HUB"] == "0"
    assert context.env["PAPER_SEARCH_MCP_UNPAYWALL_EMAIL"] == DEFAULT_UNPAYWALL_EMAIL
    assert "[mcp_servers.paper-search-mcp]" in config
    assert "[mcp_servers.team-board]" not in config
    assert "TEAM_BOARD_PATH" not in context.env
    assert 'PAPER_SEARCH_MCP_SCI_HUB = "0"' in config
    assert (
        f'PAPER_SEARCH_MCP_UNPAYWALL_EMAIL = "{DEFAULT_UNPAYWALL_EMAIL}"'
        in config
    )
    assert "GROK_AGENT" not in context.env
    assert "XAI_API_KEY" not in context.env
    assert "CLAUDE_CONFIG_DIR" not in context.env
    assert context.auth_configured is True
    assert "auth.json" not in repr(context).lower()

    # Idempotent with the same bytes, fail-closed if an existing config drifts.
    same = context_fixture(tmp_path)
    assert same.config_sha256 == context.config_sha256
    assert same.env["GROK_LEADER_SOCKET"] != context.env["GROK_LEADER_SOCKET"]
    (context.home / "config.toml").write_text("different", encoding="utf-8")
    with pytest.raises(GrokIsolationError) as drift:
        context_fixture(tmp_path)
    assert drift.value.code == "BLOCKED_PROVIDER_ISOLATION"


def test_sealed_home_names_expected_and_found_interpreter(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    config_path = context.home / "config.toml"
    found = "C:/other-interpreter/python.exe"
    rewritten = []
    replaced = False
    for line in config_path.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.startswith("command = ") and not replaced:
            rewritten.append(f'command = "{found}"\n')
            replaced = True
        else:
            rewritten.append(line)
    assert replaced
    config_path.write_text("".join(rewritten), encoding="utf-8")

    with pytest.raises(GrokIsolationError) as drift:
        context_fixture(tmp_path)

    message = str(drift.value)
    assert drift.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert Path(sys.executable).resolve().as_posix() in message
    assert found in message
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" in message


def test_sealed_home_names_pythonpath_sealed_and_expected(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    config_path = context.home / "config.toml"
    expected = Path(__file__).resolve().parents[1].as_posix()
    sealed = "D:/sealed-checkout"
    needle = f'PYTHONPATH = "{expected}"'
    text = config_path.read_text(encoding="utf-8")
    assert needle in text
    config_path.write_text(
        text.replace(needle, f'PYTHONPATH = "{sealed}"', 1), encoding="utf-8"
    )

    with pytest.raises(GrokIsolationError) as drift:
        context_fixture(tmp_path)

    message = str(drift.value)
    assert drift.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "PYTHONPATH" in message
    assert sealed in message
    assert expected in message


def test_pinned_marketplace_init_is_a_byte_stable_no_source_noop(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    config_path = context.home / "config.toml"
    before = config_path.read_bytes()

    receipt = preflight_grok_isolation(
        context, runner=MarketplaceInitRunner(context)
    )

    assert receipt["status"] == "PASS"
    assert config_path.read_bytes() == before
    assert hashlib.sha256(before).hexdigest() == context.config_sha256
    assert b"marketplace.sources" not in before
    assert b"plugin-marketplace" not in before


def test_missing_purge_sticky_is_falsified_by_native_init_write(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    config_path = context.home / "config.toml"
    unsealed = config_path.read_text(encoding="utf-8").replace(
        "default_skills_installs_purged = true\n", ""
    )
    config_path.write_text(unsealed, encoding="utf-8")
    context = replace(
        context, config_sha256=hashlib.sha256(unsealed.encode("utf-8")).hexdigest()
    )

    with pytest.raises(GrokIsolationError) as changed:
        preflight_grok_isolation(context, runner=MarketplaceInitRunner(context))

    assert changed.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "changed during preflight" in str(changed.value)


def test_remote_marketplace_gate_is_falsified_without_env_and_sticky(
    tmp_path: Path,
) -> None:
    context = context_fixture(tmp_path)
    config_path = context.home / "config.toml"
    unsealed = config_path.read_text(encoding="utf-8").replace(
        "official_marketplace_auto_installed = true\n", ""
    )
    config_path.write_text(unsealed, encoding="utf-8")
    env = context.child_env()
    env["GROK_OFFICIAL_MARKETPLACE_AUTO_REGISTER"] = "true"
    context = replace(
        context,
        config_sha256=hashlib.sha256(unsealed.encode("utf-8")).hexdigest(),
        env=env,
    )

    with pytest.raises(GrokIsolationError) as changed:
        preflight_grok_isolation(context, runner=MarketplaceInitRunner(context))

    assert changed.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "[[marketplace.sources]]" in config_path.read_text(encoding="utf-8")


def test_binary_pin_checks_bytes_and_full_reported_identity(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    runner = LocalPreflightRunner(context)
    receipt = verify_grok_binary(context, runner=runner)
    assert receipt["version"] == "1.0.0"
    assert receipt["build"] == "fixture-build"
    assert receipt["sha256"] == fixture_pin().sha256
    assert receipt["reported_channel"] == "stable"

    omitted_channel = LocalPreflightRunner(
        context, version="grok 1.0.0 (fixture-build)\n"
    )
    assert verify_grok_binary(context, runner=omitted_channel)[
        "reported_channel"
    ] is None

    wrong_version = LocalPreflightRunner(
        context, version="grok 1.0.0 (other-build) [stable]\n"
    )
    with pytest.raises(GrokIsolationError) as identity:
        verify_grok_binary(context, runner=wrong_version)
    assert identity.value.code == "BLOCKED_PROVIDER_BINARY"

    context.executable.write_bytes(b"changed")
    with pytest.raises(GrokIsolationError) as changed:
        verify_grok_binary(context, runner=runner)
    assert changed.value.code == "BLOCKED_PROVIDER_BINARY"


def test_preflight_accepts_only_disabled_discovery_and_empty_runtime_registry(
    tmp_path: Path,
) -> None:
    context = context_fixture(tmp_path)
    runner = LocalPreflightRunner(context)
    receipt = preflight_grok_isolation(context, runner=runner)

    assert receipt["status"] == "PASS"
    assert receipt["inventory"]["disabled_instruction_count"] == 1
    assert receipt["inventory"]["disabled_skill_count"] == 1
    assert receipt["inventory"]["bundled_skill_count"] == 0
    assert receipt["inventory"]["active_bundled_skill_count"] == 0
    assert receipt["inventory"]["discovered_inactive_plugin_count"] == 1
    assert receipt["inventory"]["isolated_installed_plugin_count"] == 0
    assert receipt["inventory"]["mcp_server_count"] == 1
    assert receipt["inventory"]["discovered_inactive_mcp_server_count"] == 0
    assert receipt["plugin_isolation_policy"]["user_project_plugins_default"] == (
        "disabled"
    )
    assert len(receipt["sha256"]) == 64
    serialized = json.dumps(receipt)
    assert "secret that must not enter a receipt" not in serialized
    assert "auth.json" not in serialized
    assert [
        call[0][1:] for call in runner.calls
    ] == [
        ["--version"],
        ["--cwd", str(context.cwd), "inspect", "--json"],
        ["--cwd", str(context.cwd), "plugin", "list", "--json"],
    ]
    assert all(call[1]["env"]["GROK_HOME"] == str(context.home) for call in runner.calls)
    assert all(call[1]["cwd"] == context.cwd for call in runner.calls)


@pytest.mark.parametrize(
    ("mutation", "expected_fragment"),
    [
        ("instruction", "instruction"),
        ("skill", "skill"),
        ("hook", "hook"),
        ("mcp", "MCP"),
        ("permissions", "permission"),
        ("compat", "compatibility"),
        ("project", "project"),
        ("config", "config"),
        ("auto_plugin", "plugin"),
        ("orphan_plugin_hook", "hook"),
    ],
)
def test_inspect_active_surfaces_fail_closed(
    tmp_path: Path, mutation: str, expected_fragment: str
) -> None:
    context = context_fixture(tmp_path)
    report = deepcopy(sterile_inspect(context))
    if mutation == "instruction":
        report["projectInstructions"][0].pop("disabled")
    elif mutation == "skill":
        report["skills"][0]["disabled"] = False
    elif mutation == "hook":
        report["hooks"].append(
            {"event": "session_start", "source": {"type": "user"}}
        )
    elif mutation == "mcp":
        report["mcpServers"].append({"name": "foreign"})
    elif mutation == "permissions":
        report["permissions"]["loaded"] = 1
    elif mutation == "compat":
        report["externalCompat"]["cells"][0]["enabled"] = True
    elif mutation == "project":
        report["projectRoot"] = str(tmp_path)
    elif mutation == "config":
        report["configSources"]["layers"].append(
            {"role": "managed", "path": "foreign.toml"}
        )
    elif mutation == "auto_plugin":
        report["plugins"][0]["scope"] = "config"
    else:
        report["hooks"][0]["source"]["plugin_name"] = "not-discovered"

    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(context, runner=LocalPreflightRunner(context, inspect=report))
    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert expected_fragment.lower() in str(blocked.value).lower()


def test_active_bundled_grok_skills_are_expected_runtime_inventory(
    tmp_path: Path,
) -> None:
    context = context_fixture(tmp_path)
    report = deepcopy(sterile_inspect(context))
    report["skills"].extend(
        [
            {
                "name": "build-with-ai",
                "source": {
                    "type": "bundled",
                    "path": str(
                        context.home
                        / "bundled"
                        / "skills"
                        / "build-with-ai"
                        / "SKILL.md"
                    ),
                },
            },
            {
                "name": "code-review",
                "source": {
                    "type": "bundled",
                    "path": str(
                        context.home
                        / "bundled"
                        / "skills"
                        / "code-review"
                        / "SKILL.md"
                    ),
                },
            },
        ]
    )

    receipt = preflight_grok_isolation(
        context, runner=LocalPreflightRunner(context, inspect=report)
    )

    assert receipt["status"] == "PASS"
    assert receipt["inventory"]["disabled_skill_count"] == 1
    assert receipt["inventory"]["bundled_skill_count"] == 2
    assert receipt["inventory"]["active_bundled_skill_count"] == 2


@pytest.mark.parametrize(
    ("source_type", "relative_path"),
    [
        ("user", Path("skills") / "injected" / "SKILL.md"),
        ("bundled", Path("outside-bundle") / "spoofed" / "SKILL.md"),
    ],
)
def test_active_non_bundled_skill_still_fails_closed(
    tmp_path: Path, source_type: str, relative_path: Path
) -> None:
    context = context_fixture(tmp_path)
    report = deepcopy(sterile_inspect(context))
    report["skills"].append(
        {
            "name": "injected",
            "source": {
                "type": source_type,
                "path": str(context.home / relative_path),
            },
        }
    )

    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(
            context, runner=LocalPreflightRunner(context, inspect=report)
        )

    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "external skill remains active" in str(blocked.value)
    assert blocked.value.details is not None
    assert blocked.value.details["failure_kind"] == "active_skill"
    assert blocked.value.details["active_rows"][0]["name"] == "injected"


def test_discovered_but_disabled_mcp_server_is_inventoried_not_active(
    tmp_path: Path,
) -> None:
    """Disabled MCP servers remain inventoried and do not invalidate a run.

    The sterile config disables every one of them, and inventoried presence
    alone must not invalidate a run -- only effective activation does.
    """

    context = context_fixture(tmp_path)
    report = deepcopy(sterile_inspect(context))
    report["mcpServers"].append(
        {
            "name": "codegraph",
            "transport": "stdio",
            "source": {"type": "mcpJson", "path": "mcp.json"},
            "disabled": True,
            "compatibilityStatus": "disabled",
            "vendor": "cursor",
        }
    )
    observed = preflight_grok_isolation(
        context, runner=LocalPreflightRunner(context, inspect=report)
    )
    inventory = observed["inventory"]
    assert inventory["mcp_server_count"] == 1
    assert inventory["discovered_inactive_mcp_server_count"] == 1

    enabled = deepcopy(report)
    enabled["mcpServers"][1]["disabled"] = False
    enabled["mcpServers"][1]["compatibilityStatus"] = "enabled"
    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(
            context, runner=LocalPreflightRunner(context, inspect=enabled)
        )
    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "mcp server remains active" in str(blocked.value).lower()


def test_inherited_sci_hub_flag_is_forced_off(tmp_path: Path) -> None:
    context = context_fixture(
        tmp_path,
        inherited_env={
            "PATH": "fixture",
            "KEEP_ME": "yes",
            "PAPER_SEARCH_MCP_SCI_HUB": "1",
        },
    )
    assert context.env["PAPER_SEARCH_MCP_SCI_HUB"] == "0"


def test_sealed_paper_search_mcp_must_remain_active(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    report = deepcopy(sterile_inspect(context))
    report["mcpServers"][0]["disabled"] = True
    report["mcpServers"][0]["compatibilityStatus"] = "disabled"
    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(
            context, runner=LocalPreflightRunner(context, inspect=report)
        )
    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "paper-search-mcp" in str(blocked.value).lower()


def test_active_plugin_and_malformed_inventory_fail_closed(tmp_path: Path) -> None:
    context = context_fixture(tmp_path)
    with pytest.raises(GrokIsolationError) as plugin:
        preflight_grok_isolation(
            context,
            runner=LocalPreflightRunner(context, plugins=[{"name": "active"}]),
        )
    assert plugin.value.code == "BLOCKED_PROVIDER_ISOLATION"

    malformed = LocalPreflightRunner(context)

    def runner(command: list[str], **kwargs: Any):
        if "inspect" in command:
            return subprocess.CompletedProcess(command, 0, "not-json", "")
        return malformed(command, **kwargs)

    with pytest.raises(GrokIsolationError) as invalid:
        preflight_grok_isolation(context, runner=runner)
    assert invalid.value.code == "BLOCKED_PROVIDER_ISOLATION"


def test_credential_file_is_never_read_or_hashed_into_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = context_fixture(tmp_path)
    auth_path = Path(context.env["GROK_AUTH_PATH"])
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path: Path) -> bytes:
        if path == auth_path:
            raise AssertionError("credential bytes must never be read")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    receipt = preflight_grok_isolation(
        context, runner=LocalPreflightRunner(context)
    )
    assert receipt["auth_configured"] is True


def _team_inspect(context) -> dict[str, Any]:
    report = deepcopy(sterile_inspect(context))
    report["mcpServers"].append(
        {
            "name": "team-board",
            "transport": "stdio",
            "source": {"type": "configToml"},
            "disabled": False,
            "compatibilityStatus": "enabled",
        }
    )
    return report


def test_team_isolation_seals_board_stdio_mcp(tmp_path: Path) -> None:
    board = tmp_path / "run" / "runtime" / "team-board.v1.jsonl"
    board.parent.mkdir(parents=True)
    context = context_fixture(tmp_path, team_board_path=board)
    config = (context.home / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.team-board]" in config
    assert 'type = "stdio"' in config
    assert "research_swarm.team_board_mcp_server" in config
    assert 'TEAM_BOARD_MEMBER_ID = "${TEAM_BOARD_MEMBER_ID}"' in config
    assert context.env["TEAM_BOARD_PATH"] == str(board.resolve())
    assert "[mcp_servers.paper-search-mcp]" in config

    receipt = preflight_grok_isolation(
        context, runner=LocalPreflightRunner(context, inspect=_team_inspect(context))
    )
    assert receipt["inventory"]["mcp_server_count"] == 2


def test_team_isolation_still_blocks_a_third_mcp(tmp_path: Path) -> None:
    board = tmp_path / "run" / "runtime" / "team-board.v1.jsonl"
    board.parent.mkdir(parents=True)
    context = context_fixture(tmp_path, team_board_path=board)
    report = _team_inspect(context)
    report["mcpServers"].append({"name": "foreign"})
    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(
            context, runner=LocalPreflightRunner(context, inspect=report)
        )
    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "mcp server remains active" in str(blocked.value).lower()


def test_team_board_must_remain_active_when_sealed(tmp_path: Path) -> None:
    board = tmp_path / "run" / "runtime" / "team-board.v1.jsonl"
    board.parent.mkdir(parents=True)
    context = context_fixture(tmp_path, team_board_path=board)
    with pytest.raises(GrokIsolationError) as blocked:
        preflight_grok_isolation(
            context, runner=LocalPreflightRunner(context, inspect=sterile_inspect(context))
        )
    assert blocked.value.code == "BLOCKED_PROVIDER_ISOLATION"
    assert "team-board" in str(blocked.value).lower()
