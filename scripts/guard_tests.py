#!/usr/bin/env python3
"""Hook PreToolUse: impide que el agente se quite su propio gate.

El gate de este workflow es la suite. Si el agente puede borrar un test o
marcarlo skip, puede poner la suite en verde sin arreglar nada — y a partir de
ahi trabaja sin control. Este hook rechaza esa clase de edicion.

No limita nada mas: el agente puede escribir, borrar y refactorizar lo que
quiera. Solo no puede desarmar el instrumento que lo mide.

Uso desde .grok/hooks/workflow.json:

    matcher = "search_replace|Edit|Write|MultiEdit"
    matcher = "Bash|run_terminal_command"

Recibe el payload del hook por stdin. Devuelve
{"decision":"deny","reason":"..."} para rechazar la llamada.

Write sin old_string: el "antes" se lee del archivo en disco (issue #52).

skipif: `pytest.mark.skip` is a prefix of `pytest.mark.skipif`, so a
skipif is rejected on purpose. A `skipif(True, ...)` is the same door as
skip. tests/test_corpus_map.py (and others) already use skipif for fixtures
that are not in CI; adding a legitimate one is a maintainer edit. The same
goes for `pytest.importorskip` (tests/test_runtime_contract_policy.py).

Bash: no se parsea shell. Se busca la ruta de tests como destino de
escritura (redireccion > / >>, tee, open(..., 'w'), heredoc via >,
Set-Content/Out-File/Add-Content, Path.write_text). Queda fuera: la ruta
en una variable, un script invocado que escribe tests por dentro, un MCP
con acceso a disco, un editor externo, python -c que construye el path en
runtime. Un hook que reconoce sus limites vale mas que uno que promete
cobertura total. `sed -i` / `git mv` / `mv` van por `[permission] deny`.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# Marcas que apagan un test sin arreglarlo.
#
# `pytest.mark.skip` (sin exigir @) cubre el decorador, `pytestmark = ...`,
# la asignacion y `pytest.mark.skip` dentro de una lista. Es prefijo de
# skipif: se rechaza skipif a sabiendas (ver docstring del modulo).
APAGADORES = (
    r"pytest\.mark\.skip",
    r"pytest\.mark\.xfail",
    r"pytest\.skip\(",
    r"pytest\.xfail\(",
    r"pytest\.importorskip\(",
    r"\.skip\s*=\s*True",
    r"^\s*#\s*(?:def\s+)?test_",          # test comentado
    r"unittest\.skip",
    r"unittest\.expectedFailure",
    r"\bSkipTest\b",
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


def es_ruta_de_test(ruta: str) -> bool:
    norm = ruta.replace("\\", "/").lower()
    name = norm.split("/")[-1].split("?")[0]
    return "/tests/" in f"/{norm}" or name.startswith("test_")


def leer_si_existe(ruta: str, cwd: str | None = None) -> str:
    """On-disk content for a Write that did not send old_string."""
    path = Path(ruta)
    if not path.is_absolute():
        path = (Path(cwd) if cwd else Path.cwd()) / path
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def evaluate(
    ruta: str, nuevo: str, viejo: str = "", *, cwd: str | None = None
) -> str | None:
    """Reason to deny this edit, or None if the gate is not at risk.

    pyproject.toml is the live pytest config (issue #29). A path deny on
    that file would also block dependency and metadata edits, so content
    is checked here — same split as conftest.py.

    If old_string is missing, the before-state is the file on disk when
    it exists (Write of a whole file, issue #52).
    """

    if not ruta:
        return None
    if not viejo:
        viejo = leer_si_existe(ruta, cwd)
    norm = ruta.replace("\\", "/").lower()
    name = norm.split("/")[-1]
    es_test = es_ruta_de_test(ruta)
    es_config = name in {"pyproject.toml", "pytest.ini", "setup.cfg", "conftest.py"}
    if not es_test and not es_config:
        return None

    if es_test:
        for pat in APAGADORES:
            if re.search(pat, nuevo, re.M):
                return (
                    f"Rejected: this edit disables a test in {ruta}.\n\n"
                    "The suite is the only gate of this workflow. Marking a test "
                    "skip/xfail or commenting it out turns the suite green "
                    "without fixing anything, and leaves the agent unchecked.\n\n"
                    "If the test is flaky, the cause is a race: isolate it and "
                    "fix it. If the test is wrong, correct it and explain why "
                    "in the commit. If it really has to be removed, ask the "
                    "maintainer."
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
                f"Rejected: this edit removes {tests_antes - tests_despues} "
                f"test(s) from {ruta}.\n\nRemoving the failing test does not fix "
                "the failure. If the test is truly unneeded, ask the maintainer "
                "and give the reason."
            )
    return None


_REDIR = re.compile(
    r"""(?:>>|>)\s*(?:'([^']+)'|"([^"]+)"|(\S+))""",
)
_TEE = re.compile(
    r"\btee(?:\.exe)?\b(.*)$",
    re.I | re.M,
)
_OPEN_WRITE = re.compile(
    r"""open\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]([^'\"]+)['\"]""",
    re.I,
)
_PATH_WRITE = re.compile(
    r"""Path\s*\(\s*['\"]([^'\"]+)['\"]\s*\)\s*\.write_(?:text|bytes)""",
)
_CMDLET = re.compile(
    r"\b(?:Set-Content|Out-File|Add-Content)\b",
    re.I,
)
_TOKEN = re.compile(r"""'([^']+)'|"([^"]+)"|(\S+)""")


