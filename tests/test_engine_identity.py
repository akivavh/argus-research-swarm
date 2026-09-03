"""Issue #39: the sealed receipt must name the code that ran.

Two runs with the same material and model can still come from different
engines. Capture is at run start, not at seal: a checkout under a live run
is the failure this records.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from research_swarm.catalog import Catalog
from research_swarm.models import RunState
from research_swarm.service import ResearchService, ServiceError
from tests.roster_fixtures import minimal_qualified_roster


def _git(cwd: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return (completed.stdout or "").strip()


def _init_repo(path: Path, *, branch: str, dirty: bool) -> str:
    subprocess.run(
        ["git", "init", "-b", branch],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    )
    _git(path, "config", "user.email", "engine-identity@example.test")
    _git(path, "config", "user.name", "engine-identity")
    _git(path, "config", "commit.gpgsign", "false")
    (path / "README").write_text("engine\n", encoding="utf-8")
    _git(path, "add", "README")
    _git(path, "-c", "commit.gpgsign=false", "commit", "-m", "init")
    head = _git(path, "rev-parse", "HEAD")
    if dirty:
        (path / "scratch.txt").write_text("uncommitted\n", encoding="utf-8")
    return head


def _identity(commit: str, branch: str, dirty: bool) -> dict[str, Any]:
    return {
        "schema_version": "engine-identity.v1",
        "distribution_tree_sha256": "a" * 64,
        "package_version": "0.1.0",
        "source": "checkout",
        "commit": commit,
        "branch": branch,
        "dirty": dirty,
    }


def _patch_capture(monkeypatch: pytest.MonkeyPatch, current: dict[str, Any]) -> None:
    def fake_capture(**_kwargs: object) -> dict[str, Any]:
        return dict(current["value"])

    monkeypatch.setattr(
        "research_swarm.engine_identity.capture_engine_identity", fake_capture
    )
    monkeypatch.setattr(
        "research_swarm.catalog.capture_engine_identity", fake_capture, raising=False
    )
    monkeypatch.setattr(
        "research_swarm.service.capture_engine_identity", fake_capture, raising=False
    )


def _seal_receipt(
    tmp_path: Path,
    *,
    monkeypatch: pytest.MonkeyPatch,
    started: dict[str, Any],
    later: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = {"value": started}
    _patch_capture(monkeypatch, current)

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    if later is not None:
        current["value"] = later
    lease = catalog.acquire_lease(run.run_id, "test-supervisor")
    catalog.update_run(
        run.run_id,
        state="RUNNING",
        owner_id="owner",
        fencing_token=lease.fencing_token,
        client_id="codex",
    )
    result = {
        "run_id": run.run_id,
        "request": run.request,
        "state": "COMPLETED",
        "route_mode": "SINGLE",
        "route_reason": "No material expansion was useful.",
        "branches": [],
        "attempts": [],
        "sources": [],
        "claims": [],
        "evidence": [],
        "followups": [],
        "coverage": [],
        "retained_artifacts": [],
        "source_aliases": {},
        "staged_results": {},
        "provider_receipts": [],
        "summaries": [],
        "warnings": [],
        "stop_reason": "No useful next action.",
        "error": None,
        "created_at": run.created_at,
        "completed_at": run.updated_at,
    }
    service._finalize(run.run_id, "COMPLETED", result, lease.fencing_token)
    return catalog.archive(run.run_id).read_json("final/run-receipt.v1.json")


def test_capture_engine_identity_reads_commit_branch_and_dirty(tmp_path: Path) -> None:
    from research_swarm.engine_identity import capture_engine_identity

    repo = tmp_path / "engine"
    repo.mkdir()
    head = _init_repo(repo, branch="canary/35-36", dirty=True)

    identity = capture_engine_identity(root=repo)

    assert identity["source"] == "checkout"
    assert identity["commit"] == head
    assert identity["branch"] == "canary/35-36"
    assert identity["dirty"] is True
    assert identity["package_version"]
    assert len(identity["distribution_tree_sha256"]) == 64


def test_capture_engine_identity_reports_a_clean_tree(tmp_path: Path) -> None:
    from research_swarm.engine_identity import capture_engine_identity

    repo = tmp_path / "engine"
    repo.mkdir()
    head = _init_repo(repo, branch="main", dirty=False)

    identity = capture_engine_identity(root=repo)

    assert identity["source"] == "checkout"
    assert identity["commit"] == head
    assert identity["branch"] == "main"
    assert identity["dirty"] is False


def test_capture_engine_identity_is_null_outside_a_git_repo(tmp_path: Path) -> None:
    from research_swarm import __version__
    from research_swarm.engine_identity import capture_engine_identity
    from research_swarm.verification import runtime_fingerprint

    identity = capture_engine_identity(root=tmp_path)

    assert identity["source"] == "installed"
    assert identity["commit"] is None
    assert identity["branch"] is None
    assert identity["dirty"] is None
    assert identity["package_version"] == __version__
    assert identity["distribution_tree_sha256"] == runtime_fingerprint().tree_sha256


def test_capture_invokes_git_against_the_package_source_not_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from research_swarm.engine_identity import capture_engine_identity

    monkeypatch.chdir(tmp_path)
    observed: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        observed.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="deadbeef\n", stderr="")

    identity = capture_engine_identity(runner=runner)

    package_root = str(Path(__file__).resolve().parents[1])
    assert observed
    assert {cmd[2] for cmd in observed} == {package_root}
    assert all(cmd[:2] == ["git", "-C"] for cmd in observed)
    assert any(cmd[3:] == ["rev-parse", "--show-toplevel"] for cmd in observed)
    # The fake runner's toplevel is not the package root, so git fields stay null.
    assert identity["source"] == "installed"
    assert identity["commit"] is None


def test_run_receipt_records_engine_captured_at_run_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "canary/35-36", True)
    receipt = _seal_receipt(tmp_path, monkeypatch=monkeypatch, started=started)

    assert receipt["schema_version"] == "run-receipt.v1"
    assert "roster_members" in receipt
    assert isinstance(receipt["roster_members"], list)
    assert receipt["engine"] == {
        "distribution_tree_sha256": started["distribution_tree_sha256"],
        "package_version": started["package_version"],
        "source": "checkout",
        "commit": started["commit"],
        "branch": started["branch"],
        "dirty": True,
    }


def test_run_receipt_keeps_start_engine_when_checkout_happens_before_seal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "canary/35-36", True)
    later = _identity("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "main", False)
    receipt = _seal_receipt(
        tmp_path, monkeypatch=monkeypatch, started=started, later=later
    )

    assert receipt["engine"]["commit"] == started["commit"]
    assert receipt["engine"]["branch"] == started["branch"]
    assert receipt["engine"]["dirty"] is True
    assert receipt["engine"]["commit"] != later["commit"]


def test_two_engines_cannot_seal_identical_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _seal_receipt(
        tmp_path / "a",
        monkeypatch=monkeypatch,
        started=_identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "feat/one", False),
    )
    second = _seal_receipt(
        tmp_path / "b",
        monkeypatch=monkeypatch,
        started=_identity("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "feat/two", True),
    )
    first = dict(first)
    second = dict(second)
    first.pop("run_id", None)
    second.pop("run_id", None)
    assert first["engine"] != second["engine"]
    assert json.dumps(first, sort_keys=True) != json.dumps(second, sort_keys=True)


def test_copied_package_inside_a_foreign_git_repo_does_not_seal_that_commit(
    tmp_path: Path,
) -> None:
    from research_swarm.engine_identity import capture_engine_identity

    foreign = tmp_path / "dotfiles"
    foreign.mkdir()
    foreign_head = _init_repo(foreign, branch="main", dirty=False)
    nested = foreign / "uv" / "tools" / "research-swarm"
    nested.mkdir(parents=True)
    (nested / "research_swarm").mkdir()
    (nested / "research_swarm" / "__init__.py").write_text("# copied wheel\n", encoding="utf-8")

    identity = capture_engine_identity(root=nested)

    assert identity["source"] == "installed"
    assert identity["commit"] is None
    assert identity["branch"] is None
    assert identity["dirty"] is None
    assert identity["commit"] != foreign_head
    assert identity["package_version"]
    assert len(identity["distribution_tree_sha256"]) == 64


def test_identities_match_compares_receipt_fields() -> None:
    from research_swarm.engine_identity import identities_match

    left = _identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "feat/one", False)
    same = dict(left)
    same["schema_version"] = "engine-identity.v1"
    different = _identity("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "feat/one", False)

    assert identities_match(left, same) is True
    assert identities_match(left, different) is False
    assert identities_match(None, left) is False
    assert identities_match(left, None) is False


def test_supervisor_refuses_mismatched_engine_identity_before_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "feat/worktree", False)
    running = _identity("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", "main", False)
    current = {"value": started}
    _patch_capture(monkeypatch, current)

    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
        provider_factory=lambda: (_ for _ in ()).throw(
            AssertionError("provider must not be constructed on ENGINE_IDENTITY_MISMATCH")
        ),
    )
    run = catalog.create_run(
        {"question": "q", "deliverable": "d"},
        owner_id="owner",
        client_id="codex",
    )
    current["value"] = running

    with pytest.raises(ServiceError) as failure:
        service.supervise(run.run_id)

    assert failure.value.code == "ENGINE_IDENTITY_MISMATCH"
    record = catalog.get_run(run.run_id, "owner", "codex")
    assert record.state is RunState.QUEUED
    assert record.lease_owner is None
    assert record.result is not None
    assert record.result["error"]["code"] == "ENGINE_IDENTITY_MISMATCH"
    assert record.result["error"]["expected"]["commit"] == started["commit"]
    assert record.result["error"]["actual"]["commit"] == running["commit"]
    from research_swarm.engine_identity import ENGINE_IDENTITY_MISMATCH_RELATIVE

    mismatch = catalog.archive(run.run_id).read_json(ENGINE_IDENTITY_MISMATCH_RELATIVE)
    assert mismatch["code"] == "ENGINE_IDENTITY_MISMATCH"
    events = [
        json.loads(line)
        for line in catalog.archive(run.run_id).events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(event["event_type"] == "ENGINE_IDENTITY_MISMATCH" for event in events)
    polled = service.get_research(run.run_id)
    assert polled["state"] == "QUEUED"
    assert polled["result"]["error"]["code"] == "ENGINE_IDENTITY_MISMATCH"
    assert "recovery_requested" not in polled


def test_create_run_stamps_engine_identity_for_cli_and_mcp_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = _identity("cccccccccccccccccccccccccccccccccccccccc", "feat/issue-69", False)
    _patch_capture(monkeypatch, {"value": started})
    catalog = Catalog(tmp_path)
    service = ResearchService(
        root=tmp_path,
        owner_id="owner",
        client_id="codex",
        catalog=catalog,
        launcher=lambda _: None,
    )
    created = service.start_research(
        {"question": "q", "deliverable": "d"},
        idempotency_key="stamp-identity",
        roster=minimal_qualified_roster(),
    )
    from research_swarm.engine_identity import ENGINE_IDENTITY_RELATIVE, load_engine_identity

    stamped = load_engine_identity(catalog.archive(created["run_id"]))
    assert stamped is not None
    assert stamped["commit"] == started["commit"]
    assert (catalog.archive(created["run_id"]).path / ENGINE_IDENTITY_RELATIVE).is_file()
