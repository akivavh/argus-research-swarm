"""Intake must refuse a live start when isolation env is missing.

A clone that launches via MCP (command + args, no env block) currently creates
a run, plans branches, then blocks every worker with BLOCKED_PROVIDER_ISOLATION.
The operator-facing failure belongs at intake, before a run exists.
"""

from __future__ import annotations

import json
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


def test_missing_isolation_root_fails_before_run_or_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_isolation_env(tmp_path, monkeypatch)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    launched: list[str] = []
    service = _service(tmp_path, launcher=launched.append)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            _request(),
            idempotency_key="missing-isolation-root",
            roster=minimal_qualified_roster(),
        )

    assert failure.value.code == "MISSING_ISOLATION_CONFIG"
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []


def test_missing_auth_path_fails_before_run_or_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_isolation_env(tmp_path, monkeypatch)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    launched: list[str] = []
    service = _service(tmp_path, launcher=launched.append)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            _request(),
            idempotency_key="missing-auth-path",
            roster=minimal_qualified_roster(),
        )

    assert failure.value.code == "MISSING_ISOLATION_CONFIG"
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []


def test_missing_both_isolation_vars_names_each_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    launched: list[str] = []
    service = _service(tmp_path, launcher=launched.append)

    with pytest.raises(ServiceError) as failure:
        service.start_research(
            _request(),
            idempotency_key="missing-both-isolation",
            roster=minimal_qualified_roster(),
        )

    assert failure.value.code == "MISSING_ISOLATION_CONFIG"
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" in failure.value.message
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in failure.value.message
    assert launched == []
    assert service.list_runs()["runs"] == []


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


def test_doctor_names_missing_isolation_variables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("RESEARCH_SWARM_GROK_ISOLATION_ROOT", raising=False)
    monkeypatch.delenv("RESEARCH_SWARM_GROK_AUTH_PATH", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))

    assert main(["doctor"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "FAIL"
    auth = _doctor_check(payload, "auth_reference")
    root = _doctor_check(payload, "isolation_root")
    assert auth["ok"] is False
    assert "RESEARCH_SWARM_GROK_AUTH_PATH" in auth["detail"]
    assert root["ok"] is False
    assert "RESEARCH_SWARM_GROK_ISOLATION_ROOT" in root["detail"]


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
