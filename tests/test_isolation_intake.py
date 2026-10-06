"""Isolation defaults when the Grok env vars are unset.

An MCP registration of command + args, with no env block, used to die at
intake with MISSING_ISOLATION_CONFIG. Auth now defaults to ~/.grok/auth.json
and the isolation root to a per-interpreter, per-checkout directory under
the Argus data root. Explicit variables still win. A missing default
credential is refused before a run exists, and the message names that path.
Credential bytes are
never read.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from research_swarm.cli import main
from research_swarm.provider import ScriptedProvider
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster


def _request() -> dict[str, str]:
    return {
        "question": "What is the primary source for X?",
        "deliverable": "A source-bound brief",
    }


def _empty_output() -> dict[str, Any]:
    return {
        "summary": "The bounded fixture has no useful expansion.",
        "sources": [],
        "claims": [
            {
                "claim_id": "fixture-finding",
                "parent_claim_id": None,
                "text": "The bounded fixture records one finding so the member merges.",
                "claim_type": "material",
                "source_id": None,
                "relation": "supports",
                "quote": None,
                "locator": None,
                "temporal_state": "current_snapshot",
                "exact_gap": "Exact retained support is missing.",
                "actionable_gap": False,
                "source_says": None,
                "evidence_supports": None,
                "semantic_rationale": "Fixture explicitly adjudicates the quoted proposition.",
                "limitation_scope": None,
            }
        ],
        "branch_proposals": [],
        "gaps": [],
        "coverage": [],
        "stop_reason": "No novel useful next action remains.",
    }


def _service(tmp_path: Path, **kwargs: Any) -> ResearchService:
    return ResearchService(
        root=tmp_path / "archive",
        owner_id="owner",
        client_id="client",
        launcher=kwargs.pop("launcher", lambda _: None),
        **kwargs,
    )


def _set_isolation_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    root = tmp_path / "grok-isolation"
    root.mkdir()
    auth = tmp_path / "grok-auth.json"
    auth.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(root))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(auth))
    return root, auth


def _point_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))


def test_unset_isolation_root_uses_per_interpreter_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_isolation_env(tmp_path, monkeypatch)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = _service(tmp_path, provider_factory=lambda: provider)

    started = service.start_research(
        _request(),
        idempotency_key="default-isolation-root",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])

    from research_swarm.grok_isolation import default_isolation_root

    expected = default_isolation_root()
    assert os.environ["RESEARCH_SWARM_GROK_ISOLATION_ROOT"] == str(expected)
    assert expected.parent.name == "isolation"
    assert expected.name.startswith("default-")
    assert len(expected.name.removeprefix("default-")) == 16
    assert terminal["state"] == "COMPLETED"


def test_missing_default_credential_fails_before_run_or_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_isolation_env(tmp_path, monkeypatch)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    _point_home(monkeypatch, tmp_path / "empty-home")
    launched: list[str] = []
    service = _service(tmp_path, launcher=launched.append)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            _request(),
            idempotency_key="missing-default-credential",
            roster=minimal_qualified_roster(),
        )

    from research_swarm.grok_isolation import default_auth_path

    expected = default_auth_path()
    assert failure.value.code == "MISSING_ISOLATION_CONFIG"
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in failure.value.message
    assert str(expected) in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []
    assert os.environ.get("RESEARCH_SWARM_GROK_AUTH_PATH", "") == ""


def test_unset_config_names_the_missing_default_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    _point_home(monkeypatch, tmp_path / "empty-home")
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    launched: list[str] = []
    service = _service(tmp_path, launcher=launched.append)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            _request(),
            idempotency_key="missing-default-credential-both-unset",
            roster=minimal_qualified_roster(),
        )

    from research_swarm.grok_isolation import default_auth_path

    assert failure.value.code == "MISSING_ISOLATION_CONFIG"
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in failure.value.message
    assert str(default_auth_path()) in failure.value.message
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" not in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []
    assert os.environ.get("RESEARCH_SWARM_GROK_ISOLATION_ROOT", "") == ""
    assert os.environ.get("RESEARCH_SWARM_GROK_AUTH_PATH", "") == ""


def test_isolation_config_present_reaches_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_isolation_env(tmp_path, monkeypatch)
    provider = ScriptedProvider([_empty_output()], resolved_model="grok-4.6")
    service = _service(tmp_path, provider_factory=lambda: provider)

    started = service.start_research(
        _request(),
        idempotency_key="isolation-present",
        roster=minimal_qualified_roster(),
    )
    service.supervise(started["run_id"])
    terminal = service.get_research(started["run_id"])

    assert terminal["state"] == "COMPLETED"
    assert started["run_id"] == terminal["run_id"]


def _doctor_check(payload: dict[str, Any], name: str) -> dict[str, Any]:
    return next(item for item in payload["checks"] if item["name"] == name)


def _fake_grok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    grok = tmp_path / "bin" / "grok.exe"
    grok.parent.mkdir()
    grok.write_bytes(b"fake-grok")
    monkeypatch.setenv("PATH", str(grok.parent))


def test_doctor_names_missing_default_credential(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    _point_home(monkeypatch, tmp_path / "empty-home")
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    _fake_grok(tmp_path, monkeypatch)

    assert main(["doctor"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "FAIL"
    auth = _doctor_check(payload, "auth_reference")
    root = _doctor_check(payload, "isolation_root")
    from research_swarm.grok_isolation import default_auth_path, default_isolation_root

    assert auth["ok"] is False
    assert str(default_auth_path()) in auth["detail"]
    assert root["ok"] is True
    assert "default" in root["detail"]
    assert str(default_isolation_root()) in root["detail"]


def test_doctor_does_not_read_auth_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, auth = _set_isolation_env(tmp_path, monkeypatch)
    grok = tmp_path / "bin" / "grok.exe"
    grok.parent.mkdir()
    grok.write_bytes(b"fake-grok")
    monkeypatch.setenv("PATH", str(grok.parent))
    original = Path.read_bytes

    def guarded_read_bytes(self: Path) -> bytes:
        if self.resolve() == auth.resolve():
            raise AssertionError("credential bytes must never be read")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    from research_swarm.grok_isolation import diagnose_operator_isolation

    report = diagnose_operator_isolation()
    auth_check = _doctor_check(report, "auth_reference")
    root_check = _doctor_check(report, "isolation_root")
    assert auth_check["ok"] is True
    assert root_check["ok"] is True
    assert root.is_dir()


def test_doctor_reports_unwritable_isolation_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    auth = tmp_path / "auth.json"
    auth.write_text("{}", encoding="utf-8")
    blocked = tmp_path / "blocked-root"
    blocked.mkdir()
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(auth))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(blocked))

    from research_swarm.grok_isolation import diagnose_operator_isolation

    original_write = Path.write_bytes

    def refuse_probe(self: Path, data: bytes) -> int:
        if self.parent.resolve() == blocked.resolve():
            raise OSError("isolation root is not writable")
        return original_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", refuse_probe)
    report = diagnose_operator_isolation()
    root_check = _doctor_check(report, "isolation_root")
    assert report["status"] == "FAIL"
    assert root_check["ok"] is False
    assert "writable" in root_check["detail"].lower()


def test_doctor_reports_defaults_when_credential_is_present(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    home = tmp_path / "home"
    _point_home(monkeypatch, home)
    credential = home / ".grok" / "auth.json"
    credential.parent.mkdir(parents=True)
    credential.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    _fake_grok(tmp_path, monkeypatch)
    original = Path.read_bytes

    def guarded_read_bytes(self: Path) -> bytes:
        if self.resolve() == credential.resolve():
            raise AssertionError("credential bytes must never be read")
        return original(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)

    assert main(["doctor"]) == 0
    payload = json.loads(capsys.readouterr().out)
    from research_swarm.grok_isolation import default_auth_path, default_isolation_root

    auth = _doctor_check(payload, "auth_reference")
    root = _doctor_check(payload, "isolation_root")
    assert payload["status"] == "PASS"
    assert auth["ok"] is True
    assert "default" in auth["detail"]
    assert str(default_auth_path()) in auth["detail"]
    assert root["ok"] is True
    assert "default" in root["detail"]
    assert str(default_isolation_root()) in root["detail"]
    assert os.environ.get("RESEARCH_SWARM_GROK_AUTH_PATH", "") == ""
    assert os.environ.get("RESEARCH_SWARM_GROK_ISOLATION_ROOT", "") == ""


def test_explicit_env_wins_over_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    _point_home(monkeypatch, home)
    (home / ".grok").mkdir(parents=True)
    (home / ".grok" / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    custom_root = tmp_path / "custom-isolation"
    custom_auth = tmp_path / "custom-auth.json"
    custom_auth.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", str(custom_root))
    monkeypatch.setenv("RESEARCH_SWARM_GROK_AUTH_PATH", str(custom_auth))
    _fake_grok(tmp_path, monkeypatch)

    from research_swarm.grok_isolation import (
        default_auth_path,
        default_isolation_root,
        diagnose_operator_isolation,
    )

    report = diagnose_operator_isolation()
    auth = _doctor_check(report, "auth_reference")
    root = _doctor_check(report, "isolation_root")
    assert report["status"] == "PASS"
    assert "explicit" in auth["detail"]
    assert str(default_auth_path()) not in auth["detail"]
    assert "explicit" in root["detail"]
    assert str(custom_root.resolve()) in root["detail"]
    assert str(default_isolation_root()) not in root["detail"]
    assert custom_root.is_dir()
    assert not default_isolation_root().exists()


def test_two_interpreters_get_distinct_default_isolation_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    from research_swarm.grok_isolation import (
        GrokIsolationError,
        default_isolation_root,
        prepare_isolated_grok,
    )

    first = tmp_path / "interpreters" / "a" / "python.exe"
    second = tmp_path / "interpreters" / "b" / "python.exe"
    root_a = default_isolation_root(first)
    root_b = default_isolation_root(second)
    assert root_a != root_b
    assert root_a.parent == root_b.parent
    grok = tmp_path / "grok.exe"
    grok.write_bytes(b"not-grok")
    auth = tmp_path / "auth.json"
    auth.write_text("{}", encoding="utf-8")
    cwd = tmp_path / "work"
    for root in (root_a, root_b):
        try:
            prepare_isolated_grok(
                root=root, cwd=cwd, executable=grok, auth_path=auth
            )
        except GrokIsolationError as exc:
            raise AssertionError(exc.code) from exc
    assert (root_a / "config.toml").is_file()
    assert (root_b / "config.toml").is_file()


def test_readme_mcp_blocks_keep_env_as_an_override() -> None:
    readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text(
        encoding="utf-8"
    )
    blocks: list[str] = []
    parts = readme.split("```")
    for index, part in enumerate(parts):
        if index % 2 == 0:
            continue
        body = part.split("\n", 1)[1] if "\n" in part else ""
        if "mcpServers" in body:
            blocks.append(body)
    assert len(blocks) >= 2
    for body in blocks:
        assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" not in body
        assert "RESEARCH_SWARM_GROK_AUTH_PATH" not in body
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" in readme
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in readme


def _historical_interpreter_token(interpreter: Path) -> str:
    """Pre-#233 key: sha256 of the resolved interpreter path only."""

    try:
        identity = str(interpreter.resolve())
    except OSError:
        identity = str(interpreter)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def test_same_interpreter_different_checkouts_get_distinct_default_homes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    from research_swarm.grok_isolation import default_isolation_root

    interpreter = tmp_path / "interpreters" / "shared" / "python.exe"
    checkout_a = tmp_path / "checkout-a"
    checkout_b = tmp_path / "checkout-b"
    root_a = default_isolation_root(interpreter, repo_root=checkout_a)
    root_b = default_isolation_root(interpreter, repo_root=checkout_b)
    assert root_a != root_b
    assert root_a.parent == root_b.parent
    assert root_a.name.startswith("default-")
    assert len(root_a.name.removeprefix("default-")) == 16
    assert default_isolation_root(interpreter, repo_root=checkout_a) == root_a
    other = tmp_path / "interpreters" / "other" / "python.exe"
    assert default_isolation_root(other, repo_root=checkout_a) != root_a


