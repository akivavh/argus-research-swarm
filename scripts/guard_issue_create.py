#!/usr/bin/env python3
"""Hook PreToolUse: gh issue create must carry a type label and answers.

Issue templates and `blank_issues_enabled` bind the GitHub web UI. The agent
files through `gh issue create`, which ignores both — that is how #37 landed
with a body and no labels. GitHub cannot block API creation, and Actions do
not run in this repo, so the check sits on the command the agent actually
types.

Scope is the template questions, not the template shape. A type/bug or
type/feature label, and a body that answers the matching file in
`.github/ISSUE_TEMPLATE/`. An unfilled skeleton is not an answer.

Uso desde .grok/hooks/workflow.json. Matcher Bash|run_terminal_command más
MCP `issue_write` (method=create). `gh api …/issues -f title=` es el mismo
agujero que `gh issue create` sin plantilla (issue #54).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

try:
    from scripts.repo_root import derive_repo_root
except ImportError:
    from repo_root import derive_repo_root  # type: ignore[no-redef]

REPO = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = REPO / ".github" / "ISSUE_TEMPLATE"


def templates_dir(cwd: str | Path | None = None, *, script_file: Path | None = None) -> Path:
    return (
        derive_repo_root(cwd, script_file=script_file or Path(__file__))
        / ".github"
        / "ISSUE_TEMPLATE"
    )


TYPE_BUG = "type/bug"
TYPE_FEATURE = "type/feature"

BUG_HEADINGS = (
    "Environment",
    "What happened",
    "Reproduction",
    "Expected behavior",
)
FAILED_RUN_HEADINGS = (
    "Run identity",
    "Terminal result",
    "Required issue packet",
    "Expected vs actual",
    "Reproduction notes",
)
FEATURE_HEADINGS = (
    "Problem",
    "Proposed outcome",
    "Existing path and gap",
    "Source-first and security impact",
    "Acceptance criteria",
)

_BUG_FILE = "bug_report.md"
_FAILED_RUN_FILE = "failed_run.md"
_FEATURE_FILE = "feature_request.md"

_ISSUE_CREATE = re.compile(r"\bgh(?:\.exe)?\s+issue\s+(?:create|new)\b", re.I)
_ISSUE_API = re.compile(r"\bgh(?:\.exe)?\s+api\b", re.I)
_ISSUES_NUMBERED = re.compile(r"/issues/\d+", re.I)
_ISSUES_COLLECTION = re.compile(r"/issues\b", re.I)
_API_FIELD = re.compile(
    r"""(?:^|\s)-(?:f|F)\s+([^\s=]+)=(?:"([^"]*)"|'([^']*)'|(\S*))""",
    re.I,
)
_WEB = re.compile(r"(?:^|\s)--web(?:\s|$)", re.I)
_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)
_MISSING_LABEL = (
    "Rechazado: gh issue create sin etiqueta type/bug ni type/feature.\n\n"
    "Las plantillas y blank_issues_enabled solo atan a la web. El "
    "agente abre issues por API. Pasa --label type/bug o --label "
    "type/feature (y las err/* que correspondan). La forma no es el "
    "valor; sin tipo el issue no se encuentra."
)


def parse_sections(text: str) -> dict[str, str]:
    """Map heading title to the text until the next heading."""
    stripped = text or ""
    if stripped.lstrip().startswith("---"):
        start = stripped.find("---")
        end = stripped.find("\n---", start + 3)
        if end != -1:
            stripped = stripped[end + 4 :]
    sections: dict[str, str] = {}
    matches = list(_HEADING.finditer(stripped))
    for i, match in enumerate(matches):
        title = match.group(2).strip()
        body_start = match.end()
        body_end = matches[i + 1].start() if i + 1 < len(matches) else len(stripped)
        sections[title] = stripped[body_start:body_end].strip()
    return sections


def _section(sections: dict[str, str], title: str) -> str | None:
    wanted = title.lower()
    for name, body in sections.items():
        if name.lower() == wanted:
            return body
    return None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def _is_answered(actual: str | None, default: str) -> bool:
    if actual is None:
        return False
    a = _norm(actual)
    if len(a) < 8:
        return False
    d = _norm(default)
    if a == d:
        return False
    if d and a.startswith(d):
        return len(a[len(d) :].strip()) >= 8
    return True


def _tokens(command: str) -> list[str]:
    """Split a bash/pwsh command without reading flags that live inside quotes."""
    tokens: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    text = command or ""
    while i < len(text):
        ch = text[i]
        if quote == '"':
            if ch == "\\" and i + 1 < len(text) and text[i + 1] == '"':
                buf.append('"')
                i += 2
                continue
            if ch == '"':
                quote = None
            else:
                buf.append(ch)
        elif quote == "'":
            if ch == "'":
                quote = None
            else:
                buf.append(ch)
        elif ch in "\"'":
            quote = ch
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
        i += 1
    if buf:
        tokens.append("".join(buf))
    return tokens


def _flag_values(tokens: list[str], long_name: str, short_name: str | None = None) -> list[str]:
    names = {long_name.lower()}
    if short_name:
        names.add(short_name.lower())
    eq_prefix = long_name.lower() + "="
    values: list[str] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        lowered = token.lower()
        if lowered in names and i + 1 < len(tokens):
            values.append(tokens[i + 1])
            i += 2
            continue
        if lowered.startswith(eq_prefix):
            values.append(token[len(long_name) + 1 :])
        i += 1
    return values


