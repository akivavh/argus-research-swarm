#!/usr/bin/env python3
"""Gate de salida para el hook Stop de Grok Build.

Corre la suite y decide si el agente puede darse por terminado. No opina:
cuenta. Si la suite falla, devuelve el bloqueo con los tests concretos que
fallaron para que el agente sepa qué arreglar.

Uso desde .grok/config.toml:

    [[hooks.Stop]]
      [[hooks.Stop.hooks]]
      type = "command"
      command = "python \"$GROK_WORKSPACE_ROOT/scripts/verify_gate.py\""
      timeout = 900

El hook lo invoca con la raiz del workspace que Grok inyecta en
GROK_WORKSPACE_ROOT (cada worktree corre su copia). La suite y el
recibo se aplican al cwd del payload cuando ese directorio tiene
pyproject.toml y research_swarm/; si no, a la ubicacion de este script.

Contrato de salida (documentado en el user-guide de Grok):
  - stdout {"decision":"block","reason":"..."}  -> el turno NO termina
  - salida vacia / exit 0                        -> el turno puede terminar

Variables:
  VERIFY_REPEAT   veces que se repite la suite (default 1). Para demostrar que
                  un flaky esta arreglado se usa 20: un flaky no se demuestra
                  con una corrida verde, se demuestra con repeticion.
  VERIFY_ARGS     argumentos extra para pytest.

El recibo `.grok/gate-last.json` incluye `collected`. Si esa cifra baja
respecto del recibo anterior, el gate bloquea aunque la suite este verde
(issue #52). It is a tripwire, not a wall: the maintainer deletes the
receipt to accept a legitimate reduction. El deny cubre Edit/Write/rm del archivo; un `>`
desde shell sobre ese path solo lo ve guard_tests.py.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from scripts.repo_root import derive_repo_root
except ImportError:
    from repo_root import derive_repo_root  # type: ignore[no-redef]

REPO = Path(__file__).resolve().parent.parent
REPEAT = int(os.environ.get("VERIFY_REPEAT", "1"))
EXTRA = os.environ.get("VERIFY_ARGS", "").split()


GATE_RECEIPT = REPO / ".grok" / "gate-last.json"


def repo_from_event(evento: dict | None, *, script_file: Path | None = None) -> Path:
    evento = evento or {}
    return derive_repo_root(
        evento.get("cwd") or evento.get("workspaceRoot"),
        script_file=script_file or Path(__file__),
    )


def escribir_recibo(
    passed: bool,
    reason: str | None = None,
    *,
    dest: Path | None = None,
    collected: int | None = None,
) -> None:
    path = dest if dest is not None else GATE_RECEIPT
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "passed": passed,
        "at": datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
    }
    if reason:
        payload["reason"] = reason
    if collected is not None:
        payload["collected"] = collected
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


def leer_recibo(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cuenta_recogidos(salida: str) -> int | None:
    """Number of tests pytest collected, or None if it cannot be read.

    Prefers the `collected N items` line. With `-q` that line is hidden, so
    the fallback sums passed/failed/skipped/xfailed/xpassed/deselected/errors
    from the summary, then the progress-bar length if the bar reached 100%.
    """
    m = re.search(r"\bcollected\s+(\d+)\s+items?\b", salida, re.I)
    if m:
        return int(m.group(1))
    linea = None
    for raw in reversed(salida.strip().splitlines()):
        if re.search(r"\b\d+\s+(passed|failed|error|errors)\b", raw):
            linea = raw
            break
    if linea is not None:
        total = 0
        for clave in (
            "passed",
            "failed",
            "skipped",
            "xfailed",
            "xpassed",
            "deselected",
        ):
            hit = re.search(rf"(\d+)\s+{clave}\b", linea)
            if hit:
                total += int(hit.group(1))
        err = re.search(r"(\d+)\s+errors\b", linea)
        if err:
            total += int(err.group(1))
        else:
            err = re.search(r"(\d+)\s+error\b", linea)
            if err:
                total += int(err.group(1))
        if total:
            return total
    barra = "".join(re.findall(r"^([.sFExX]+)\s+\[\s*\d+%\]", salida, re.M))
    completa = "[100%]" in salida.replace(" ", "")
    if barra and completa:
        return len(barra)
    return None


def razon_encogimiento(previo: int | None, actual: int | None) -> str | None:
    if not isinstance(previo, int) or not isinstance(actual, int):
        return None
    if actual < previo:
        return (
            f"The suite collected {actual} tests; the previous receipt had "
            f"{previo}. A reduction is not accepted on its own: if it is "
            "legitimate, the maintainer deletes .grok/gate-last.json (it is in "
            ".gitignore). This receipt is a tripwire, not a wall: it covers "
            "the doors nobody enumerated."
        )
    return None


def collected_baseline(previo: int | None, actual: int | None) -> int | None:
    """Never lower the stored count; the maintainer deletes the receipt to accept a shrink."""
    if previo is None:
        return actual
    if actual is None:
        return previo
    return max(previo, actual)


def bloquear(
    razon: str, *, dest: Path | None = None, collected: int | None = None
) -> None:
    escribir_recibo(False, razon, dest=dest, collected=collected)
    print(json.dumps({"decision": "block", "reason": razon}, ensure_ascii=False))
    sys.exit(0)


def leer_evento(espera: float = 2.0) -> dict:
    """Lee el payload del hook de stdin sin colgarse si nadie lo cierra.

    Grok pasa el evento por stdin y cierra el descriptor, asi que la lectura
    termina sola. Pero al invocar el script a mano el descriptor queda abierto y
    `read()` bloquea para siempre. Un hilo daemon con espera corta cubre ambos.
    """
    resultado: dict = {}

    def _leer() -> None:
        try:
            resultado.update(json.loads(sys.stdin.read() or "{}"))
        except (json.JSONDecodeError, ValueError, OSError):
            pass

    hilo = threading.Thread(target=_leer, daemon=True)
    hilo.start()
    hilo.join(espera)
    return resultado


def correr(i: int, repo: Path) -> tuple[bool | None, str]:
    """Corre la suite. Devuelve (verde, salida).

    `verde` es True/False segun el RESUMEN de pytest, no segun su codigo de
    salida. La diferencia importa: en esta maquina pytest termina con codigo de
    error aunque los 414 tests pasen, porque su limpieza de temporales revienta
    con `PermissionError [WinError 5] ... pytest-current`. Fiarse del codigo de
    salida bloquearia al agente para siempre por un fallo que no es del codigo.

    Devuelve None cuando el resumen no se puede leer: ahi no se puede afirmar
    que la suite pasa, y el gate bloquea con la salida cruda para que el agente
    vea que ocurrio.
    """
    # `--color=no` no es cosmetico: con color, pytest emite el resumen como
    # `\x1b[32m441 passed\x1b[0m`, y el `\b\d+\s+passed\b` de `leer_resumen` no
    # casa porque el codigo ANSI pega una `m` al numero. El gate entonces no
    # encuentra resumen, cae al respaldo y puede bloquear una suite verde.
    # Encontrado el 2026-08-27, corriendo el gate desde una sesion con TTY.
    r = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--no-header", "--tb=no", "-rf",
         "--color=no", *EXTRA],
        cwd=repo, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=1800,
    )
    return leer_resumen((r.stdout or "") + (r.stderr or ""))


def leer_resumen(salida: str) -> tuple[bool | None, str]:
    """Lee la linea final de pytest: '414 passed, 12 skipped in 61.38s'."""
    linea = None
    for l in reversed(salida.strip().splitlines()):
        if re.search(r"\b\d+\s+(passed|failed|error|errors)\b", l):
            linea = l
            break
    if linea is None:
        # Sin linea de resumen. Puede que pytest reventara en su teardown
        # DESPUES de correr todo: en esta maquina la limpieza de temporales
        # aborta antes de imprimir el resumen, con la suite entera pasada.
        #
        # La barra de progreso sigue siendo evidencia: un caracter por test,
        # '.' pasa, 's' skip, 'F' falla, 'E' error. Si llego al [100%] y no hay
        # ni F ni E, los tests pasaron aunque nadie lo resumiera.
        barra = "".join(re.findall(r"^([.sFExX]+)\s+\[\s*\d+%\]", salida, re.M))
        completa = "[100%]" in salida.replace(" ", "")
        if barra and completa:
            return ("F" not in barra and "E" not in barra), salida
        return None, salida

    def cuenta(clave: str) -> int:
        m = re.search(rf"(\d+)\s+{clave}", linea)
        return int(m.group(1)) if m else 0

    rojos = cuenta("failed") + cuenta("errors") + cuenta("error")
    verdes = cuenta("passed")
    if rojos == 0 and verdes > 0:
        return True, salida          # verde, aunque el exit code diga lo contrario
    return False, salida


def fallos(salida: str) -> list[str]:
    encontrados = re.findall(r"^(?:FAILED|ERROR)\s+(\S+)", salida, re.M)
    if encontrados:
        return encontrados
    # respaldo: pytest tambien nombra los tests en la linea de resumen corta
    return re.findall(r"^\S+::\S+", salida, re.M)


def main() -> int:
    # El Stop tambien dispara al cerrar la sesion (reason channel_closed /
    # shutdown) y ahi su decision se ignora: correr la suite entera seria tirar
    # 90 segundos a la basura. La doc pide filtrar por end_turn.
    # Y stopHookActive avisa de que ya venimos de un bloqueo previo en este
    # turno; sirve para no insistir sobre algo que no va a resolverse.
    evento = leer_evento() or {}
    razon_evento = evento.get("reason")
    if razon_evento and razon_evento != "end_turn":
        return 0

    repo = repo_from_event(evento)
    receipt = repo / ".grok" / "gate-last.json"

    previo = leer_recibo(receipt).get("collected")
    previo_n = previo if isinstance(previo, int) else None
    ultimo_collected: int | None = None

    rojas: dict[str, int] = {}
    for i in range(1, REPEAT + 1):
        try:
            ok, salida = correr(i, repo)
        except subprocess.TimeoutExpired:
            bloquear(f"La suite excedio 30 min en la corrida {i}/{REPEAT}. "
                     "Un test colgado cuenta como fallo, no como pase.",
                     dest=receipt,
                     collected=collected_baseline(previo_n, ultimo_collected))
        ultimo_collected = cuenta_recogidos(salida)
        if ok is True:
            continue                     # verde segun el resumen
        if ok is None:
            cola = "\n".join(salida.strip().splitlines()[-12:])
            rojas[f"no se pudo leer el resumen de pytest:\n{cola}"] = REPEAT
            break                        # sin resumen no hay nada que contar
        nombrados = fallos(salida) or ["(la suite reporta fallos sin nombrarlos)"]
        for t in nombrados:
            rojas[t] = rojas.get(t, 0) + 1

    baseline = collected_baseline(previo_n, ultimo_collected)
    if not rojas:
        encoge = razon_encogimiento(previo_n, ultimo_collected)
        if encoge:
            bloquear(encoge, dest=receipt, collected=previo_n)
        escribir_recibo(True, dest=receipt, collected=baseline)
        return 0

    lineas = [f"{t}  (falla en {n} de {REPEAT} corridas)"
              for t, n in sorted(rojas.items(), key=lambda x: -x[1])]
    intermitentes = [t for t, n in rojas.items() if n < REPEAT]
    detalle = "\n".join(lineas[:15])
    aviso = ""
    if intermitentes and REPEAT > 1:
        aviso = ("\n\nHay tests que fallan solo en algunas corridas: son flaky. "
                 "Un flaky NO se arregla borrandolo ni marcandolo skip — eso "
                 "quita el gate. Se arregla la carrera que lo causa.")
    bloquear(f"La suite no esta verde tras {REPEAT} corrida(s). No puedes "
             f"terminar todavia.\n\n{detalle}{aviso}", dest=receipt,
             collected=baseline)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
