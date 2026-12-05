#!/usr/bin/env python3
"""Hook PreToolUse: impide que un cuerpo de PR cierre un issue.

The maintainer authorizes an explicit CLI close after verifying the whole issue.
Este hook conserva la protección contra cierres accidentales al mergear
si el título, el cuerpo o el mensaje de commit contienen una de sus nueve
keywords seguida de una referencia — y no lee la negación: `Does not close #33.`
cerró el #33 (issue #37). Este hook mira el contenido de `gh pr create`,
`gh pr edit`, `gh pr merge` y `git commit`. Con `--fill`, lee
`git log <base>..HEAD --format=%B`. Un `--body-file` ilegible se rechaza.
`gh pr merge N` lee título y cuerpo remotos (GitHub cierra por el cuerpo
del PR). `gh pr merge` sin número literal se rechaza. También mira MCP
`issue_write` (cierre y reapertura),
`create_pull_request` / `update_pull_request` (cuerpo) y
`merge_pull_request` (mensaje de commit).

Uso desde .grok/hooks/workflow.json. Matcher Bash|run_terminal_command más
los nombres MCP medidos el 2026-09-03: toolName llega como `server__tool`,
no como `use_tool`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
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

_PR_WRITE = re.compile(r"\bgh(?:\.exe)?\s+pr\s+(?:create|edit|merge)\b", re.I)
_PR_CREATE = re.compile(r"\bgh(?:\.exe)?\s+pr\s+create\b", re.I)
_PR_MERGE = re.compile(r"\bgh(?:\.exe)?\s+pr\s+merge\b", re.I)
_PR_MERGE_NUM = re.compile(r"\bgh(?:\.exe)?\s+pr\s+merge\s+(\d+)\b", re.I)
_GIT_COMMIT = re.compile(r"\bgit(?:\.exe)?\s+commit\b", re.I)
_FILL = re.compile(r"(?:^|\s)--fill(?:-first|-verbose)?(?:\s|=|$)", re.I)
_BASE = re.compile(r"(?:^|\s)--base(?:\s+|=)(\S+)", re.I)
_FILE_FLAG = re.compile(
    r"""(?:--body-file|--file|-F)(?:\s*=\s*|\s+)(?:"([^"]+)"|'([^']+)'|(\S+))""",
    re.I,
)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_MCP_PR_TOOLS = frozenset(
    {"create_pull_request", "update_pull_request", "merge_pull_request"}
)
_MCP_STATE_TOOL = "issue_write"


def find_closing_refs(text: str) -> list[str]:
    return [m.group(0) for m in _CLOSING_REF.finditer(text or "")]


def _reject(shown: str) -> str:
    return (
        f"Rechazado: este comando cerraría issue(s) al mergear por keyword "
        f"de GitHub ({shown}).\n\n"
        "Cierra explícitamente con gh issue close tras verificar el issue completo. "
        "GitHub no lee la negación; la frase que dice que no cierra es la que "
        "cierra. Para referenciar sin cerrar usa 'Refs #N' o 'See #N'."
    )


def _hits_reason(texts: list[str]) -> str | None:
    hits: list[str] = []
    for text in texts:
        hits.extend(find_closing_refs(text))
    if not hits:
        return None
    return _reject(", ".join(hits))


def _body_files(command: str) -> list[str]:
    paths: list[str] = []
    for m in _FILE_FLAG.finditer(command or ""):
        path = m.group(1) or m.group(2) or m.group(3) or ""
        if path and path != "-":
            paths.append(path)
    return paths


def _merge_pr_number(command: str) -> str | None:
    match = _PR_MERGE_NUM.search(command or "")
    return match.group(1) if match else None


def _parse_pr_view_stdout(raw: str) -> tuple[str, str] | None:
    """Parse `gh pr view --json title,body`, including ANSI-colored stdout."""
    cleaned = _ANSI.sub("", raw or "")
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return str(data.get("title") or ""), str(data.get("body") or "")


def _remote_pr_fields(number: str, cwd: Path) -> tuple[str, str] | None:
    """Title and body of a numbered PR, or None if they cannot be read."""
    env = {**os.environ, "NO_COLOR": "1", "CLICOLOR": "0"}
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", number, "--json", "title,body"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return _parse_pr_view_stdout(proc.stdout or "")


