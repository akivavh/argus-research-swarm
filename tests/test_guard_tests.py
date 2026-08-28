"""Issue #29: the live pytest config is pyproject.toml, not pytest.ini."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_tests.py"
_SPEC = importlib.util.spec_from_file_location("guard_tests", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
guard_tests = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard_tests)


def _reason(path: str, new: str, old: str = "") -> str | None:
    return guard_tests.evaluate(path, new, old)


def test_pyproject_ignore_addopts_is_denied() -> None:
    reason = _reason(
        "pyproject.toml",
        'addopts = "-ra --ignore tests"\n',
    )
    assert reason is not None
    assert "pyproject.toml" in reason


def test_pyproject_empty_testpaths_is_denied() -> None:
    reason = _reason("pyproject.toml", "testpaths = []\n")
    assert reason is not None


def test_pyproject_dependency_edit_is_allowed() -> None:
    reason = _reason(
        "pyproject.toml",
        'dependencies = ["pytest>=8"]\n',
    )
    assert reason is None


def test_conftest_collect_ignore_still_denied() -> None:
    reason = _reason(
        "tests/conftest.py",
        "collect_ignore = ['test_self_loop.py']\n",
    )
    assert reason is not None
