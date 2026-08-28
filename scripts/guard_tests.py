#!/usr/bin/env python3
"""Hook PreToolUse: impide que el agente se quite su propio gate.

El gate de este workflow es la suite. Si el agente puede borrar un test o
marcarlo skip, puede poner la suite en verde sin arreglar nada — y a partir de
ahi trabaja sin control. Este hook rechaza esa clase de edicion.

No limita nada mas: el agente puede escribir, borrar y refactorizar lo que
quiera. Solo no puede desarmar el instrumento que lo mide.

Uso desde .grok/config.toml:

    [[hooks.PreToolUse]]
    matcher = "Edit|Write|MultiEdit|search_replace"
      [[hooks.PreToolUse.hooks]]
      type = "command"
      command = "python C:/Users/akiva/argus-research-swarm/scripts/guard_tests.py"
      timeout = 15

Recibe el payload del hook por stdin. Devuelve
{"decision":"block","reason":"..."} para rechazar la llamada.
"""
from __future__ import annotations

import json
import re
import sys

# Marcas que apagan un test sin arreglarlo.
APAGADORES = (
    r"@pytest\.mark\.skip",
    r"@pytest\.mark\.xfail",
    r"pytest\.skip\(",
    r"\.skip\s*=\s*True",
    r"^\s*#\s*(?:def\s+)?test_",          # test comentado
    r"@unittest\.skip",
)

# Lo mismo, pero por configuracion. Un conftest puede apagar media suite en una
# linea sin tocar ningun test, asi que estas marcas solo se buscan ahi.
#
# Por que aqui y no en `[permission] deny`: la regla deny es por RUTA y no puede
# fallar, pero tampoco puede leer. En la primera corrida real (2026-08-27) el
# agente tuvo que anadir una fixture `autouse` a `tests/conftest.py` para que la
# suite sobreviviera a su propio cambio en intake — una edicion legitima y
# necesaria que un deny por ruta habria rechazado, dejandolo atascado. Lo que
# distingue una fixture de un `collect_ignore` es el contenido, y eso solo lo ve
# un hook. El coste asumido: un hook que revienta falla ABIERTO.
APAGADORES_CONFIG = (
    r"\bcollect_ignore\b",
    r"\bcollect_ignore_glob\b",
    r"\bpytest_ignore_collect\b",
    r"addopts.*(?:--ignore|--deselect|\s-k\s)",
    r"testpaths\s*=\s*\[\s*\]",
)


def bloquear(razon: str) -> None:
    # PreToolUse usa "deny" (no "block": eso es de Stop/SubagentStop).
    # Un decision:deny en stdout se honra sea cual sea el exit code.
    print(json.dumps({"decision": "deny", "reason": razon}, ensure_ascii=False))
    sys.exit(0)


def evaluate(ruta: str, nuevo: str, viejo: str = "") -> str | None:
    """Reason to deny this edit, or None if the gate is not at risk.

    pyproject.toml is the live pytest config (issue #29). A path deny on
    that file would also block dependency and metadata edits, so content
    is checked here — same split as conftest.py.
    """

    if not ruta:
        return None
    norm = ruta.replace("\\", "/").lower()
    name = norm.split("/")[-1]
    es_test = "/tests/" in norm or name.startswith("test_")
    es_config = name in {"pyproject.toml", "pytest.ini", "setup.cfg", "conftest.py"}
    if not es_test and not es_config:
        return None

    if es_test:
        for pat in APAGADORES:
            if re.search(pat, nuevo, re.M):
                return (
                    f"Rechazado: esta edicion apaga un test en {ruta}.\n\n"
                    "La suite es el unico gate de este workflow. Marcar un test "
                    "skip/xfail o comentarlo pone la suite en verde sin arreglar "
                    "nada, y deja al agente sin control.\n\n"
                    "Si el test es flaky, la causa es una carrera: aislala y "
                    "arreglala. Si el test esta mal escrito, corrigelo y explica "
                    "por que en el commit. Si de verdad hay que eliminarlo, "
                    "pideselo a Akiva."
                )

    if es_config:
        for pat in APAGADORES_CONFIG:
            if re.search(pat, nuevo, re.M):
                return (
                    f"Rechazado: esta edicion apaga tests por configuracion en "
                    f"{ruta}.\n\n"
                    "`collect_ignore`, `addopts --ignore` y equivalentes sacan "
                    "archivos de la suite sin tocar un test, asi que el gate "
                    "se pone verde sin que nada se haya arreglado.\n\n"
                    "Editar dependencias o metadatos de pyproject.toml si esta "
                    "permitido: lo que se rechaza es apagar la recogida."
                )

    if es_test:
        tests_antes = len(re.findall(r"^\s*def test_", viejo, re.M))
        tests_despues = len(re.findall(r"^\s*def test_", nuevo, re.M))
        if tests_antes and tests_despues < tests_antes:
            return (
                f"Rechazado: esta edicion elimina {tests_antes - tests_despues} "
                f"test(s) de {ruta}.\n\nQuitar el test que falla no es arreglar el "
                "fallo. Si el test sobra de verdad, pideselo a Akiva con el motivo."
            )
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0  # sin payload legible no hay nada que juzgar

    entrada = payload.get("tool_input") or payload.get("input") or {}
    ruta = str(entrada.get("file_path") or entrada.get("path") or "")
    nuevo = str(entrada.get("new_string") or entrada.get("content") or "")
    viejo = str(entrada.get("old_string") or "")
    razon = evaluate(ruta, nuevo, viejo)
    if razon:
        bloquear(razon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
