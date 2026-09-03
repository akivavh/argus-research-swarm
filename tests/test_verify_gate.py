"""Issue #52: the gate receipt records collected tests and blocks shrinkage."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_gate.py"
_SPEC = importlib.util.spec_from_file_location("verify_gate", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
verify_gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_gate)

_ROOT = Path(__file__).resolve().parents[1]


def test_cuenta_recogidos_from_collected_line() -> None:
    salida = "============================= test session starts =============================\ncollected 414 items\n\n414 passed in 12.0s\n"
    assert verify_gate.cuenta_recogidos(salida) == 414


def test_cuenta_recogidos_from_quiet_summary() -> None:
    salida = "..........                                                               [100%]\n400 passed, 14 skipped in 12.0s\n"
    assert verify_gate.cuenta_recogidos(salida) == 414


def test_same_collected_does_not_block() -> None:
    assert verify_gate.razon_encogimiento(414, 414) is None
    assert verify_gate.razon_encogimiento(None, 414) is None
    assert verify_gate.razon_encogimiento(414, None) is None


def test_fewer_collected_blocks_naming_both_counts() -> None:
    reason = verify_gate.razon_encogimiento(414, 400)
    assert reason is not None
    assert "400" in reason
    assert "414" in reason


def test_recibo_stores_collected(tmp_path: Path) -> None:
    dest = tmp_path / "gate-last.json"
    verify_gate.escribir_recibo(True, dest=dest, collected=414)
    payload = json.loads(dest.read_text(encoding="utf-8"))
    assert payload["passed"] is True
    assert payload["collected"] == 414


def test_baseline_never_lowers() -> None:
    assert verify_gate.collected_baseline(414, 400) == 414
    assert verify_gate.collected_baseline(414, 420) == 420
    assert verify_gate.collected_baseline(None, 414) == 414
    assert verify_gate.collected_baseline(414, None) == 414


def test_permission_deny_covers_the_receipt() -> None:
    text = (_ROOT / ".grok" / "config.toml").read_text(encoding="utf-8")
    for rule in (
        "Edit(.grok/gate-last.json)",
        "Write(.grok/gate-last.json)",
        "Bash(rm *gate-last*)",
        "Bash(del *gate-last*)",
        "Bash(Remove-Item *gate-last*)",
    ):
        assert rule in text, rule
