from __future__ import annotations

from pathlib import Path
from typing import Any

from research_swarm.catalog import Catalog
from research_swarm.service import ResearchService


def test_windows_detached_supervisor_keeps_live_authority_and_isolation_paths(
    tmp_path: Path,
) -> None:
    root = tmp_path / "archive"
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="codex",
        catalog=Catalog(root),
        launcher=lambda _run_id: None,
    )
    incoming = {
        "PATH": "controlled-path",
        "RESEARCH_SWARM_ROOT": str(root),
        "RESEARCH_SWARM_OWNER_ID": "owner",
        "RESEARCH_SWARM_CLIENT_ID": "codex",
        "RESEARCH_SWARM_LIVE_ATTEMPT_TOKEN": str(tmp_path / "token.json"),
        "RESEARCH_SWARM_REQUIRE_LIVE_TOKEN": "1",
        "RESEARCH_SWARM_GROK_ISOLATION_ROOT": str(tmp_path / "grok-home"),
        "RESEARCH_SWARM_GROK_AUTH_PATH": str(tmp_path / "auth.json"),
        "RESEARCH_SWARM_ACTIVE_ALIGNMENT_PATH": str(tmp_path / "alignment.json"),
        "UNRELATED_SECRET": "must-not-cross-the-CIM-boundary",
    }

    exported = service._windows_supervisor_environment(incoming)

    assert exported == {key: value for key, value in incoming.items() if key != "UNRELATED_SECRET"}


def test_real_provider_uses_dedicated_sterile_workspace(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    root = tmp_path / "archive"
    catalog = Catalog(root)
    service = ResearchService(
        root=root,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _run_id: None,
    )
    captured: dict[str, Any] = {}

    class CapturingProvider:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("research_swarm.provider.GrokCLIProvider", CapturingProvider)

    service._make_controller(
        "rs_sterile",
        supervisor_id="supervisor",
        lease_token="lease",
        fencing_token=1,
    )

    assert captured["cwd"] == root / "provider-runtime" / "workspaces" / "rs_sterile"
    assert captured["cwd"] != root / "runs" / "rs_sterile"
