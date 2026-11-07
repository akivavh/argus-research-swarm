import hashlib
import json
import tomllib

import pytest

from research_swarm.grok_isolation import GrokIsolationError, preflight_grok_isolation, prepare_isolated_grok
from test_grok_isolation import FIXTURE_BINARY, LocalPreflightRunner, fixture_pin, sterile_inspect


def context(tmp_path, *, native=True, material=None):
    binary = tmp_path / "grok.exe"
    binary.write_bytes(FIXTURE_BINARY)
    options = {"native_workflow_material": material if material is not None else {
        "documents": [], "question": "Scoped workflow question",
    }} if native else {}
    return prepare_isolated_grok(root=tmp_path / "home", cwd=tmp_path / "workspace",
                                 executable=binary, auth_path=None, inherited_env={},
                                 binary_pin=fixture_pin(), **options)


def inspected(ctx):
    report = sterile_inspect(ctx)
    report["mcpServers"] = []
    report["permissions"].update(loaded=2, sources=[str(ctx.home / "config.toml") + " (config)"])
    report["agents"] = [{"name": name, "source": {
        "type": "project", "path": str(ctx.cwd / ".grok/agents" / (name + ".md")),
    }} for name in ("general-purpose", "argus-native-driver")]
    return report


def test_native_isolation_seals_two_profiles_and_keeps_the_session_default(tmp_path):
    ctx = context(tmp_path)
    env = ctx.child_env()
    assert env["GROK_WORKFLOWS"] == env["GROK_SUBAGENTS"] == "1"
    config = tomllib.loads((ctx.home / "config.toml").read_text())
    assert not config.get("mcp_servers")
    assert config["permission"]["allow"] == ["WebSearch", "WebFetch"]
    assert set(ctx.native_workflow_profile_hashes) == {"general-purpose", "argus-native-driver"}
    for name, digest in ctx.native_workflow_profile_hashes.items():
        raw = (ctx.cwd / ".grok/agents" / (name + ".md")).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        metadata = json.loads(raw.decode().split("---", 2)[1])
        assert metadata["model"] == "grok-4.6"
        assert metadata["mcpInheritance"] == "none" and metadata["agentsMd"] is False
        assert metadata["discoverSkills"] is metadata["inheritSkills"] is False
    result = preflight_grok_isolation(ctx, runner=LocalPreflightRunner(ctx, inspect=inspected(ctx)))
    assert result["worker_kind"] == "grok_workflow"
    assert result["native_workflow_profile_sha256"] == dict(ctx.native_workflow_profile_hashes)
    other = tmp_path / "ordinary"
    other.mkdir()
    default = context(other, native=False)
    assert default.child_env()["GROK_WORKFLOWS"] == default.child_env()["GROK_SUBAGENTS"] == "0"
    assert not default.native_workflow_profile_hashes


@pytest.mark.parametrize("mutation", ["profile_bytes", "foreign_profile", "permission_source", "mcp"])
def test_native_isolation_rejects_unsealed_capability_changes(tmp_path, mutation):
    ctx = context(tmp_path)
    report = inspected(ctx)
    if mutation == "profile_bytes":
        (ctx.cwd / ".grok/agents/general-purpose.md").write_text("unexpected profile")
    elif mutation == "foreign_profile":
        report["agents"].append({"name": "unowned", "source": {"type": "project", "path": str(tmp_path / "foreign.md")}})
    elif mutation == "permission_source":
        report["permissions"]["sources"] = [str(tmp_path / "foreign.toml") + " (config)"]
    else:
        report["mcpServers"] = sterile_inspect(ctx)["mcpServers"]
    with pytest.raises(GrokIsolationError):
        preflight_grok_isolation(ctx, runner=LocalPreflightRunner(ctx, inspect=report))