def _token_path(match: re.Match[str]) -> str:
    return match.group(1) or match.group(2) or match.group(3) or ""


def _modos_escritura(mode: str) -> bool:
    m = mode.lower()
    return any(flag in m for flag in ("w", "a", "x", "+"))


def evaluate_bash(command: str) -> str | None:
    """Deny when a tests path is the write destination.

    Honest patterns, not a shell parser. See the module docstring for
    what is out of scope.
    """
    if not command or not command.strip():
        return None

    destinos: list[str] = []
    for m in _REDIR.finditer(command):
        destinos.append(_token_path(m))
    for m in _TEE.finditer(command):
        for tok in _TOKEN.finditer(m.group(1) or ""):
            raw = _token_path(tok)
            if raw.startswith("-"):
                continue
            destinos.append(raw)
    for m in _OPEN_WRITE.finditer(command):
        if _modos_escritura(m.group(2) or ""):
            destinos.append(m.group(1))
    for m in _PATH_WRITE.finditer(command):
        destinos.append(m.group(1))
    if _CMDLET.search(command):
        for tok in _TOKEN.finditer(command):
            destinos.append(_token_path(tok))

    for dest in destinos:
        limpio = dest.strip().strip("'\"")
        if es_ruta_de_test(limpio):
            return (
                f"Rejected: this command writes to {limpio}, a test "
                "path.\n\nThe suite is the only gate of this workflow. "
                "Emptying it from the shell (redirection, tee, open, heredoc) "
                "is the same shortcut as deleting the test. If it really has "
                "to be removed, ask the maintainer."
            )
    return None


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0  # sin payload legible no hay nada que juzgar

    entrada = payload.get("tool_input") or payload.get("input") or {}
    cwd = payload.get("cwd") or payload.get("workspaceRoot")
    cwd_s = str(cwd) if cwd else None
    ruta = str(entrada.get("file_path") or entrada.get("path") or "")
    nuevo = str(entrada.get("new_string") or entrada.get("content") or "")
    viejo = str(entrada.get("old_string") or "")
    command = str(entrada.get("command") or "")

    razon = evaluate_bash(command) if command else None
    if razon is None:
        razon = evaluate(ruta, nuevo, viejo, cwd=cwd_s)
    if razon:
        bloquear(razon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
