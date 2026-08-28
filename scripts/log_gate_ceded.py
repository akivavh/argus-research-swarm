#!/usr/bin/env python3
"""Hook StopCancelled: registra cuando el turno acabo SIN completarse.

`Stop` solo dispara en un final genuino. Cuando el turno muere por
`max_turns` o por `no_progress`, dispara `StopCancelled` en su lugar — y el
gate de la suite nunca llego a correr.

Eso importa porque un turno que acaba asi **no cuenta como terminado** (R11).
Sin este registro, un loop podria dar vueltas agotando turnos y nadie lo
sabria: el `Stop` no aparece en ningun log porque nunca ocurrio.

Es un hook pasivo: observa, no bloquea.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

DESTINO = Path(os.environ.get("GATE_LOG") or Path(__file__).parent.parent / ".grok" / "gate-ceded.jsonl")


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        payload = {}

    fila = {
        "cuando": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "razon": payload.get("reason") or payload.get("matcher") or "desconocida",
        "session_id": payload.get("session_id"),
        "cwd": payload.get("cwd"),
    }
    try:
        DESTINO.parent.mkdir(parents=True, exist_ok=True)
        with DESTINO.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(fila, ensure_ascii=False) + "\n")
    except OSError:
        pass  # pasivo: si no puede escribir, no estorba el turno
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
