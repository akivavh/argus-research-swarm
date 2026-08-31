#!/usr/bin/env python3
"""Hook PreToolUse: impide que un cuerpo de PR cierre un issue.

Cerrar un issue es declarar el problema resuelto, y ese juicio es de Akiva.
`Bash(gh issue close:*)` cubre el comando. GitHub cierra también al mergear
si el título, el cuerpo o el mensaje de commit contienen una de sus nueve
keywords seguida de una referencia — y no lee la negación: `Does not close #33.`
cerró el #33 (issue #37). Este hook mira el contenido de `gh pr create`,
`gh pr edit` y `git commit`.

Uso desde .grok/hooks/workflow.json, matcher Bash|run_terminal_command.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# Lista documentada por GitHub. El chequeo que falló buscaba solo
# closes|fixes|resolves y dio por limpio `close` (issue #37).
GITHUB_CLOSING_KEYWORDS = (
    "close",
    "closes",
    "closed",
    "fix",
    "fixes",
    "fixed",
    "resolve",
    "resolves",
    "resolved",
)

_KEYWORDS = "|".join(GITHUB_CLOSING_KEYWORDS)
_ISSUE_REF = (
    r"(?:#\d+"
    r"|[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#\d+"
    r"|https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+)"
)
_CLOSING_REF = re.compile(
    rf"\b(?:{_KEYWORDS})\b:?[ \t]+{_ISSUE_REF}",
    re.I,
)

_PR_WRITE = re.compile(r"\bgh(?:\.exe)?\s+pr\s+(?:create|edit)\b", re.I)
_GIT_COMMIT = re.compile(r"\bgit(?:\.exe)?\s+commit\b", re.I)
_FILE_FLAG = re.compile(
    r"""(?:--body-file|--file|-F)(?:\s*=\s*|\s+)(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.I,
)


def find_closing_refs(text: str) -> list[str]:
    return [m.group(0) for m in _CLOSING_REF.finditer(text or "")]


def _body_files(command: str) -> list[str]:
    paths: list[str] = []
    for m in _FILE_FLAG.finditer(command or ""):
        path = m.group(1) or m.group(2) or m.group(3) or ""
        if path and path != "-":
            paths.append(path)
    return paths


def evaluate(command: str, cwd: str | Path | None = None) -> str | None:
    """Reason to deny this bash command, or None if it cannot auto-close."""
    if not command or not (_PR_WRITE.search(command) or _GIT_COMMIT.search(command)):
        return None

    texts = [command]
    root = Path(cwd) if cwd else Path.cwd()
    for raw in _body_files(command):
        path = Path(raw)
        if not path.is_absolute():
            path = root / path
        try:
            texts.append(path.read_text(encoding="utf-8"))
        except OSError:
            continue

    hits: list[str] = []
    for text in texts:
        hits.extend(find_closing_refs(text))
    if not hits:
        return None

    shown = ", ".join(hits)
    return (
        f"Rechazado: este comando cerraría issue(s) al mergear por keyword "
        f"de GitHub ({shown}).\n\n"
        "Cerrar un issue es de Akiva: es declarar el problema resuelto. "
        "GitHub no lee la negación; la frase que dice que no cierra es la que "
        "cierra. Para referenciar sin cerrar usa 'Refs #N' o 'See #N'."
    )


def bloquear(razon: str) -> None:
    print(json.dumps({"decision": "deny", "reason": razon}, ensure_ascii=False))
    sys.exit(0)


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0

    entrada = (
        payload.get("tool_input")
        or payload.get("toolInput")
        or payload.get("input")
        or {}
    )
    command = str(entrada.get("command") or "")
    cwd = payload.get("cwd") or payload.get("workspaceRoot") or None
    razon = evaluate(command, cwd=cwd)
    if razon:
        bloquear(razon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
