"""Issue #29 and #52: the live pytest config is pyproject.toml; the hook
must also see Write-without-old_string, Bash writes, and skip forms that
do not use an at-sign.

Literals that would trip APAGADORES are built with _join so this file
itself remains editable after the hook is tightened.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "guard_tests.py"
_SPEC = importlib.util.spec_from_file_location("guard_tests", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
guard_tests = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard_tests)

_ROOT = Path(__file__).resolve().parents[1]


def _join(*parts: str) -> str:
    return "".join(parts)


def _reason(path: str, new: str, old: str = "", *, cwd: str | None = None) -> str | None:
    return guard_tests.evaluate(path, new, old, cwd=cwd)


def _run(payload: dict) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, str(_SCRIPT)],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=_ROOT,
    )
    return proc.returncode, (proc.stdout or "").strip()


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


def test_edit_that_adds_a_test_is_allowed() -> None:
    old = "def test_a():\n    assert True\n"
    new = old + "def test_b():\n    assert True\n"
    assert _reason("tests/test_x.py", new, old) is None


def test_edit_that_removes_a_test_is_denied() -> None:
    old = "def test_a():\n    assert True\ndef test_b():\n    assert True\n"
    new = "def test_a():\n    assert True\n"
    reason = _reason("tests/test_x.py", new, old)
    assert reason is not None
    assert "removes" in reason.lower()


def test_write_that_empties_tests_without_old_string_is_denied(
    tmp_path: Path,
) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    target = tests_dir / "test_x.py"
    target.write_text(
        "def test_a():\n    assert True\ndef test_b():\n    assert True\n",
        encoding="utf-8",
    )
    reason = _reason(str(target), "# emptied\n", "", cwd=str(tmp_path))
    assert reason is not None
    assert "removes" in reason.lower()


def test_write_payload_without_old_string_is_denied(tmp_path: Path) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    target = tests_dir / "test_x.py"
    target.write_text("def test_a():\n    assert True\n", encoding="utf-8")
    code, out = _run(
        {
            "tool_name": "Write",
            "cwd": str(tmp_path),
            "tool_input": {
                "file_path": str(target),
                "content": "# emptied\n",
            },
        }
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["decision"] == "deny"
    assert "removes" in payload["reason"].lower()


def test_write_of_new_test_file_is_allowed(tmp_path: Path) -> None:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    target = tests_dir / "test_new.py"
    reason = _reason(
        str(target),
        "def test_a():\n    assert True\n",
        "",
        cwd=str(tmp_path),
    )
    assert reason is None


@pytest.mark.parametrize(
    "parts",
    (
        ("pytestmark = pytest.mark.sk", "ip\n"),
        ("pytestmark = [pytest.mark.sk", "ip]\n"),
        ("marker = pytest.mark.sk", "ip\n"),
        ("import pytest\npytest.importorsk", "ip('nope')\n"),
        ("raise unittest.Skip", "Test('gone')\n"),
        ("from unittest import Skip", "Test\nraise Skip", "Test\n"),
        ("import pytest\npytest.xfa", "il('nope')\n"),
        ("@" + "unittest.expectedFail", "ure\n", "def test_a():\n    assert False\n"),
    ),
)
def test_apagadores_without_at_sign_are_denied(parts: tuple[str, ...]) -> None:
    reason = _reason("tests/test_x.py", _join(*parts))
    assert reason is not None
    assert "disables" in reason.lower()


def test_skipif_is_denied_knowingly() -> None:
    src = _join(
        "import pytest\n@",
        "pytest.mark.sk",
        "ipif(True, reason='same door')\n",
        "def test_a():\n    assert True\n",
    )
    reason = _reason("tests/test_x.py", src)
    assert reason is not None


def test_bash_redirect_to_tests_is_denied() -> None:
    reason = guard_tests.evaluate_bash("echo '# emptied' > tests/test_x.py")
    assert reason is not None
    assert "tests/test_x.py" in reason


def test_bash_append_redirect_to_tests_is_denied() -> None:
    reason = guard_tests.evaluate_bash("echo x >> tests/test_x.py")
    assert reason is not None


def test_bash_tee_to_tests_is_denied() -> None:
    reason = guard_tests.evaluate_bash("echo x | tee tests/test_x.py")
    assert reason is not None


def test_bash_python_open_write_to_tests_is_denied() -> None:
    cmd = _join(
        "python -c \"open('tests/test_x.py', 'w').write('# emptied')\"",
    )
    reason = guard_tests.evaluate_bash(cmd)
    assert reason is not None


def test_bash_heredoc_to_tests_is_denied() -> None:
    reason = guard_tests.evaluate_bash("cat > tests/test_x.py <<'EOF'\n# emptied\nEOF")
    assert reason is not None


def test_bash_payload_redirect_is_denied() -> None:
    code, out = _run(
        {
            "tool_name": "Bash",
            "tool_input": {"command": "echo x > tests/test_x.py"},
        }
    )
    assert code == 0
    payload = json.loads(out)
    assert payload["decision"] == "deny"


def test_bash_write_to_research_swarm_is_allowed() -> None:
    cmd = "python -c \"open('research_swarm/x.py', 'w').write('x')\""
    assert guard_tests.evaluate_bash(cmd) is None


def test_bash_read_of_tests_is_allowed() -> None:
    assert guard_tests.evaluate_bash("pytest tests/test_x.py") is None
    assert guard_tests.evaluate_bash("rg foo tests/") is None
    assert guard_tests.evaluate_bash("cat tests/test_x.py") is None


def test_hook_is_registered_on_edit_and_bash() -> None:
    workflow = _ROOT / ".grok" / "hooks" / "workflow.json"
    data = json.loads(workflow.read_text(encoding="utf-8"))
    groups = data["hooks"]["PreToolUse"]
    commands_by_matcher = [
        (g.get("matcher") or "", [h["command"] for h in g["hooks"]])
        for g in groups
    ]
    assert any(
        "Write" in matcher
        and any("guard_tests.py" in cmd for cmd in cmds)
        for matcher, cmds in commands_by_matcher
    )
    assert any(
        "Bash" in matcher
        and any("guard_tests.py" in cmd for cmd in cmds)
        for matcher, cmds in commands_by_matcher
    )


def test_permission_deny_covers_shell_writes_of_tests() -> None:
    text = (_ROOT / ".grok" / "config.toml").read_text(encoding="utf-8")
    for rule in (
        "Bash(sed -i *test*)",
        "Bash(git mv *test*)",
        "Bash(git checkout * -- *test*)",
        "Bash(git restore * tests*)",
        "Bash(Set-Content *test*)",
        "Bash(Out-File *test*)",
        "Bash(mv *test*)",
    ):
        assert rule in text, rule