def _fill_messages(command: str, cwd: Path) -> list[str]:
    if not _PR_CREATE.search(command) or not _FILL.search(command):
        return []
    specified = ""
    match = _BASE.search(command)
    if match:
        specified = match.group(1).strip("\"'")
    seen: set[str] = set()
    for ref in (specified, "origin/main", "main", "master"):
        if not ref or ref in seen:
            continue
        seen.add(ref)
        try:
            proc = subprocess.run(
                ["git", "log", f"{ref}..HEAD", "--format=%B"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode == 0:
            return [proc.stdout]
    return []


def _mcp_basename(name: str) -> str:
    return (name or "").rsplit("__", 1)[-1].lower()


def _mcp_args(tool_input: object) -> dict:
    if not isinstance(tool_input, dict):
        return {}
    inner = tool_input.get("tool_input") or tool_input.get("toolInput")
    if isinstance(inner, dict):
        return inner
    return tool_input


def evaluate(command: str, cwd: str | Path | None = None) -> str | None:
    """Reason to deny this bash command, or None if it cannot auto-close."""
    if not command or not (_PR_WRITE.search(command) or _GIT_COMMIT.search(command)):
        return None

    texts = [command]
    root = Path(cwd) if cwd else Path.cwd()
    unread: list[str] = []
    for raw in _body_files(command):
        path = Path(raw)
        if not path.is_absolute():
            path = root / path
        try:
            texts.append(path.read_text(encoding="utf-8"))
        except OSError:
            unread.append(str(path))
    if unread:
        return _reject("unreadable --body-file " + ", ".join(unread))
    texts.extend(_fill_messages(command, root))
    local = _hits_reason(texts)
    if local:
        return local
    number = _merge_pr_number(command)
    if not number:
        if _PR_MERGE.search(command):
            return (
                "Rechazado: gh pr merge requiere un número de PR literal "
                "(gh pr merge N). Sin él el hook no lee el cuerpo remoto."
            )
        return None
    fields = _remote_pr_fields(number, root)
    if fields is None:
        return _reject(f"unreadable remote PR #{number} body")
    return _hits_reason([fields[0], fields[1]])


def evaluate_mcp(tool_name: str, tool_input: dict | None = None) -> str | None:
    """Reason to deny this MCP call, or None if it cannot auto-close."""
    raw = tool_input or {}
    args = _mcp_args(raw)
    name = tool_name
    if isinstance(raw, dict) and raw.get("tool_name"):
        name = str(raw.get("tool_name") or name)
    base = _mcp_basename(name)
    if base == _MCP_STATE_TOOL:
        state = str(args.get("state") or "").strip().lower()
        if state in ("closed", "open"):
            return _reject(f"state={state}")
        return None
    if base not in _MCP_PR_TOOLS:
        return None
    texts = [
        str(args.get("title") or args.get("Title") or ""),
        str(args.get("body") or args.get("Body") or ""),
        str(args.get("commit_title") or args.get("commitTitle") or ""),
        str(args.get("commit_message") or args.get("commitMessage") or ""),
    ]
    return _hits_reason(texts)


def evaluate_payload(payload: dict) -> str | None:
    """Dispatch a PreToolUse payload: Bash command and/or MCP envelope."""
    entrada = (
        payload.get("tool_input")
        or payload.get("toolInput")
        or payload.get("input")
        or {}
    )
    cwd = payload.get("cwd") or payload.get("workspaceRoot") or None
    command = ""
    if isinstance(entrada, dict):
        command = str(entrada.get("command") or "")
    if command:
        razon = evaluate(command, cwd=cwd)
        if razon:
            return razon
    tool_name = str(
        payload.get("tool_name")
        or payload.get("toolName")
        or (entrada.get("tool_name") if isinstance(entrada, dict) else "")
        or ""
    )
    if tool_name or isinstance(entrada, dict):
        return evaluate_mcp(tool_name, entrada if isinstance(entrada, dict) else {})
    return None


def bloquear(razon: str) -> None:
    print(json.dumps({"decision": "deny", "reason": razon}, ensure_ascii=False))
    sys.exit(0)


def main() -> int:
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        return 0
    if not isinstance(payload, dict):
        return 0
    razon = evaluate_payload(payload)
    if razon:
        bloquear(razon)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