def test_legacy_interpreter_hash_home_still_serves_its_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RESEARCH_SWARM_ROOT", str(tmp_path / "data-root"))
    monkeypatch.delenv("PAPER_SEARCH_MCP_UNPAYWALL_EMAIL", raising=False)
    from research_swarm.grok_isolation import (
        default_isolation_root,
        interpreter_isolation_token,
        prepare_isolated_grok,
    )

    grok = tmp_path / "grok.exe"
    grok.write_bytes(b"not-grok")
    auth = tmp_path / "auth.json"
    auth.write_text("{}", encoding="utf-8")
    scratch = tmp_path / "scratch-home"
    prepared = prepare_isolated_grok(
        root=scratch,
        cwd=tmp_path / "work",
        executable=grok,
        auth_path=auth,
        inherited_env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
    )
    sealed = (prepared.home / "config.toml").read_bytes()
    legacy = (
        tmp_path
        / "data-root"
        / "isolation"
        / f"default-{_historical_interpreter_token(Path(sys.executable))}"
    )
    legacy.mkdir(parents=True)
    config = legacy / "config.toml"
    config.write_bytes(sealed)
    before = config.read_bytes()
    mtime = config.stat().st_mtime_ns

    resolved = default_isolation_root()
    assert resolved == legacy.resolve()
    assert resolved.name != f"default-{interpreter_isolation_token()}"

    prepare_isolated_grok(
        root=resolved,
        cwd=tmp_path / "work",
        executable=grok,
        auth_path=auth,
        inherited_env={"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
    )
    assert config.read_bytes() == before
    assert config.stat().st_mtime_ns == mtime

    other = default_isolation_root(repo_root=tmp_path / "other-checkout")
    assert other != legacy.resolve()
    assert config.read_bytes() == before
    assert config.stat().st_mtime_ns == mtime