def _labels(tokens: list[str]) -> list[str]:
    labels: list[str] = []
    for raw in _flag_values(tokens, "--label", "-l"):
        for item in raw.split(","):
            name = item.strip()
            if name:
                labels.append(name)
    return labels


def _unescape_body(text: str) -> str:
    if "\\n" in text and "\n" not in text:
        return text.replace("\\n", "\n").replace("\\t", "\t")
    return text


def _body(tokens: list[str], cwd: Path) -> str | None:
    files = _flag_values(tokens, "--body-file", "-F")
    if files:
        raw = files[-1]
        if raw == "-":
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = cwd / path
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return None
    bodies = _flag_values(tokens, "--body", "-b")
    if not bodies:
        return None
    return _unescape_body(bodies[-1])


def _template_defaults(filename: str, directory: Path | None = None) -> dict[str, str]:
    path = (directory or TEMPLATE_DIR) / filename
    try:
        return parse_sections(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def _kind(labels: list[str]) -> tuple[tuple[str, ...], str] | None:
    if TYPE_FEATURE in labels:
        return FEATURE_HEADINGS, _FEATURE_FILE
    if TYPE_BUG not in labels:
        return None
    if any(label.startswith("err/") for label in labels):
        return FAILED_RUN_HEADINGS, _FAILED_RUN_FILE
    return BUG_HEADINGS, _BUG_FILE


def _is_api_issue_create(command: str) -> bool:
    if not command or not _ISSUE_API.search(command):
        return False
    if _ISSUES_NUMBERED.search(command):
        return False
    return bool(_ISSUES_COLLECTION.search(command))


def _api_fields(command: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for match in _API_FIELD.finditer(command or ""):
        key = match.group(1).lower()
        value = match.group(2) or match.group(3) or match.group(4) or ""
        fields[key] = value
    return fields


def _api_labels(fields: dict[str, str]) -> list[str]:
    labels: list[str] = []
    for key, raw in fields.items():
        if key == "labels" or key.startswith("labels["):
            for item in raw.split(","):
                name = item.strip()
                if name:
                    labels.append(name)
    return labels


def _mcp_basename(name: str) -> str:
    return (name or "").rsplit("__", 1)[-1].lower()


def _mcp_args(tool_input: object) -> dict:
    if not isinstance(tool_input, dict):
        return {}
    inner = tool_input.get("tool_input") or tool_input.get("toolInput")
    if isinstance(inner, dict):
        return inner
    return tool_input


def _as_labels(raw: object) -> list[str]:
    if isinstance(raw, str):
        return [item.strip() for item in raw.split(",") if item.strip()]
    if isinstance(raw, list):
        labels: list[str] = []
        for item in raw:
            name = str(item).strip()
            if name:
                labels.append(name)
        return labels
    return []


def _evaluate_create(
    labels: list[str],
    body: str | None,
    cwd: str | Path | None = None,
) -> str | None:
    kind = _kind(labels)
    if kind is None:
        return _MISSING_LABEL

    headings, filename = kind
    if body is None or not str(body).strip():
        return (
            "Rechazado: gh issue create sin cuerpo.\n\n"
            "Pasa --body o --body-file con las respuestas a "
            f".github/ISSUE_TEMPLATE/{filename}."
        )

    defaults = _template_defaults(filename, templates_dir(cwd))
    sections = parse_sections(body)
    missing = [
        heading
        for heading in headings
        if not _is_answered(_section(sections, heading), defaults.get(heading, ""))
    ]
    if not missing:
        return None
    shown = ", ".join(missing)
    return (
        f"Rechazado: el cuerpo no responde a las preguntas de {filename} "
        f"(faltan o están vacías: {shown}).\n\n"
        "Copia las preguntas de .github/ISSUE_TEMPLATE/ y respóndelas. Un "
        "esqueleto sin rellenar no cuenta. La forma no es el valor; las "
        "preguntas sí."
    )


def evaluate(command: str, cwd: str | Path | None = None) -> str | None:
    """Reason to deny this bash command, or None if it is not a bare create."""
    if not command:
        return None
    if _WEB.search(command):
        return None

    is_create = bool(_ISSUE_CREATE.search(command))
    is_api = _is_api_issue_create(command)
    if not is_create and not is_api:
        return None

    root = Path(cwd) if cwd else Path.cwd()
    if is_create:
        tokens = _tokens(command)
        return _evaluate_create(_labels(tokens), _body(tokens, root), cwd)

    fields = _api_fields(command)
    return _evaluate_create(_api_labels(fields), fields.get("body"), cwd)


def evaluate_mcp(tool_name: str, tool_input: dict | None = None) -> str | None:
    """Reason to deny this MCP create, or None if it is not a create."""
    raw = tool_input or {}
    args = _mcp_args(raw)
    name = tool_name
    if isinstance(raw, dict) and raw.get("tool_name"):
        name = str(raw.get("tool_name") or name)
    if _mcp_basename(name) != "issue_write":
        return None
    if str(args.get("method") or "").lower() != "create":
        return None
    body = args.get("body")
    return _evaluate_create(
        _as_labels(args.get("labels")),
        None if body is None else str(body),
        None,
    )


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
