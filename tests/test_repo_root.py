"""Gate scripts measure the checkout in the hook payload cwd.

The Stop hook invokes verify_gate.py by absolute path to the principal
checkout. A git worktree is a different tree; without this derivation the
suite that decides the turn is the principal's, not the one just edited.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name: str):
    path = _SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


repo_root = _load("repo_root")
verify_gate = _load("verify_gate")
log_gate_ceded = _load("log_gate_ceded")
guard_issue_create = _load("guard_issue_create")


def _fake_script(tmp_path: Path) -> Path:
    script = tmp_path / "principal" / "scripts" / "verify_gate.py"
    script.parent.mkdir(parents=True)
    script.write_text("# dummy\n", encoding="utf-8")
    return script


def _checkout(tmp_path: Path, name: str = "worktree") -> Path:
    root = tmp_path / name
    root.mkdir()
    (root / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    (root / "research_swarm").mkdir()
    return root


def test_valid_cwd_is_the_root(tmp_path: Path) -> None:
    script = _fake_script(tmp_path)
    checkout = _checkout(tmp_path)
    assert repo_root.derive_repo_root(checkout, script_file=script) == checkout.resolve()


def test_missing_cwd_falls_back_to_script_location(tmp_path: Path) -> None:
    script = _fake_script(tmp_path)
    expected = (tmp_path / "principal").resolve()
    assert repo_root.derive_repo_root(None, script_file=script) == expected
    assert repo_root.derive_repo_root("", script_file=script) == expected


def test_cwd_without_pyproject_falls_back_to_script_location(tmp_path: Path) -> None:
    script = _fake_script(tmp_path)
    other = tmp_path / "random"
    other.mkdir()
    assert (
        repo_root.derive_repo_root(other, script_file=script)
        == (tmp_path / "principal").resolve()
    )


def test_cwd_without_research_swarm_falls_back(tmp_path: Path) -> None:
    script = _fake_script(tmp_path)
    almost = tmp_path / "almost"
    almost.mkdir()
    (almost / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert (
        repo_root.derive_repo_root(almost, script_file=script)
        == (tmp_path / "principal").resolve()
    )


def test_verify_gate_reads_cwd_from_payload(tmp_path: Path) -> None:
    script = Path(verify_gate.__file__).resolve()
    checkout = _checkout(tmp_path)
    assert verify_gate.repo_from_event({"cwd": str(checkout)}) == checkout.resolve()
    assert verify_gate.repo_from_event({}) == script.parent.parent
    assert verify_gate.repo_from_event({"cwd": str(tmp_path)}) == script.parent.parent


def test_log_gate_ceded_writes_under_derived_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GATE_LOG", raising=False)
    checkout = _checkout(tmp_path)
    expected = checkout.resolve() / ".grok" / "gate-ceded.jsonl"
    assert log_gate_ceded.log_path_for({"cwd": str(checkout)}) == expected
    script_root = Path(log_gate_ceded.__file__).resolve().parent.parent
    assert log_gate_ceded.log_path_for({}) == script_root / ".grok" / "gate-ceded.jsonl"
    assert (
        log_gate_ceded.log_path_for({"cwd": str(tmp_path)})
        == script_root / ".grok" / "gate-ceded.jsonl"
    )


def test_guard_issue_create_templates_follow_derived_root(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path)
    expected = checkout.resolve() / ".github" / "ISSUE_TEMPLATE"
    assert guard_issue_create.templates_dir(checkout) == expected
    script_root = Path(guard_issue_create.__file__).resolve().parent.parent
    assert (
        guard_issue_create.templates_dir(None)
        == script_root / ".github" / "ISSUE_TEMPLATE"
    )
    assert (
        guard_issue_create.templates_dir(tmp_path)
        == script_root / ".github" / "ISSUE_TEMPLATE"
    )
